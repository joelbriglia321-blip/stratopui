"""Host CPU, RAM and disk from procfs/sysfs (read-only)."""
from __future__ import annotations

import os
import time
from pathlib import Path

from ..model import HostSample

SECTOR = 512
_VIRTUAL_PREFIXES = ("loop", "ram", "zram", "dm-", "md", "sr", "nbd", "fd")


def parse_cpu_line(text: str) -> tuple[int, int] | None:
    """Return (total, busy) jiffies from /proc/stat aggregate line.

    busy = total - idle - iowait; total = user..steal (guest fields are already in user/nice).
    """
    for line in text.splitlines():
        if line.startswith("cpu "):
            f = [int(x) for x in line.split()[1:]]
            f += [0] * (8 - len(f))
            user, nice, system, idle, iowait, irq, softirq, steal = f[:8]
            total = user + nice + system + idle + iowait + irq + softirq + steal
            return total, total - idle - iowait
    return None


def cpu_pct(prev: tuple[int, int] | None, cur: tuple[int, int] | None) -> float | None:
    if not prev or not cur:
        return None
    dt, db = cur[0] - prev[0], cur[1] - prev[1]
    if dt <= 0 or db < 0:
        return None
    return max(0.0, min(100.0, 100.0 * db / dt))


def parse_meminfo(text: str) -> tuple[int | None, int | None]:
    vals = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            try:
                vals[k] = int(parts[0]) * 1024
            except ValueError:
                pass
    total, avail = vals.get("MemTotal"), vals.get("MemAvailable")
    if total is None or avail is None:
        return None, total
    return total - avail, total


def parse_diskstats(text: str, devices: set[str]) -> tuple[int, int]:
    """Sum sectors read/written (bytes) across the given whole devices."""
    rd = wr = 0
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 10 and f[2] in devices:
            rd += int(f[5]) * SECTOR
            wr += int(f[9]) * SECTOR
    return rd, wr


class HostCollector:
    def __init__(self, proc: str = "/proc", sys: str = "/sys"):
        self.proc = Path(proc)
        self.sys = Path(sys)
        self._cpu_prev = None
        self._disk_prev = None  # (mono, rd, wr, devset)
        self._topology = self._read_topology()

    def _read_topology(self) -> tuple[int | None, int | None]:
        cpu_root = self.sys / "devices/system/cpu"
        cores, threads = set(), 0
        try:
            for d in cpu_root.glob("cpu[0-9]*"):
                t = d / "topology"
                if not t.exists():
                    continue
                threads += 1
                try:
                    pkg = (t / "physical_package_id").read_text().strip()
                    core = (t / "core_id").read_text().strip()
                    cores.add((pkg, core))
                except OSError:
                    pass
        except OSError:
            pass
        return (len(cores) or None), (threads or os.cpu_count())

    def physical_disks(self) -> set[str]:
        out = set()
        try:
            for d in (self.sys / "block").iterdir():
                n = d.name
                if n.startswith(_VIRTUAL_PREFIXES):
                    continue
                if (d / "device").exists():
                    out.add(n)
        except OSError:
            pass
        return out

    def sample(self) -> HostSample:
        now = time.time()
        mono = time.monotonic()
        hs = HostSample(sampled_at=now)
        hs.cores, hs.threads = self._topology
        try:
            cur = parse_cpu_line((self.proc / "stat").read_text())
            hs.cpu_pct = cpu_pct(self._cpu_prev, cur)
            if hs.cpu_pct is None:
                hs.reasons["cpu_pct"] = "warming_up"
            self._cpu_prev = cur
        except OSError:
            hs.reasons["cpu_pct"] = "source_unavailable"
        try:
            hs.ram_used, hs.ram_total = parse_meminfo((self.proc / "meminfo").read_text())
        except OSError:
            hs.reasons["ram"] = "source_unavailable"
        try:
            devs = self.physical_disks()
            rd, wr = parse_diskstats((self.proc / "diskstats").read_text(), devs)
            if self._disk_prev and self._disk_prev[3] == devs:
                dt = mono - self._disk_prev[0]
                drd, dwr = rd - self._disk_prev[1], wr - self._disk_prev[2]
                if dt > 0 and drd >= 0 and dwr >= 0:
                    hs.disk_read_bps, hs.disk_write_bps = drd / dt, dwr / dt
                else:
                    hs.reasons["disk"] = "invalid_sample"
            else:
                hs.reasons["disk"] = "warming_up"
            self._disk_prev = (mono, rd, wr, devs)
            hs.disk_scope = f"{len(devs)} physical device{'s' if len(devs) != 1 else ''}"
        except OSError:
            hs.reasons["disk"] = "source_unavailable"
        return hs
