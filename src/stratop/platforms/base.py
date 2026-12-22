"""Platform adapter interface, fingerprint prober and shared helpers."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..discovery import http
from ..fmt import clean
from ..model import ModelInfo, Platform

# Routes that must never be requested by any adapter (asserted in tests).
FORBIDDEN_SUBSTRINGS = ("generate", "chat", "completion", "embed", "pull", "push", "load", "unload", "delete",
                        "copy", "create", "tokenize", "/api/show", "/captures", "/cancel", "/upstream")


class BudgetExceeded(Exception):
    pass


@dataclass
class Match:
    confidence: str  # confirmed | likely | generic | protected | frontend
    evidence: list[tuple[str, str]] = field(default_factory=list)
    version: str | None = None
    auth: str = "none"


class Prober:
    """Per-port fingerprint helper: caches GETs, enforces request count and a shared deadline."""

    def __init__(self, host: str, port: int, deadline: float, max_requests: int = 12, log=None, timeout=1.0):
        self.host, self.port = host, port
        self.deadline = deadline
        self.max_requests = max_requests
        self.count = 0
        self.cache: dict[str, http.Resp] = {}
        self.log = log if log is not None else []
        self.timeout = timeout
        self.dead: str | None = None  # not_http | tls | refused once seen

    def get(self, path: str) -> http.Resp:
        assert not any(s in path for s in FORBIDDEN_SUBSTRINGS), path
        if path in self.cache:
            return self.cache[path]
        if self.dead:
            return http.Resp(error=self.dead)
        if self.count >= self.max_requests:
            raise BudgetExceeded("per-port request cap")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise BudgetExceeded("discovery time budget")
        self.count += 1
        r = http.get(self.host, self.port, path, timeout=min(self.timeout, remaining))
        self.log.append(("GET", self.host, self.port, path, r.status, r.error))
        if r.error in ("not_http", "tls", "refused"):
            self.dead = r.error
        elif r.status == 400 and b"https" in r.body[:2048].lower():
            self.dead = "tls"  # plain HTTP sent to an HTTPS-only server
        self.cache[path] = r
        return r


class Adapter:
    kind = "base"
    name = "Base"
    role = "engine"
    default_ports: tuple[int, ...] = ()
    owner_hints: tuple[str, ...] = ()  # comm/exe/unit substrings
    worker_names: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()

    def owner_matches(self, owner) -> bool:
        hay = " ".join(x for x in (owner.comm, owner.exe, owner.unit) if x).lower()
        return any(h in hay for h in self.owner_hints)

    def fingerprint(self, pr: Prober, owner) -> Match | None:  # pragma: no cover - interface
        raise NotImplementedError

    def read(self, p: Platform, credential: str | None, now: float, inventory: bool) -> None:
        """Refresh p in place using read-only GETs. Must not raise."""

    # helpers ---------------------------------------------------------------
    def _get(self, p: Platform, path: str, credential: str | None = None, header: str = "Authorization",
             cap: int = http.TELEMETRY_BODY_CAP) -> http.Resp:
        hdr = {}
        if credential:
            hdr[header] = credential if header != "Authorization" else f"Bearer {credential}"
        return self._get_at(p.probe_host, p.port, path, cap, hdr)

    @staticmethod
    def _get_at(host: str, port: int, path: str, cap: int = http.TELEMETRY_BODY_CAP, headers=None) -> http.Resp:
        assert not any(s in path for s in FORBIDDEN_SUBSTRINGS), path
        return http.get(host, port, path, timeout=2.0, cap=cap, headers=headers or {})


# Per-model "status" used by llama-swap and by llama-server's router mode.
MODEL_STATUS = {"loaded": "loaded", "loading": "loading"}


def openai_models(resp: http.Resp, state: str = "serving", source: str = "/v1/models") -> list[ModelInfo]:
    j = resp.json() if resp.ok else None
    out = []
    if isinstance(j, dict) and isinstance(j.get("data"), list):
        for m in j["data"][:200]:
            if isinstance(m, dict) and m.get("id"):
                mi = ModelInfo(id=clean(m["id"], 160), state=state, source=source)
                st = m.get("status")
                st = st.get("value") if isinstance(st, dict) else st
                if isinstance(st, str):
                    mi.state = MODEL_STATUS.get(st, "available")
                meta = m.get("meta") if isinstance(m.get("meta"), dict) else {}
                ctx = m.get("max_model_len") or m.get("context_length") or meta.get("n_ctx") or meta.get("n_ctx_train")
                if isinstance(ctx, int):
                    mi.context = ctx
                if isinstance(meta.get("size"), int):
                    mi.disk_bytes = meta["size"]
                if isinstance(meta.get("n_params"), int):
                    mi.params = human_params(meta["n_params"])
                if isinstance(meta.get("ftype"), str):
                    mi.quant = clean(meta["ftype"], 16) or None
                out.append(mi)
    return out


def human_params(n: int) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{n / 1e6:.0f}M"
    return str(n)


def parse_prometheus(text: str, names: set[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name in names:
            try:
                out[name] = out.get(name, 0.0) + float(line.rsplit(" ", 1)[1])
            except (ValueError, IndexError):
                pass
    return out
