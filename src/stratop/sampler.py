"""Live acquisition: host, GPUs, processes, discovery, platform polling and linking into one Snapshot."""
from __future__ import annotations

import threading
import time
from collections import deque

from .collectors.amd import AmdCollector
from .collectors.host import HostCollector
from .collectors.nvidia import NvidiaCollector
from .collectors.procs import ProcReader
from .collectors.procs import parse_stat  # noqa: F401  (re-export for tests)
from .discovery.engine import DiscoveryEngine
from .discovery.sockets import parse_cgroup
from .model import Activity, Device, GpuProcess, LogEntry, Platform, Snapshot

HISTORY_S = 120.0
HISTORY_MAX = 600
LOG_MAX = 200


class History:
    def __init__(self):
        self.series: dict[str, deque] = {}

    def add(self, key: str, t: float, load, vram_pct):
        d = self.series.setdefault(key, deque(maxlen=HISTORY_MAX))
        d.append((t, load, vram_pct))
        while d and t - d[0][0] > HISTORY_S:
            d.popleft()

    def export(self) -> dict:
        return {k: list(v) for k, v in self.series.items()}


def link_platforms(platforms: list[Platform], procs: list[GpuProcess], reader: ProcReader, kids=None):
    """Attach platform labels to GPU process rows and device lists to platforms (section 5.2)."""
    kids = kids if kids is not None else reader.children_map()
    unit_of: dict[int, str | None] = {}

    def unit(pid):
        if pid not in unit_of:
            u, c = parse_cgroup(reader.cgroup(pid))
            unit_of[pid] = c or u
        return unit_of[pid]

    for p in platforms:
        root = p.runs_as.pid
        pids: set[int] = set()
        if root:
            stack = [root]
            while stack:
                cur = stack.pop()
                if cur in pids:
                    continue
                pids.add(cur)
                stack.extend(kids.get(cur, []))
        p.pids = pids
        p.devices = []
        p.gpu_bytes = None
    for gp in procs:
        for p in platforms:
            owner_scope = p.runs_as.container or p.runs_as.unit
            same_scope = bool(owner_scope and owner_scope.endswith((".service",)) and not owner_scope.startswith("user@")
                              and unit(gp.pid) == owner_scope) or bool(p.runs_as.container and unit(gp.pid) == p.runs_as.container)
            if gp.pid in p.pids or same_scope:
                gp.platform_id = p.id
                p.pids.add(gp.pid)
                if gp.gpu_mem:
                    p.gpu_bytes = (p.gpu_bytes or 0) + gp.gpu_mem
                if gp.device_key not in p.devices and (gp.gpu_mem or 0) > 0:
                    p.devices.append(gp.device_key)
                break


