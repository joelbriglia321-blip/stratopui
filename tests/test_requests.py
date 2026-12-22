"""llama-swap request history, the per-model comparison and the idle Overview."""
import asyncio
import json
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from rich.console import Console

from stratop.demo import DemoSource, build_demo_snapshot
from stratop.jsonout import snapshot_json
from stratop.model import Activity, GpuProcess, ModelInfo, Platform, Request
from stratop.platforms.base import FORBIDDEN_SUBSTRINGS
from stratop.platforms.llamaswap import LlamaSwap, RequestLog, parse_request
from stratop.stats import model_stats
from stratop.tui import render as R

ACTIVITY = "/api/metrics/activity"


def row(i, model="gemma4-26b", code=200, ended=None, tok_s=200.0, inp=186, cache=98, out=99, ms=833):
    ended = ended if ended is not None else 1_790_000_000 + i
    return {"id": i, "timestamp": datetime.fromtimestamp(ended, timezone.utc).isoformat(), "src": "10.0.0.9-SECRET", "model": model,
            "task": "chat", "req_path": "/v1/chat/completions", "resp_status_code": code, "duration_ms": ms,
            "capture_id": "SECRET-capture", "has_capture": True, "metadata": {"user": "SECRET-user"},
            "tokens": {"cache_tokens": cache, "input_tokens": inp, "output_tokens": out, "prompt_ms": 158, "decode_ms": 656,
                       "prompt_per_second": 556.3, "tokens_per_second": tok_s}}


class Log:
    """Serves the activity route from a mutable list, newest first, with real paging."""

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def get(self, path):
        from stratop.discovery.http import Resp
        u = urlsplit(path)
        assert u.path == ACTIVITY
        q = {k: int(v[0]) for k, v in parse_qs(u.query).items()}
        self.calls.append((q["page"], q["limit"]))
        rows = sorted(self.rows, key=lambda r: -r["id"])
        i = (q["page"] - 1) * q["limit"]
        return Resp(status=200, body=json.dumps({"data": rows[i:i + q["limit"]], "total": len(rows)}).encode())


def test_row_mapping_and_privacy():
    r = parse_request(row(5, ended=1_790_000_100, ms=2000))
    assert (r.model, r.status, r.raw_finish) == ("gemma4-26b", "Done", "HTTP 200")
    assert (r.prompt_tokens, r.reused_tokens, r.output_tokens, r.tok_s, r.prompt_tok_s) == (186, 98, 99, 200.0, 556.3)
    assert r.ended_at == pytest.approx(1_790_000_100) and r.started_at == pytest.approx(1_790_000_098)
    assert "SECRET" not in repr(r)


@pytest.mark.parametrize("code,status", [(200, "Done"), (499, "Cancelled"), (500, "Error"), (404, "Error")])
def test_status(code, status):
    assert parse_request(row(1, code=code)).status == status


def test_unknown_numbers_are_not_zero():
    r = parse_request(row(1, code=499, tok_s=0, inp=0, cache=0, out=0))
    assert (r.prompt_tokens, r.reused_tokens, r.output_tokens, r.tok_s) == (None, None, None, None)
    assert parse_request(row(2, cache=-1)).reused_tokens == 0


@pytest.mark.parametrize("bad", [None, {}, {"id": 1}, {**row(1), "timestamp": "nope"}, {**row(1), "id": "x"}])
def test_malformed_rows_are_dropped(bad):
    assert parse_request(bad) is None


def test_history_is_read_once_then_incrementally():
    src, log = Log([row(i) for i in range(1, 1001)]), RequestLog()
    log.refresh(src.get, False)
    assert [len(log.rows), log.rows[0].id, log.rows[-1].id] == [1000, "1000", "1"]
    src.calls.clear()
    log.refresh(src.get, False)
    assert src.calls == [(1, 1)]  # nothing new: one tiny request
    src.rows = src.rows[250:] + [row(i) for i in range(1001, 1251)]  # more than one page arrived at once
    src.calls.clear()
    log.refresh(src.get, False)
    assert [int(r.id) for r in log.rows] == list(range(1250, 250, -1))
    assert src.calls == [(1, 1), (1, 200), (2, 200)]


@pytest.mark.parametrize("new", [[row(1), row(2)], [row(3, ended=1_790_009_999)]])
def test_restart_of_llama_swap_replaces_old_history(new):
    src, log = Log([row(i) for i in range(1, 4)]), RequestLog()
    log.refresh(src.get, False)
    src.rows = new
    log.refresh(src.get, False)
    assert len(log.rows) == len(new) and log.rows[0].id == str(new[-1]["id"])
    src.rows = []
    log.refresh(src.get, False)
    assert log.rows == [] and "since llama-swap started" in log.reason


