"""llama-swap adapter: a proxy that starts one upstream server (usually llama-server) per model on demand.

/v1/models lists the whole configured catalogue, so it never says by itself what is running; /running does.
Live activity is read straight from the upstream's loopback port. The proxy's own /upstream/ and /unload
routes are never used, because they start or stop models.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit

from ..fmt import clean
from ..model import Activity, ModelInfo, Platform, Request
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


def _num(v) -> float | None:
    """llama-swap writes -1 (or 0 for a rate) when a value is unknown."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def parse_request(row) -> Request | None:
    """One activity row. Client, session, metadata and capture fields are deliberately not kept."""
    try:
        ended = datetime.fromisoformat(row["timestamp"]).timestamp()
        rid, model, code = int(row["id"]), clean(row["model"], 160), int(row["resp_status_code"])
    except (KeyError, TypeError, ValueError):
        return None
    t = row.get("tokens") if isinstance(row.get("tokens"), dict) else {}
    dur = _num(row.get("duration_ms"))
    prompt = _num(t.get("input_tokens"))  # includes the reused (cached) part
    counted = prompt is not None
    return Request(
        id=str(rid), started_at=ended - (dur or 0) / 1000,  # the timestamp is written when the request ends
        status="Done" if 200 <= code < 300 else "Cancelled" if code == 499 else "Error", raw_finish=f"HTTP {code}",
        prompt_tokens=prompt, reused_tokens=max(0, t.get("cache_tokens") or 0) if counted else None,
        output_tokens=max(0, t.get("output_tokens") or 0) if counted else None,
        tok_s=_num(t.get("tokens_per_second")), prompt_tok_s=_num(t.get("prompt_per_second")),
        duration_s=dur / 1000 if dur else None, model=model or None)


class RequestLog:
    """Incremental copy of llama-swap's in-memory request log, newest first."""
    PATH = "/api/metrics/activity"
    PAGE, KEEP = 200, 1000

    def __init__(self):
        self.rows: list[Request] = []
        self.reason: str | None = None
        self.supported = True

    def _page(self, get, page: int, limit: int) -> list[Request] | None:
        r = get(f"{self.PATH}?page={page}&limit={limit}")
        j = r.json() if r.ok else None
        if not isinstance(j, dict) or not isinstance(j.get("data"), list):
            self.supported = r.status != 404
            self.reason = "this llama-swap version does not expose request history" if r.status == 404 else \
                f"request history could not be read ({r.error or f'HTTP {r.status}'})"
            return None
        self.supported, self.reason = True, None
        return [x for x in map(parse_request, j["data"]) if x]

    def refresh(self, get, retry: bool) -> None:
        if not self.supported and not retry:
            return
        head = self._page(get, 1, 1)  # one row is enough to see whether anything changed
        if head is None:
            return
        if not head:
            self.rows, self.reason = [], "no requests since llama-swap started"
            return
        if self.rows and head[0] == self.rows[0]:
            return
        known = {r.id: r for r in self.rows}
        # Numbering restarts with llama-swap: the old rows then belong to a log that no longer exists.
        if self.rows and int(head[0].id) <= int(self.rows[0].id):
            known = {}
        fresh: dict[str, Request] = {}
        for page in range(1, self.KEEP // self.PAGE + 1):
            rows = self._page(get, page, self.PAGE)
            if rows is None:
                return  # keep the previous list and try again on the next poll
            fresh.update((r.id, r) for r in rows)
            if len(rows) < self.PAGE or any(r.id in known for r in rows):
                break
        self.rows = sorted({**known, **fresh}.values(), key=lambda r: -int(r.id))[:self.KEEP]


class LlamaSwap(Adapter):
    kind = "llamaswap"
    name = "llama-swap"
    default_ports = (8080,)
    owner_hints = ("llama-swap", "llama_swap")
    routes = ("GET /running", "GET /v1/models", "GET /api/metrics/activity", "GET upstream /slots",
              "GET upstream /v1/models")

    def __init__(self):
        self.slots = SlotReader()
        self.history: dict[tuple, RequestLog] = {}
        self.seen: dict[tuple, set[str]] = {}  # models loaded at the previous poll
        self.unloaded: dict[tuple, tuple[str, float]] = {}  # kept here: discovery replaces Platform objects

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
        by_id = {m.id: replace(m, state="available", expires_in_s=None, keep_alive_s=None) for m in catalogue}

        server = (p.probe_host, p.port)
        log = self.history.setdefault(server, RequestLog())
        log.refresh(lambda path: self._get(p, path, credential), inventory)
        p.requests, p.requests_reason = log.rows, log.reason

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
            ttl = item.get("ttl")
            m.keep_alive_s = ttl if isinstance(ttl, int) and not isinstance(ttl, bool) and ttl >= 0 else None
            m.expires_in_s = self._expires(m, a, log.rows, now)
            active.append(m)
            activity.append(a)

        # The model doing work comes first, so it is the one shown as the platform's current model.
        order = sorted(range(len(active)), key=lambda i: (not activity[i].active_requests, active[i].state != "loaded"))
        lead = [active[i] for i in order]
        p.models = lead + [m for m in by_id.values() if all(m is not x for x in lead)]
        p.activity = activity[order[0]] if order else Activity(stage="Idle", stage_source="/running")
        loaded = {m.id for m in lead}
        gone = self.seen.get(server, set()) - loaded
        if gone:
            self.unloaded[server] = (sorted(gone)[0], now)
        p.unloaded = self.unloaded.get(server)
        self.seen[server] = loaded
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)

    @staticmethod
    def _expires(m: ModelInfo, a: Activity, rows: list[Request], now: float) -> float | None:
        """Seconds until the idle unload: the timer runs from the end of the model's last request."""
        if m.state != "loaded" or not m.keep_alive_s or a.active_requests != 0:
            return None
        last = next((r.ended_at for r in rows if r.model == m.id), None)
        left = m.keep_alive_s - (now - last) if last is not None else -1
        return left if left >= 0 else None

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