class LiveSampler:
    def __init__(self, interval: float = 1.0, discovery: DiscoveryEngine | None = None, credentials=None,
                 discover_interval: float = 30.0, extra_platforms=None):
        self.interval = interval
        self.host = HostCollector()
        self.procs = ProcReader()
        self.nvidia = NvidiaCollector()
        self.amd = AmdCollector()
        self.discovery = discovery
        self.discover_interval = discover_interval
        self.credentials = credentials or {}
        self.history = History()
        self.logs: deque[LogEntry] = deque(maxlen=LOG_MAX)
        self.labels: dict[str, str] = {}
        self.listeners = []
        self.platforms: list[Platform] = list(extra_platforms or [])
        self.disc_meta: dict = {}
        self._last_disc = 0.0
        self._last_inventory: dict[str, float] = {}
        self._last_platform_poll = 0.0
        self._disc_lock = threading.Lock()
        self._force_disc = True
        self._prev_platform_status: dict[str, str] = {}
        self.log("monitor", "info", f"NVML: {'driver ' + self.nvidia.version if self.nvidia.ok else self.nvidia.reason}")
        self.log("monitor", "info", f"amdgpu: {len(self.amd._cards)} device(s)" if self.amd.ok else f"amdgpu: {self.amd.reason}")

    def log(self, source, severity, msg):
        self.logs.append(LogEntry(time.time(), source, severity, msg))

    def request_discovery(self):
        self._force_disc = True

    def _label(self, key: str) -> str:
        if key not in self.labels:
            self.labels[key] = f"GPU {len(self.labels)}"
        return self.labels[key]

    def run_discovery(self):
        if not self.discovery or not self._disc_lock.acquire(blocking=False):
            return
        try:
            listeners, platforms, meta = self.discovery.run()
            self.listeners, self.disc_meta = listeners, meta
            self.platforms = platforms
            # Log a scan only when its result changes; identical rescans every 30 s are noise.
            sig = (meta["listeners"], meta["probed"], meta["platforms"])
            if sig != getattr(self, "_last_scan_sig", None):
                self._last_scan_sig = sig
                self.log("discovery", "info", f"scan: {meta['listeners']} listeners, {meta['probed']} probed, "
                                              f"{meta['platforms']} platforms, {meta['elapsed_s']} s")
            for p in platforms:
                prev = self._prev_platform_status.get(p.id)
                if prev != p.status:
                    self.log("discovery", "warn" if p.status == "Offline" else "info",
                             f"{p.id} {p.name} on :{p.port} -> {p.status}")
                    self._prev_platform_status[p.id] = p.status
        except Exception as e:  # discovery must never break monitoring
            self.log("discovery", "error", f"discovery failed: {type(e).__name__}: {e}")
        finally:
            self._last_disc = time.monotonic()
            self._force_disc = False
            self._disc_lock.release()

    def poll_platforms(self, now: float):
        adapters = self.discovery.by_kind if self.discovery else {}
        for p in self.platforms:
            a = adapters.get(p.kind)
            if p.status == "Offline" and p.error == "listener disappeared":
                p.activity = Activity(reason="platform offline")
                continue
            if a is None:
                continue
            inv_due = now - self._last_inventory.get(p.id, 0) >= 10
            cred = self.credentials.get(p.kind)
            before = p.status
            try:
                a.read(p, cred, now, inv_due)
            except Exception as e:
                p.status, p.error = "Partial", f"adapter error: {type(e).__name__}"
            if p.status == "Offline":
                p.activity = Activity(reason="platform offline")
            if inv_due:
                self._last_inventory[p.id] = now
            if before != p.status:
                self.log(p.kind, "warn" if p.status in ("Offline", "Protected", "Partial") else "info",
                         f"{p.id} {p.name}: {before} -> {p.status}{' (' + p.error + ')' if p.error else ''}")

    def collect(self, with_discovery: bool = True) -> Snapshot:
        mono = time.monotonic()
        if with_discovery and (self._force_disc or mono - self._last_disc >= self.discover_interval):
            self.run_discovery()
        now = time.time()
        snap = Snapshot(mode="live", captured_at=now)
        snap.host = self.host.sample()
        devices: list[Device] = []
        procs: list[GpuProcess] = []
        self.procs.begin_cycle()
        nv = self.nvidia.devices()
        raw_procs = []
        for d, h in nv:
            devices.append(d)
            for r in self.nvidia.processes(h, d.key):
                raw_procs.append((d, r))
        amd = self.amd.devices() if self.amd.ok else []
        devices.extend(amd)
        amd_by_key = {d.key: d for d in amd}
        for r in self.amd.processes() if self.amd.ok else []:
            d = amd_by_key.get(r["device_key"])
            if d:
                raw_procs.append((d, r))
        # deterministic session labels: discrete first by PCI address at first sight
        for d in sorted(devices, key=lambda d: (d.kind != "discrete", d.key)):
            d.label = self._label(d.key)
        devices.sort(key=lambda d: int(d.label.split()[1]))
        alive = set()
        for d, r in raw_procs:
            hf = self.procs.host_fields(r["pid"])
            gp = GpuProcess(pid=r["pid"], device_key=d.key, type=r.get("type", "Unknown"), gpu_pct=r.get("gpu_pct"),
                            gpu_mem=r.get("gpu_mem"), start_time=hf.get("start_time"), user=hf.get("user"),
                            cpu_pct=hf.get("cpu_pct"), host_mem=hf.get("host_mem"), command=hf.get("command"),
                            exe=hf.get("exe"), coverage="Live" if hf else "Partial")
            if gp.gpu_mem is not None and d.vram_total:
                gp.vram_pct = 100.0 * gp.gpu_mem / d.vram_total
            if hf:
                alive.add((gp.pid, gp.start_time))
            procs.append(gp)
        self.procs.prune(alive)
        # platform telemetry at max(1, interval)
        if now - self._last_platform_poll >= max(1.0, self.interval) - 0.05:
            self.poll_platforms(now)
            self._last_platform_poll = now
        link_platforms(self.platforms, procs, self.procs)
        for d in devices:
            self.history.add(d.key, now, d.load_pct, d.vram_pct)
        snap.devices, snap.processes = devices, procs
        snap.platforms = self.platforms
        snap.listeners = self.listeners
        snap.discovery = dict(self.disc_meta)
        snap.history = self.history.export()
        snap.logs = list(self.logs)
        snap.source_status = {
            "host": {"status": "live"},
            "nvidia": {"status": "live" if self.nvidia.ok else "absent", "reason": self.nvidia.reason,
                       "driver": self.nvidia.version, "devices": len(nv)},
            "amd": {"status": "live" if self.amd.ok else "absent", "reason": self.amd.reason, "devices": len(amd)},
            "processes": {"status": "live" if raw_procs or nv or amd else "absent",
                          "coverage": "partial" if any(p.coverage == "Partial" for p in procs) else "full"},
            "discovery": {"status": "live" if self.discovery and self.discovery.enabled else "disabled"},
        }
        if is_wsl():
            snap.notes.append("WSL detected: live discovery and GPU process visibility are limited (not a supported target).")
        return snap


def is_wsl() -> bool:
    try:
        with open("/proc/version") as fh:
            return "microsoft" in fh.read().lower()
    except OSError:
        return False
