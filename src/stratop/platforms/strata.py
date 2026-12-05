"""STRATA adapter: GET /v1/telemetry (schema v1), optional supplemental JSON /metrics."""
from __future__ import annotations

from ..fmt import clean
from ..model import ModelInfo, Platform, Request
from .base import Adapter, Match

FINISH = {"stop": "Done", "length": "Done", "cancel": "Cancelled", "disconnect": "Cancelled",
          "error": "Error", "timeout": "Error"}
STATE_MAP = {"reading": "Reading", "prefill": "Reading", "prompt": "Reading", "decoding": "Generating",
             "generating": "Generating", "queued": "Queued", "idle": "Idle"}


def _i(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _f(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def parse_telemetry(j: dict, p: Platform, now: float, state: dict) -> str | None:
    """Map a telemetry v1 document onto p. Returns an error string or None."""
    if not isinstance(j, dict) or j.get("schema_version") != 1:
        return "unsupported_schema"
    inst = (j.get("instance") or {}).get("id") if isinstance(j.get("instance"), dict) else None
    if not inst:
        return "invalid_sample"
    if state.get("instance") != inst:
        state.clear()
        state["instance"] = inst
    model = j.get("model") if isinstance(j.get("model"), dict) else {}
    mid = clean(model.get("id"), 160)
    p.models = []
    if mid:
        p.models.append(ModelInfo(id=mid, state="serving" if model.get("loaded", True) else "installed",
                                  context=_i(model.get("context")), source="/v1/telemetry model"))
    work = j.get("work") if isinstance(j.get("work"), dict) else {}
    a = p.activity
    a.active_requests, a.queued_requests = _i(work.get("active")), _i(work.get("queued"))
    a.stage, a.stage_source = ("Unloaded", "/v1/telemetry") if mid and model.get("loaded") is False else ("Idle", "/v1/telemetry")
    a.request_id = a.output_tokens = a.output_cap = a.decode_tok_s = a.context_used = None
    a.context_limit = _i(model.get("context"))
    reqs = {r.get("request_id"): r for r in work.get("requests", []) if isinstance(r, dict) and r.get("request_id")}
    slots = [s for s in work.get("slots", []) if isinstance(s, dict)]
    active = [s for s in slots if s.get("request_id") in reqs] or slots
    if len(active) == 1 or (active and a.active_requests == 1):
        s = active[0]
        rq = reqs.get(s.get("request_id"), {})
        st = str(s.get("state") or rq.get("state") or "").lower()
        a.stage = STATE_MAP.get(st, "Unknown" if st else a.stage)
        a.request_id = clean(s.get("request_id"), 64) or None
        a.output_tokens = _i(rq.get("output_tokens") if rq else s.get("output_tokens"))
        cap = _i(rq.get("max_tokens"))
        a.output_cap = cap if cap else None
        if s.get("request_id") in reqs:
            a.decode_tok_s = _f(s.get("tok_s"))
        a.context_used = _i(s.get("held_tokens"))
    elif a.active_requests:
        a.stage = "Generating" if a.active_requests else a.stage
    if a.queued_requests and not a.active_requests:
        a.stage = "Queued"
    rates = j.get("rates") if isinstance(j.get("rates"), dict) else {}
    if a.decode_tok_s is None:
        a.decode_tok_s = _f(rates.get("answer_tok_s"))
    eng = j.get("engine") if isinstance(j.get("engine"), dict) else {}
    a.experts_resident = _i(eng.get("experts_resident"))
    if isinstance(eng.get("expert_cache_mib"), (int, float)):
        a.experts_bytes = int(eng["expert_cache_mib"] * 2**20)
    rows = []
    for r in j.get("recent", [])[-200:]:
        if not isinstance(r, dict) or r.get("id") is None or not isinstance(r.get("time"), (int, float)):
            continue
        fin = str(r.get("finish") or "")
        out_t, dur = _i(r.get("output_tokens")), _f(r.get("duration_s"))
        tok_s = _f(r.get("decode_tok_s"))
        if tok_s is None and isinstance(r.get("decode_ms"), (int, float)) and r["decode_ms"] > 0 and out_t:
            tok_s = out_t / (r["decode_ms"] / 1000.0)
        rows.append(Request(id=clean(r["id"], 64), started_at=float(r["time"]), status=FINISH.get(fin, "Unknown"),
                            raw_finish=clean(fin, 32) or None, prompt_tokens=_i(r.get("prompt_tokens")),
                            reused_tokens=_i(r.get("reused")), output_tokens=out_t, tok_s=tok_s, duration_s=dur))
    rows.sort(key=lambda r: r.started_at, reverse=True)
    p.requests = rows
    p.requests_reason = None if rows else "no finished requests retained by the server"
    return None


class Strata(Adapter):
    kind = "strata"
    name = "STRATA"
    default_ports = (8080,)
    owner_hints = ("strata",)
    routes = ("GET /v1/telemetry",)

    def __init__(self):
        self._state: dict[str, dict] = {}

    def fingerprint(self, pr, owner):
        r = pr.get("/v1/telemetry")
        if r.ok:
            j = r.json()
            if isinstance(j, dict) and "schema_version" in j and isinstance(j.get("instance"), dict) and j["instance"].get("id"):
                return Match("confirmed", [("GET /v1/telemetry", str(r.status))], version=clean(j.get("version"), 32) or None)
        if r.status in (401, 403) and self.owner_matches(owner):
            # A bare 401 proves nothing on its own; only a STRATA-owned socket makes it "likely".
            return Match("likely", [("GET /v1/telemetry", str(r.status))], auth="required")
        return None

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, "/v1/telemetry", credential)
        if r.status in (401, 403):
            p.auth = "rejected" if credential else "required"
            p.status = "Protected"
            p.error = f"HTTP {r.status}: telemetry key {'rejected' if credential else 'required'}"
            p.activity.stage, p.activity.reason = "Unknown", "auth_required"
            p.requests_reason = "telemetry key required (--credential-env strata=NAME)"
            return
        if not r.ok:
            p.status = "Offline" if r.error in ("refused", "timeout") else "Partial"
            p.error = r.error or f"HTTP {r.status}"
            return
        if r.error == "too_large":
            p.error = "telemetry body exceeds 2 MiB"
            return
        j = r.json()
        err = parse_telemetry(j, p, now, self._state.setdefault(p.endpoint, {}))
        if err:
            p.status, p.error = "Partial", err
            return
        if isinstance(j.get("version"), str):
            p.version = clean(j["version"], 32)
        p.auth = "env" if credential else "none"
        p.confidence = "confirmed"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)
