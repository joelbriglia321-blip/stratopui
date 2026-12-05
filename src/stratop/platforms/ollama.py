"""Ollama adapter: GET / , /api/version, /api/ps (loaded), /api/tags (installed)."""
from __future__ import annotations

from datetime import datetime

from ..fmt import clean
from ..model import ModelInfo, Platform
from .base import Adapter, Match


def _expires_in(ts: str | None, now: float) -> float | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        # Ollama emits RFC3339 with nanoseconds; trim to microseconds for fromisoformat.
        main, _, frac_tz = ts.partition(".")
        if frac_tz:
            digits = "".join(c for c in frac_tz if c.isdigit())
            tz = frac_tz[len(digits):]
            ts = f"{main}.{digits[:6]}{tz}"
        return max(0.0, datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() - now)
    except ValueError:
        return None


class Ollama(Adapter):
    kind = "ollama"
    name = "Ollama"
    default_ports = (11434,)
    owner_hints = ("ollama",)
    worker_names = ("ollama", "llama-server", "ollama_llama_server")
    routes = ("GET /", "GET /api/version", "GET /api/ps", "GET /api/tags")

    def fingerprint(self, pr, owner):
        r = pr.get("/")
        if r.ok and r.text().startswith("Ollama is running"):
            v = pr.get("/api/version").json() or {}
            return Match("confirmed", [("GET /", str(r.status))], version=clean(v.get("version"), 32) or None)
        return None

    def read(self, p: Platform, credential, now, inventory):
        if not p.version:
            v = self._get(p, "/api/version").json() or {}
            p.version = clean(v.get("version"), 32) or None
        r = self._get(p, "/api/ps")
        if not r.ok:
            p.error = r.error or f"HTTP {r.status}"
            p.status = "Offline" if r.error in ("refused", "timeout") else "Partial"
            return
        loaded: dict[str, ModelInfo] = {}
        for m in (r.json() or {}).get("models", [])[:50]:
            if not isinstance(m, dict) or not m.get("name"):
                continue
            d = m.get("details") or {}
            mi = ModelInfo(id=clean(m["name"], 160), state="loaded", params=clean(d.get("parameter_size"), 16) or None,
                           quant=clean(d.get("quantization_level"), 16) or None, family=clean(d.get("family"), 32) or None,
                           context=m.get("context_length") if isinstance(m.get("context_length"), int) else None,
                           resident_bytes=m.get("size") if isinstance(m.get("size"), int) else None,
                           vram_bytes=m.get("size_vram") if isinstance(m.get("size_vram"), int) else None,
                           expires_in_s=_expires_in(m.get("expires_at"), now), source="/api/ps")
            loaded[mi.id] = mi
        installed: list[ModelInfo] = [m for m in p.models if m.state == "installed"] if not inventory else []
        if inventory:
            t = self._get(p, "/api/tags")
            for m in (t.json() or {}).get("models", [])[:500] if t.ok else []:
                if not isinstance(m, dict) or not m.get("name"):
                    continue
                d = m.get("details") or {}
                name = clean(m["name"], 160)
                if name in loaded:
                    loaded[name].disk_bytes = m.get("size") if isinstance(m.get("size"), int) else None
                    continue
                installed.append(ModelInfo(id=name, state="installed", params=clean(d.get("parameter_size"), 16) or None,
                                           quant=clean(d.get("quantization_level"), 16) or None,
                                           family=clean(d.get("family"), 32) or None,
                                           disk_bytes=m.get("size") if isinstance(m.get("size"), int) else None,
                                           source="/api/tags"))
        else:
            disk = {m.id: m.disk_bytes for m in p.models}
            for mi in loaded.values():
                mi.disk_bytes = disk.get(mi.id)
            installed = [m for m in installed if m.id not in loaded]
        installed.sort(key=lambda m: m.id)
        p.models = list(loaded.values()) + installed
        p.activity.stage = "Loaded" if loaded else "Idle"
        p.activity.stage_source = "/api/ps"
        first = next(iter(loaded.values()), None)
        p.activity.context_limit = first.context if first else None
        p.activity.context_used = None
        p.activity.reason = "not_exposed_by_platform"
        p.requests_reason = "Ollama does not expose request history or queue state"
        p.status = "Live"
        p.error = None
        p.last_ok = now
        p.routes = list(self.routes)
