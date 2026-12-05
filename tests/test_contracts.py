"""STRATA telemetry mapping, the local snapshot-file contract, JSON output and CLI exit codes."""
import copy
import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from stratop import cli
from stratop.demo import build_demo_snapshot
from stratop.jsonout import SCHEMA_VERSION, snapshot_json
from stratop.model import Platform
from stratop.platforms.strata import parse_telemetry
from stratop.snapshot_file import SnapshotFileReader, parse_snapshot

FIX = Path(__file__).parent / "fixtures" / "strata"
T0 = datetime.fromisoformat("2026-12-05T10:00:00+00:00").timestamp()

TELEMETRY = {
    "schema_version": 1, "version": "0.1.26", "instance": {"id": "abc"},
    "model": {"id": "qwen3.8-flash", "loaded": True, "context": 262144},
    "work": {"active": 1, "queued": 0,
             "slots": [{"request_id": "r1", "state": "decoding", "tok_s": 250.0, "held_tokens": 9000}],
             "requests": [{"request_id": "r1", "output_tokens": 100, "max_tokens": 4096}]},
    "rates": {"answer_tok_s": 111.0},
    "engine": {"experts_resident": 40, "expert_cache_mib": 1024},
    "recent": [{"id": "a", "time": 100.0, "finish": "stop", "output_tokens": 50, "decode_ms": 500},
               {"id": "b", "time": 200.0, "finish": "length", "output_tokens": 10, "decode_tok_s": 20.0},
               {"id": None, "time": 300.0}],
}


def strata_platform():
    return Platform(id="P1", kind="strata", name="STRATA", port=8080)


# ---------------------------------------------------------------- telemetry
def test_telemetry_maps_active_request():
    p, state = strata_platform(), {}
    assert parse_telemetry(copy.deepcopy(TELEMETRY), p, 0, state) is None
    a = p.activity
    assert p.models[0].id == "qwen3.8-flash" and p.models[0].context == 262144
    assert a.request_id == "r1" and a.output_tokens == 100 and a.output_cap == 4096
    assert a.decode_tok_s == 250.0 and a.context_used == 9000 and a.context_limit == 262144
    assert a.experts_resident == 40 and a.experts_bytes == 1024 * 2**20
    assert [r.id for r in p.requests] == ["b", "a"]  # newest first, invalid rows dropped
    assert p.requests[1].tok_s == pytest.approx(100.0)  # 50 tokens / 0.5 s


def test_telemetry_idle_uses_engine_rate_and_rejects_bad_schema():
    t = copy.deepcopy(TELEMETRY)
    t["work"] = {"active": 0, "queued": 0, "slots": [], "requests": []}
    p = strata_platform()
    parse_telemetry(t, p, 0, {})
    assert p.activity.stage == "Idle" and p.activity.request_id is None and p.activity.decode_tok_s == 111.0
    assert parse_telemetry({"schema_version": 2}, strata_platform(), 0, {}) == "unsupported_schema"
    assert parse_telemetry({"schema_version": 1}, strata_platform(), 0, {}) == "invalid_sample"


def test_telemetry_instance_change_resets_state():
    state = {"instance": "old", "something": 1}
    parse_telemetry(copy.deepcopy(TELEMETRY), strata_platform(), 0, state)
    assert state == {"instance": "abc"}


# ---------------------------------------------------------------- snapshot file
def load(name):
    return json.loads((FIX / name).read_text())


def test_snapshot_complete():
    p, err, age = parse_snapshot(load("snapshot.complete.json"), 1.0, now=T0 + 1)
    assert err is None and p.status == "Live" and age == pytest.approx(1.0)
    a = p.activity
    assert a.stage == "Generating" and a.output_tokens == 593 and a.output_cap == 16384
    assert a.context_used == 18432 and a.experts_capacity is None
    # duplicates and in-flight rows are excluded, newest first
    assert [(r.id, r.status) for r in p.requests] == [("req-0041", "Error"), ("req-0040", "Done")]


def test_snapshot_stale():
    p, err, age = parse_snapshot(load("snapshot.stale.json"), 1.0, now=T0)
    assert err is None and p.status == "Stale" and age == pytest.approx(60.0)