def proxy_server(fake_http, rows, running=(), ttl=900):
    log = Log(rows)
    s = fake_http({"/running": (200, {}, {"running": [{"model": m, "state": "ready", "ttl": ttl, "proxy": f"http://127.0.0.1:{port}"}
                                                      for m, port in running]}),
                   "/v1/models": (200, {}, {"data": [{"id": "gemma4-26b", "context_length": 131072, "status": {"value": "unloaded"}}]})})
    if rows is not None:
        for q in ("page=1&limit=1", "page=1&limit=200"):
            s.routes[f"{ACTIVITY}?{q}"] = (200, {}, lambda h: log.get(h.path).body)
    return s, log


def idle_runner(fake_http, busy=False):
    return fake_http({"/slots": (200, {}, [{"id": 0, "is_processing": busy, "n_ctx": 131072, "id_task": 1}])})


def read(server, adapter=None, now=None):
    p = Platform(id="P1", kind="llamaswap", name="llama-swap", port=server.port)
    (adapter or LlamaSwap()).read(p, None, now or time.time(), True)
    return p


def test_adapter_reads_history_and_only_allowed_routes(fake_http):
    s, _ = proxy_server(fake_http, [row(1), row(2)])
    p = read(s)
    assert [r.id for r in p.requests] == ["2", "1"] and p.requests_reason is None and p.status == "Live"
    assert all(m == "GET" and not any(x in path for x in FORBIDDEN_SUBSTRINGS) for m, path, _ in s.requests)


def test_older_version_without_history_still_works(fake_http):
    s, _ = proxy_server(fake_http, None)
    a = LlamaSwap()
    p = read(s, a)
    assert p.status == "Live" and p.requests == [] and "does not expose" in p.requests_reason
    n = len(s.paths)
    a.read(p, None, time.time(), False)
    assert not any(ACTIVITY in x for x in s.paths[n:])  # not asked again every second


@pytest.mark.parametrize("busy,ttl,idle_for,expected", [
    (False, 900, 300, 600), (True, 900, 300, None), (False, 0, 300, None), (False, 900, 2000, None)])
def test_unload_countdown(fake_http, busy, ttl, idle_for, expected):
    now = 1_790_010_000.0
    runner = idle_runner(fake_http, busy)
    s, _ = proxy_server(fake_http, [row(1, ended=now - idle_for)], [("gemma4-26b", runner.port)], ttl)
    m = read(s, now=now).primary_model
    assert m.keep_alive_s == ttl
    assert m.expires_in_s == (pytest.approx(expected) if expected else None)


def test_unload_is_remembered_across_discovery(fake_http):
    runner, a = idle_runner(fake_http), LlamaSwap()
    s, _ = proxy_server(fake_http, [row(1)], [("gemma4-26b", runner.port)])
    assert read(s, a).unloaded is None
    s.routes["/running"] = (200, {}, {"running": []})
    assert read(s, a, now=1000.0).unloaded == ("gemma4-26b", 1000.0)
    p = read(s, a, now=1030.0)  # a new Platform object, as after a rescan
    assert p.unloaded == ("gemma4-26b", 1000.0) and p.models[0].expires_in_s is None and p.models[0].keep_alive_s is None


def req(i, model, tok_s=100.0, status="Done", out=100, prompt=1000, reused=500):
    return Request(id=str(i), started_at=1000.0 + i, status=status, prompt_tokens=prompt, reused_tokens=reused, output_tokens=out,
                   tok_s=tok_s, duration_s=2.0, model=model, prompt_tok_s=3000.0)


def test_model_stats():
    rows = [req(1, "a", 10), req(2, "a", 20), req(3, "a", 90), req(4, "a", 900, out=3), req(5, "a", None, "Cancelled", None, None, None),
            req(6, "b", 200), req(7, None), req(8, "c", None, "Error", None, None, None)]
    s = model_stats(rows)
    assert [x.model for x in s] == ["b", "a", "c"]  # fastest first, no speed last, unnamed left out
    a, c = s[1], s[2]
    assert (a.requests, a.failed, a.tok_s, a.tok_s_min, a.tok_s_max) == (5, 1, 20, 10, 90)  # 3-token reply ignored for speed
    assert (a.reused_pct, a.prompt_tokens, a.last_at) == (50.0, 1000, 1007.0)
    assert (c.tok_s, c.reused_pct, c.failed) == (None, None, 1)


def idle_platform(now, n=300):
    p = Platform(id="P1", kind="llamaswap", name="llama-swap", version="v285", port=8080, status="Live",
                 activity=Activity(stage="Idle", stage_source="/running"),
                 models=[ModelInfo(id="gemma4-26b", state="available", context=4000), ModelInfo(id="gpt-oss-120b", state="available")])
    p.requests = [req(n - i, "gemma4-26b" if i % 2 == 0 else "gpt-oss-120b", 200.0 + (i % 2)) for i in range(n)]
    for i, r in enumerate(p.requests):
        r.started_at = now - 7200 - 2 - i * 10
    p.requests[1].status = "Cancelled"
    return p


