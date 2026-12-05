"""LM Studio local server adapter (REST /api/v0/models)."""
from __future__ import annotations

from ..fmt import clean
from ..model import ModelInfo, Platform
from .base import Adapter, Match


def _models(j) -> list[ModelInfo] | None:
    if not isinstance(j, dict) or not isinstance(j.get("data"), list):
        return None
    out = []
    for m in j["data"][:300]:
        if not isinstance(m, dict) or not m.get("id") or "state" not in m:
            continue
        out.append(ModelInfo(id=clean(m["id"], 160), state="loaded" if m.get("state") == "loaded" else "installed",
                             quant=clean(m.get("quantization"), 16) or None, family=clean(m.get("arch"), 32) or None,
                             context=m.get("max_context_length") if isinstance(m.get("max_context_length"), int) else None,
                             source="/api/v0/models"))
    return out


class LmStudio(Adapter):
    kind = "lmstudio"
    name = "LM Studio"
    default_ports = (1234,)
    owner_hints = ("lm-studio", "lm studio", "lmstudio", "llmster", "lms")
    routes = ("GET /api/v0/models",)

    def fingerprint(self, pr, owner):
        r = pr.get("/api/v0/models")
        ms = _models(r.json()) if r.ok else None
        if ms is not None and (ms or "lm" in (owner.comm or "").lower()):
            return Match("confirmed", [("GET /api/v0/models", str(r.status))])
        return None

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, "/api/v0/models", credential)
        if r.error in ("refused", "timeout"):
            p.status, p.error = "Offline", r.error
            return
        ms = _models(r.json()) if r.ok else None
        if ms is None:
            p.status, p.error = "Partial", r.error or f"HTTP {r.status}"
            return
        ms.sort(key=lambda m: (m.state != "loaded", m.id))
        p.models = ms
        loaded = any(m.state == "loaded" for m in ms)
        p.activity.stage, p.activity.stage_source = ("Loaded" if loaded else "Idle"), "/api/v0/models"
        p.activity.reason = "not_exposed_by_platform"
        p.requests_reason = "LM Studio does not expose request history"
        p.status = "Live" if loaded else "Idle"
        p.error, p.last_ok = None, now
        p.routes = list(self.routes)