def test_snapshot_partial_unknown_stage():
    p, err, _ = parse_snapshot(load("snapshot.partial.json"), 1.0, now=T0)
    assert err is None and p.activity.stage == "Unknown" and p.activity.output_tokens is None
    assert p.requests == [] and p.requests_reason


@pytest.mark.parametrize("doc,msg", [([], "not a JSON object"), ({"schema_version": 2}, "schema_version"),
                                     ({"schema_version": 1, "sampled_at": "2026-12-05T10:00:00"}, "sampled_at")])
def test_snapshot_rejects(doc, msg):
    p, err, _ = parse_snapshot(doc, 1.0, now=T0)
    assert p is None and msg in err


def test_snapshot_reader_keeps_last_valid_as_stale(tmp_path):
    f = tmp_path / "snap.json"
    f.write_text((FIX / "snapshot.complete.json").read_text())
    r = SnapshotFileReader(str(f), 1.0)
    first = r.read()
    assert first is not None and r.error is None
    f.write_text((FIX / "snapshot.malformed.json").read_text())
    again = r.read()
    assert again is first and again.status == "Stale" and r.error
    f.write_text("x" * (2 * 1024 * 1024 + 1))
    assert r.read().status == "Stale" and "2 MiB" in r.error


# ---------------------------------------------------------------- JSON output
def test_demo_snapshot_json_shape():
    snap = build_demo_snapshot(now=T0)
    doc = snapshot_json(snap, snap.platforms[0])
    assert doc["schema_version"] == SCHEMA_VERSION and doc["mode"] == "demo"
    assert [p["id"] for p in doc["platforms"]] == ["P1", "P2", "P3", "F1"]
    kinds = {p["id"]: p["kind"] for p in doc["platforms"]}
    assert kinds["P1"] == "strata" and kinds["P2"] == "ollama"
    assert doc["model"]["id"] and doc["model"]["platform"] == "P1"
    for d in doc["devices"]:
        assert "key" in d
    json.dumps(doc)  # serialisable


# ---------------------------------------------------------------- CLI
@pytest.mark.parametrize("argv", [
    ["--once"], ["--json"], ["--interval", "0.1"], ["--discover-interval", "5"],
    ["--endpoint", "http://10.0.0.5:8080"], ["--endpoint", "http://user:pw@127.0.0.1:8080"],
    ["--endpoint", "http://127.0.0.1"], ["--endpoint", "https://127.0.0.1:8080"],
    ["--demo", "--endpoint", "http://127.0.0.1:8080"], ["--credential-env", "STRATOP_TEST_UNSET_VAR"],
    ["--discover-ports", "9000-8000"], ["--strata-metrics"], ["--once", "--json", "--discover"],
])
def test_cli_usage_errors_exit_2(argv, capsys):
    os.environ.pop("STRATOP_TEST_UNSET_VAR", None)
    assert cli.main(argv) == 2
    assert "stratop: error:" in capsys.readouterr().err


def test_cli_demo_once_json(capsys):
    assert cli.main(["--demo", "--once", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["mode"] == "demo" and doc["selected_platform"] == "P1"


def test_cli_demo_platform_selection(capsys):
    assert cli.main(["--demo", "--once", "--json", "--platform", "ollama"]) == 0
    assert json.loads(capsys.readouterr().out)["selected_platform"] == "P2"


def test_cli_demo_discover_table(capsys):
    assert cli.main(["--demo", "--discover"]) == 0
    out = capsys.readouterr().out
    assert "P2" in out and "Ollama" in out


def test_cli_credentials_never_printed(monkeypatch, capsys):
    monkeypatch.setenv("SW_TEST_KEY", "sk-SUPERSECRET")
    creds = cli.parse_credentials(["SW_TEST_KEY", "ollama=SW_TEST_KEY"])
    assert creds == {"strata": "sk-SUPERSECRET", "ollama": "sk-SUPERSECRET"}
    assert "SUPERSECRET" not in capsys.readouterr().out


def test_parse_endpoint_ok():
    assert cli.parse_endpoint("ollama=http://127.0.0.1:11434") == ("ollama", "127.0.0.1", 11434)
    assert cli.parse_endpoint("http://[::1]:8080") == (None, "::1", 8080)
