"""llama.cpp llama-server (and llamafile) adapter."""
from __future__ import annotations

import os
import time

from ..fmt import clean
from ..model import Activity, ModelInfo, Platform
from .base import Adapter, Match, openai_models, parse_prometheus


def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


class SlotReader:
    """Maps llama-server GET /slots onto Activity. Shared by llama.cpp and proxies that front it."""

    def __init__(self):
        self._last: dict[tuple, tuple] = {}  # (server, slot) -> (task, tokens, monotonic time)

    def read(self, server: tuple, get, a: Activity) -> bool:
        r = get("/slots")
        slots = r.json() if r.ok else None
        if not isinstance(slots, list):
            return False
        slots = [s for s in slots if isinstance(s, dict)]
        busy = [s for s in slots if s.get("is_processing")]
        a.reason, a.stage_source = None, "/slots"
        a.active_requests = len(busy)
        a.context_limit = _int((busy or slots or [{}])[0].get("n_ctx")) or a.context_limit
        a.stage = "Generating" if busy else "Idle"
        rates, decoded_all = [], []
        for s in busy:
            nt = s.get("next_token")
            nt = nt[0] if isinstance(nt, list) and nt else nt
            decoded = _int(nt.get("n_decoded")) if isinstance(nt, dict) else None
            decoded_all.append(decoded)
            key, task, now = (server, s.get("id")), s.get("id_task"), time.monotonic()
            prev = self._last.get(key)
            if decoded is not None:
                self._last[key] = (task, decoded, now)
                if prev and prev[0] == task and decoded > prev[1] and now > prev[2]:
                    rates.append((decoded - prev[1]) / (now - prev[2]))
        if busy and all(d == 0 for d in decoded_all):
            a.stage = "Reading"  # prompt still being processed
        if rates:
            a.decode_tok_s = sum(rates)
        if len(busy) == 1:
            s = busy[0]
            a.request_id = str(s["id_task"]) if s.get("id_task") is not None else None
            a.output_tokens = decoded_all[0]
            if _int(s.get("n_prompt_tokens")) is not None:
                # Recent builds count generated tokens in n_prompt_tokens; older ones count the prompt only.
                parts = sum(_int(s.get(k)) or 0 for k in ("n_prompt_tokens_cache", "n_prompt_tokens_processed"))
                a.context_used = max(s["n_prompt_tokens"], parts + (decoded_all[0] or 0))
        return True


class LlamaCpp(Adapter):
    kind = "llamacpp"
    name = "llama.cpp"
    default_ports = (8080,)
    owner_hints = ("llama-server", "llamafile", "llama_server")
    routes = ("GET /props", "GET /v1/models", "GET /slots", "GET /metrics")

    def __init__(self):
        self.slots = SlotReader()

    def fingerprint(self, pr, owner):
        r = pr.get("/props")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and ("default_generation_settings" in j or "total_slots" in j):
            b = j.get("build_info")
            return Match("confirmed", [("GET /props", str(r.status))], version=clean(b, 40) if isinstance(b, str) else None)
        if r.headers.get("server", "").startswith("llama.cpp"):
            return Match("likely", [("GET /props", f"{r.status} Server: llama.cpp")])
        return None

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, "/props", credential)
        if r.error in ("refused", "timeout"):
            p.status, p.error = "Offline", r.error
            return
        j = r.json() if r.ok else {}
        j = j if isinstance(j, dict) else {}
        models = openai_models(self._get(p, "/v1/models", credential))
        dgs = j.get("default_generation_settings") if isinstance(j.get("default_generation_settings"), dict) else {}
        n_ctx = dgs.get("n_ctx") if isinstance(dgs.get("n_ctx"), int) else None
        if not models and isinstance(j.get("model_path"), str):
            models = [ModelInfo(id=clean(os.path.basename(j["model_path"]), 160), state="serving", source="/props")]
        for m in models:
            if m.state in ("serving", "loaded"):
                m.context = n_ctx or m.context
        models.sort(key=lambda m: m.state not in ("serving", "loaded"))
        p.models = models
        a = Activity(context_limit=n_ctx, reason="slots endpoint not enabled")  # fresh: nothing survives a finished request
        self.slots.read((p.probe_host, p.port), lambda path: self._get(p, path, credential), a)
        m = self._get(p, "/metrics", credential)
        if m.ok:
            vals = parse_prometheus(m.text(), {"llamacpp:requests_deferred", "llamacpp:predicted_tokens_seconds"})
            if "llamacpp:requests_deferred" in vals:
                a.queued_requests = int(vals["llamacpp:requests_deferred"])
            if a.decode_tok_s is None and "llamacpp:predicted_tokens_seconds" in vals:
                a.decode_tok_s = vals["llamacpp:predicted_tokens_seconds"]
        p.activity = a
        p.requests_reason = "llama.cpp does not expose request history"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)
