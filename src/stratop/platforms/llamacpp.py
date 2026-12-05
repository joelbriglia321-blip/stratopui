"""llama.cpp llama-server (and llamafile) adapter."""
from __future__ import annotations

import os

from ..fmt import clean
from ..model import ModelInfo, Platform
from .base import Adapter, Match, openai_models, parse_prometheus


class LlamaCpp(Adapter):
    kind = "llamacpp"
    name = "llama.cpp"
    default_ports = (8080,)
    owner_hints = ("llama-server", "llamafile", "llama_server")
    routes = ("GET /props", "GET /v1/models", "GET /slots", "GET /metrics")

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
            m.context = n_ctx or m.context
        p.models = models
        a = p.activity
        a.context_limit = n_ctx
        s = self._get(p, "/slots", credential)
        slots = s.json() if s.ok else None
        if isinstance(slots, list):
            busy = [x for x in slots if isinstance(x, dict) and x.get("is_processing")]
            a.active_requests = len(busy)
            a.stage, a.stage_source = ("Generating" if busy else "Idle"), "/slots"
            if len(busy) == 1:
                nt = busy[0].get("next_token")
                nt = nt[0] if isinstance(nt, list) and nt else nt if isinstance(nt, dict) else {}
                a.output_tokens = nt.get("n_decoded") if isinstance(nt.get("n_decoded"), int) else None
                a.request_id = str(busy[0].get("id_task")) if busy[0].get("id_task") is not None else None
        else:
            a.stage, a.stage_source, a.reason = "Unknown", "", "slots endpoint not enabled"
        m = self._get(p, "/metrics", credential)
        if m.ok:
            vals = parse_prometheus(m.text(), {"llamacpp:requests_deferred", "llamacpp:predicted_tokens_seconds"})
            if "llamacpp:requests_deferred" in vals:
                a.queued_requests = int(vals["llamacpp:requests_deferred"])
            if "llamacpp:predicted_tokens_seconds" in vals:
                a.decode_tok_s = vals["llamacpp:predicted_tokens_seconds"]
        p.requests_reason = "llama.cpp does not expose request history"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)