def text(renderable, width=180):
    c = Console(width=width, record=True, file=open("/dev/null", "w"))
    c.print(renderable)
    return c.export_text()


def test_idle_overview_shows_the_last_request_as_past():
    snap = build_demo_snapshot()
    p = idle_platform(snap.captured_at)
    p.unloaded = ("gemma4-26b", snap.captured_at - 600)
    snap.platforms = [p]
    out = text(R.overview(snap, p, snap.devices[0], {}, 180, R.Glyphs(False)))
    assert "last request 2h 00m ago: gemma4-26b" in out and "Last decode speed" in out and "200.0 tok/s" in out
    assert "Last context" in out and "1,100 / 4,000" in out and "27.5%" in out
    assert "no model loaded" in out and "gemma4-26b unloaded 10m ago" in out and "last used 2h 00m ago: gemma4-26b" in out
    p.activity = Activity(stage="Generating", active_requests=1, decode_tok_s=33.0, context_used=10, context_limit=100)
    out = text(R.overview(snap, p, snap.devices[0], {}, 180, R.Glyphs(False)))
    assert "33.0 tok/s" in out and "Last decode speed" not in out and "Last context" not in out


def test_engine_view_says_why_fields_are_empty():
    p = idle_platform(1000.0)
    assert "no model loaded" in text(R.engine_view(p, R.Glyphs(False)))
    p.models[0].state, p.activity.active_requests = "loaded", 0
    out = text(R.engine_view(p, R.Glyphs(False)))
    assert "no active request" in out and "no model loaded" not in out


def test_memory_and_countdown_lines():
    p = idle_platform(1000.0)
    p.models[0].state, p.models[0].expires_in_s, p.gpu_bytes = "loaded", 605, 50 * 1024**3
    out = text(R.Group(*R.model_memory(p, 1000.0, R.Glyphs(False))))
    assert "50.0 GiB" in out and "unloads in 10m 05s if idle" in out
    p.models[0].expires_in_s, p.models[0].keep_alive_s = None, 0
    assert "stays loaded" in text(R.Group(*R.model_memory(p, 1000.0, R.Glyphs(False))))


def test_gpu_memory_is_summed_per_platform():
    from stratop.sampler import link_platforms

    class Reader:
        def cgroup(self, pid):
            return ""

    p, other = Platform(id="P1", kind="llamaswap", name="x"), Platform(id="P2", kind="ollama", name="y")
    p.runs_as.pid, other.runs_as.pid, p.gpu_bytes = 10, 20, 999
    link_platforms([p, other], [GpuProcess(11, "g0", gpu_mem=5), GpuProcess(11, "g1", gpu_mem=7)], Reader(), kids={10: [11]})
    assert p.gpu_bytes == 12 and other.gpu_bytes is None


def test_json_has_history_and_comparison():
    snap = build_demo_snapshot()
    p = idle_platform(snap.captured_at)
    snap.platforms = [p]
    j = json.loads(json.dumps(snapshot_json(snap, p)))
    assert len(j["recent_requests"]) == 100 and j["recent_requests_total"] == 300
    assert j["recent_requests"][0]["model"] == "gemma4-26b" and j["model_stats"][0]["model"] == "gpt-oss-120b"


@pytest.mark.parametrize("size", [(180, 50), (80, 24)])
def test_requests_view_compare_filter_and_cursor(size):
    from textual.widgets import DataTable, Static

    from stratop.tui.app import StratopApp

    async def go():
        app = StratopApp(DemoSource(30.0), interval=30.0)
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.3)
            snap = build_demo_snapshot()
            p = idle_platform(snap.captured_at)
            snap.platforms = [p]
            app.on_snapshot(snap)
            await pilot.press("3")
            await pilot.pause(0.1)
            t = app.query_one("#req_table", DataTable)
            assert t.row_count == 200 and "showing 200 of 300" in str(app.query_one("#req_note", Static).content)
            await pilot.press("down", "down", "down")
            key = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
            app.repaint()
            assert t.cursor_row == 3
            p.requests = [req(301, "gemma4-26b")] + p.requests  # a new request must not move the selection
            app.repaint()
            await pilot.pause(0.1)
            assert t.cursor_row == 4 and t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value == key
            await pilot.press("m")
            await pilot.pause(0.1)
            assert t.row_count == 2 and str(t.get_row_at(0)[0]) == "gpt-oss-120b"
            await pilot.press("s", "s")
            await pilot.pause(0.1)
            assert "sort: requests" in str(app.query_one("#req_note", Static).content)
            assert str(t.get_row_at(0)[0]) == "gemma4-26b"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert not app.compare and app.filters["requests"] == "gemma4-26b" and t.row_count == 151
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert type(app.screen).__name__ == "TextModal"
            await pilot.press("escape")
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert app.filters["requests"] == "" and t.row_count == 200
    asyncio.run(go())
