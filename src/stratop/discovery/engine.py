"""Local platform discovery: socket table -> owners -> skip rules -> read-only fingerprint ladder."""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor

from ..model import Listener, Owner, Platform, RunsAs
from ..platforms import make_adapters
from ..platforms.base import BudgetExceeded, Prober
from .sockets import SocketInventory, classify_bind, probe_host_for, tcp_connect, unit_env

NON_HTTP_COMMS = {"sshd", "systemd-resolve", "systemd-resolved", "dnsmasq", "cupsd", "avahi-daemon", "postgres",
                  "mysqld", "mariadbd", "redis-server", "mongod", "Xorg", "Xwayland", "pipewire", "smbd", "nmbd",
                  "chronyd", "rpcbind", "exim4", "master", "named"}
NON_HTTP_PORTS = {22, 25, 53, 111, 139, 445, 631, 3306, 5353, 5432, 6379, 27017}
OFFLINE_KEEP_S = 300


def parse_ports(spec: str | None) -> set[int] | None:
    if not spec:
        return None
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        if not (1 <= lo <= hi <= 65535) or hi - lo > 4096:
            raise ValueError(f"invalid port range: {part}")
        out.update(range(lo, hi + 1))
    return out


class DiscoveryEngine:
    def __init__(self, proc: str = "/proc", ports: set[int] | None = None, explicit=None, enabled: bool = True,
                 budget_s: float = 10.0, per_port: int = 12, max_ports: int = 64, workers: int = 4,
                 connect_defaults: bool = True, unit_roots=None):
        self.inv = SocketInventory(proc)
        self.ports = ports
        self.explicit = explicit or []  # [(kind|None, host, port)]
        self.enabled = enabled
        self.budget_s, self.per_port, self.max_ports, self.workers = budget_s, per_port, max_ports, workers
        self.connect_defaults = connect_defaults
        self.unit_roots = unit_roots
        self.adapters = make_adapters()
        self.by_kind = {a.kind: a for a in self.adapters}
        self.labels: dict[str, str] = {}
        self.counters = {"P": 0, "F": 0}
        self.registry: dict[str, Platform] = {}
        self.offline_since: dict[str, float] = {}
        self.request_log: list = []
        self.self_pid = os.getpid()

    # ------------------------------------------------------------------ helpers
    def _label(self, key: str, role: str) -> str:
        if key not in self.labels:
            pre = "P" if role == "engine" else "F"
            self.counters[pre] += 1
            self.labels[key] = f"{pre}{self.counters[pre]}"
        return self.labels[key]

    def _ladder(self, owner: Owner, port: int, only_kind: str | None = None):
        if only_kind:
            return [self.by_kind[only_kind]]
        hinted = [a for a in self.adapters if owner.comm and a.owner_matches(owner)]
        by_port = [a for a in self.adapters if port in a.default_ports and a not in hinted]
        rest = [a for a in self.adapters if a not in hinted and a not in by_port]
        # A generic fallback must never pre-empt a specific adapter.
        order = hinted + by_port + rest
        order.sort(key=lambda a: a.kind == "openai-compat")
        return order

    def _skip_reason(self, l: Listener) -> str | None:
        o = l.owner
        if o.pid == self.self_pid:
            return "stratop itself"
        if self.ports is not None and l.port not in self.ports:
            return "outside --discover-ports"
        if l.port < 1024 and (self.ports is None or l.port not in self.ports):
            return "privileged port"
        if o.comm in NON_HTTP_COMMS:
            return f"non-HTTP service ({o.comm})"
        if o.comm is None and l.port in NON_HTTP_PORTS:
            return "well-known non-HTTP port"
        return None

    def _fingerprint(self, l: Listener, deadline: float, only_kind: str | None = None):
        host = probe_host_for(l.bind)
        # The generic OpenAI-compatible check always keeps one request in reserve so a server
        # on an unusual port is not left "unknown" just because the specific adapters used the cap.
        pr = Prober(host, l.port, deadline, max(1, self.per_port - 1), self.request_log)
        ladder = self._ladder(l.owner, l.port, only_kind)
        generic = [a for a in ladder if a.kind == "openai-compat"]
        try:
            for a in ladder:
                if a.kind == "openai-compat":
                    continue
                try:
                    m = a.fingerprint(pr, l.owner)
                except BudgetExceeded as e:
                    if "per-port" not in str(e):
                        raise
                    break
                if m:
                    return a, m, host, None
                if pr.dead:
                    return None, None, host, pr.dead
            pr.max_requests = self.per_port
            for a in generic:
                m = a.fingerprint(pr, l.owner)
                if m:
                    return a, m, host, None
            if pr.count >= self.per_port - 1 and not pr.dead and any(r.status for r in pr.cache.values()):
                return None, None, host, "unknown_http"
        except BudgetExceeded as e:
            if pr.dead:
                return None, None, host, pr.dead
            if "per-port" in str(e) and any(r.status for r in pr.cache.values()):
                return None, None, host, "unknown_http"
            return None, None, host, f"not probed ({e})"
        return None, None, host, "unknown_http" if any(r.status for r in pr.cache.values()) else (pr.dead or "no response")

    # ------------------------------------------------------------------ run
    def run(self) -> tuple[list[Listener], list[Platform], dict]:
        t0 = time.monotonic()
        deadline = t0 + self.budget_s
        self.request_log.clear()
        listeners: list[Listener] = self.inv.listeners() if self.enabled else []
        # owners
        pids = self.inv.inode_pids({l.inode for l in listeners if l.inode})
        owner_cache: dict[int, Owner] = {}
        for l in listeners:
            pid = pids.get(l.inode)
            if pid is not None:
                l.owner = owner_cache.setdefault(pid, self.inv.owner(pid))
        unresolved = [l for l in listeners if l.owner.pid is None]
        all_owners = self.inv.all_owners() if unresolved else []
        for l in unresolved:
            match = [o for o in all_owners if o.hints.get("port") == str(l.port)]
            if match:
                l.owner = match[0]
                l.reason = "owner from --port flag"
        # bind / skip / internal fold
        port_owner = {l.owner.pid: l for l in listeners if l.owner.pid}
        for l in listeners:
            kind = classify_bind(l.bind)
            if kind == "other":
                l.decision, l.reason = "non_loopback_bind", f"bound to {l.bind} only"
                continue
            r = self._skip_reason(l)
            if r:
                l.decision, l.reason = "skipped", r
                continue
            if l.owner.pid:
                for anc in self.inv.ancestors(l.owner.pid):
                    parent = port_owner.get(anc)
                    if parent is not None and parent is not l:
                        l.decision = "internal"
                        l.reason = f"child of pid {anc} (:{parent.port})"
                        break
        # dedupe same port on ipv4+ipv6: probe once (prefer loopback/v4)
        seen_ports: dict[int, Listener] = {}
        for l in listeners:
            if l.decision != "pending":
                continue
            if l.port in seen_ports:
                l.decision, l.reason = "duplicate", f"same port as {seen_ports[l.port].bind}"
                continue
            seen_ports[l.port] = l
        # catalogue defaults reachable only by connect (e.g. iptables DNAT)
        if self.enabled and self.connect_defaults:
            known = {l.port for l in listeners}
            for port in sorted({p for a in self.adapters for p in a.default_ports}):
                if port in known or (self.ports is not None and port not in self.ports):
                    continue
                if tcp_connect("127.0.0.1", port):
                    nl = Listener(port=port, bind="127.0.0.1", family="ipv4", via_connect=True,
                                  reason="catalogue default port accepted a TCP connect")
                    listeners.append(nl)
                    seen_ports[port] = nl
        candidates = [l for l in listeners if l.decision == "pending"]
        for l in candidates[self.max_ports:]:
            l.decision, l.reason = "not_probed", "port limit"
        candidates = candidates[: self.max_ports]
        # explicit endpoints are fingerprinted (no KIND) or taken as configured (KIND=)
        explicit_l: list[tuple[Listener, str | None]] = []
        for kind, host, port in self.explicit:
            ex = next((l for l in listeners if l.port == port and l.decision in ("pending", "duplicate")), None)
            if ex is None:
                ex = Listener(port=port, bind=host, family="ipv6" if ":" in host else "ipv4", reason="explicit endpoint")
                listeners.append(ex)
            if ex in candidates:
                candidates.remove(ex)
            explicit_l.append((ex, kind))

        results = {}
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {pool.submit(self._fingerprint, l, deadline): l for l in candidates}
            for l, kind in explicit_l:
                if kind:
                    results[id(l)] = (self.by_kind[kind], None, probe_host_for(l.bind), None)
                else:
                    futs[pool.submit(self._fingerprint, l, deadline)] = l
            for f, l in futs.items():
                results[id(l)] = f.result()
        explicit_ids = {id(l) for l, _ in explicit_l}

        seen_keys = set()
        new: list[tuple[Listener, object, object, str]] = []
        for l in listeners:
            if id(l) not in results:
                continue
            a, m, host, err = results[id(l)]
            if a is None:
                l.decision = err if err in ("not_http", "tls") else ("not_probed" if err and err.startswith("not probed") else "unknown_http")
                l.reason = err or ""
                continue
            new.append((l, a, m, host))
        new.sort(key=lambda t: t[0].port)
        for l, a, m, host in new:
            key = f"{a.kind}@{host}:{l.port}"
            seen_keys.add(key)
            p = self.registry.get(key)
            restarted = p is not None and l.owner.pid and (p.runs_as.pid != l.owner.pid)
            if p is None or restarted:
                old_models = p.models if p else []
                p = Platform(id=self._label(key, a.role), kind=a.kind, name=a.name, role=a.role, probe_host=host,
                             port=l.port, bind=l.bind)
                p.models = old_models if not restarted else []
                self.registry[key] = p
            p.bind, p.exposed_all = l.bind, classify_bind(l.bind) == "all"
            p.explicit = id(l) in explicit_ids
            if m is not None:
                p.confidence, p.evidence, p.auth = m.confidence, m.evidence, m.auth
                if m.version:
                    p.version = m.version
                if m.confidence == "protected":
                    p.status = "Protected"
            else:
                p.confidence, p.evidence = "configured", [("--endpoint", f"{a.kind}=")]
            o = l.owner
            if o.pid is None:
                o = self._infer_owner(a, l)
                if o.pid:
                    l.owner, l.reason = o, "owner inferred from process name and service"
            p.runs_as = RunsAs(pid=o.pid, user=o.user, comm=o.comm, unit=o.unit, container=o.container)
            p.model_hints = [{"id": o.hints["model"], "source": "cmdline"}] if o.hints.get("model") else []
            p.config_source = self._config_source(a, l, o)
            p.internal_ports = [x.port for x in listeners if x.decision == "internal" and x.reason.endswith(f"(:{l.port})")]
            l.decision = "frontend" if a.role != "engine" else ("protected" if p.status == "Protected" else
                                                                "generic" if p.confidence == "generic" else "platform")
            l.platform_id = p.id
            self.offline_since.pop(key, None)
        now = time.time()
        for key, p in list(self.registry.items()):
            if key in seen_keys:
                continue
            since = self.offline_since.setdefault(key, now)
            p.status, p.error = "Offline", "listener disappeared"
            if now - since > OFFLINE_KEEP_S:
                del self.registry[key]
                self.offline_since.pop(key, None)
        platforms = sorted(self.registry.values(), key=lambda p: (p.role != "engine", int(p.id[1:])))
        meta = {
            "listeners": len([l for l in listeners if not l.via_connect]),
            "probed": len(candidates) + len([1 for l, k in explicit_l if not k]),
            "platforms": len([p for p in platforms if p.role == "engine" and p.status != "Offline"]),
            "frontends": len([p for p in platforms if p.role != "engine"]),
            "skipped": len([l for l in listeners if l.decision in ("skipped", "non_loopback_bind")]),
            "requests": len(self.request_log),
            "elapsed_s": round(time.monotonic() - t0, 2),
            "truncated": any(l.decision == "not_probed" for l in listeners),
            "credentials_sent": 0,
            "enabled": self.enabled,
        }
        return listeners, platforms, meta

    def _infer_owner(self, a, l: Listener) -> Owner:
        try:
            cands = [o for o in self.inv.all_owners() if a.owner_matches(o)]
        except OSError:
            return Owner()
        cands.sort(key=lambda o: (o.ppid not in (0, 1) and not o.unit, o.pid or 0))
        return cands[0] if cands else Owner()

    def _config_source(self, a, l: Listener, o: Owner) -> str:
        if o.hints.get("port") == str(l.port):
            return "port from command-line flag"
        env = unit_env(o.unit, self.unit_roots) if self.unit_roots else unit_env(o.unit)
        for k, v in env.items():
            if str(l.port) in v:
                return f"{k} in {o.unit}"
        if a.kind == "ollama" and os.environ.get("OLLAMA_HOST"):
            return "OLLAMA_HOST in your shell"
        if l.port in a.default_ports:
            return "default port"
        return "custom port"
