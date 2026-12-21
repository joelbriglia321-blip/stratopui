"""llama-swap adapter: a proxy that starts one upstream server (usually llama-server) per model on demand.

/v1/models lists the whole configured catalogue, so it never says by itself what is running; /running does.
Live activity is read straight from the upstream's loopback port. The proxy's own /upstream/ and /unload
routes are never used, because they start or stop models.
"""
from __future__ import annotations

from dataclasses import replace
from urllib.parse import urlsplit

from ..fmt import clean
from ..model import Activity, ModelInfo, Platform
from .base import Adapter, Match, openai_models
from .llamacpp import SlotReader

STATES = {"ready": "loaded", "starting": "loading"}
MAX_UPSTREAMS = 4
LOOPBACK = {"localhost": "127.0.0.1", "127.0.0.1": "127.0.0.1", "::1": "::1"}


def upstream_addr(url) -> tuple[str, int] | None:
    """(host, port) of an upstream on this machine, else None. Anything not plain loopback HTTP is ignored."""
    if not isinstance(url, str):
        return None
    try:
        u = urlsplit(url)
        host, port = LOOPBACK.get(u.hostname or ""), u.port
    except ValueError:
        return None
    return (host, port) if u.scheme == "http" and host and port and not u.username else None


def _running(j) -> list[dict] | None:
    if not isinstance(j, dict) or not isinstance(j.get("running"), list):
        return None
    return [r for r in j["running"] if isinstance(r, dict) and r.get("model")]


class LlamaSwap(Adapter):
    kind = "llamaswap"
    name = "llama-swap"
    default_ports = (8080,)
    owner_hints = ("llama-swap", "llama_swap")
    routes = ("GET /running", "GET /v1/models", "GET upstream /slots", "GET upstream /v1/models")

    def __init__(self):
        self.slots = SlotReader()

    def fingerprint(self, pr, owner):
        r = pr.get("/running")
        if r.ok and _running(r.json()) is not None:
            v = pr.get("/api/version").json()
            v = v.get("version") if isinstance(v, dict) else None
            return Match("confirmed", [("GET /running", str(r.status))], version=clean(v, 32) if isinstance(v, str) else None)
        if r.status in (401, 403) and self.owner_matches(owner):
            return Match("likely", [("GET /running", str(r.status))], auth="required")
        return None

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, "/running", credential)
        if r.error in ("refused", "timeout"):
            p.status, p.error = "Offline", r.error
            return
        if r.status in (401, 403):
            p.status, p.auth = "Protected", "rejected" if credential else "required"
            p.error = f"HTTP {r.status}"
            p.models, p.activity = [], Activity(reason="auth_required")
            return
        running = _running(r.json()) if r.ok else None
        if running is None:
            p.status, p.error = "Partial", r.error or f"unexpected /running response (HTTP {r.status})"
            p.models, p.activity = [], Activity(reason="running model unknown")
            return

        previous = {m.id: m for m in p.models}
        if inventory or not previous:
            catalogue = openai_models(self._get(p, "/v1/models", credential), state="available")
        else:
            catalogue = list(previous.values())
        # Only /running decides what is loaded. Work on copies: the UI may be drawing the current list.
        by_id = {m.id: replace(m, state="available") for m in catalogue}

        active, activity = [], []
        for item in running:
            mid = clean(item["model"], 160)
            m = by_id.get(mid) or ModelInfo(id=mid)
            by_id[mid] = m
            m.state, m.source = STATES.get(item.get("state"), "available"), "/running"
            if m.state == "available":  # stopping / shutdown
                continue
            a = Activity(stage="Loading", stage_source="/running") if m.state == "loading" else \
                Activity(stage="Loaded", stage_source="/running", reason="not_exposed_by_platform")
            addr = upstream_addr(item.get("proxy"))
            if m.state == "loaded" and addr and len(active) < MAX_UPSTREAMS:
                self._read_upstream(addr, m, a, previous.get(mid), inventory)
            a.context_limit = a.context_limit or m.context
            active.append(m)
            activity.append(a)

        # The model doing work comes first, so it is the one shown as the platform's current model.
        order = sorted(range(len(active)), key=lambda i: (not activity[i].active_requests, active[i].state != "loaded"))
        lead = [active[i] for i in order]
        p.models = lead + [m for m in by_id.values() if all(m is not x for x in lead)]
        p.activity = activity[order[0]] if order else Activity(stage="Idle", stage_source="/running")
        p.requests_reason = "llama-swap request history is not read"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)

    def _read_upstream(self, addr, m: ModelInfo, a: Activity, before: ModelInfo | None,
                       inventory: bool) -> None:
        def get(path):
            return self._get_at(*addr, path)

        if self.slots.read(addr, get, a):
            a.stage_source = "upstream /slots"
            m.context = a.context_limit or m.context
        if before and before.params:
            m.params, m.quant, m.disk_bytes = before.params, before.quant, before.disk_bytes
        elif inventory or not (before and before.state == "loaded"):
            info = openai_models(get("/v1/models"))
            if len(info) == 1:
                m.params, m.quant, m.disk_bytes = info[0].params, info[0].quant, info[0].disk_bytes
