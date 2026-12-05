"""Per-process host fields from /proc (read-only)."""
from __future__ import annotations

import os
import pwd
import time
from pathlib import Path

try:
    CLK_TCK = os.sysconf("SC_CLK_TCK")
    PAGE = os.sysconf("SC_PAGE_SIZE")
except (AttributeError, ValueError, OSError):  # non-Linux test hosts
    CLK_TCK, PAGE = 100, 4096


def parse_stat(text: str) -> dict | None:
    """Parse /proc/<pid>/stat. comm may contain spaces/parens; split on the last ')'."""
    try:
        lp, rp = text.index("("), text.rindex(")")
    except ValueError:
        return None
    comm = text[lp + 1 : rp]
    f = text[rp + 2 :].split()
    if len(f) < 22:
        return None
    return {
        "comm": comm,
        "state": f[0],
        "ppid": int(f[1]),
        "ticks": int(f[11]) + int(f[12]),  # utime + stime
        "start_time": int(f[19]),
        "rss_pages": int(f[21]),
    }


_user_cache: dict[int, str] = {}


def user_name(uid: int | None) -> str | None:
    if uid is None:
        return None
    if uid not in _user_cache:
        try:
            _user_cache[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:
            _user_cache[uid] = str(uid)
    return _user_cache[uid]


class ProcReader:
    def __init__(self, proc: str = "/proc"):
        self.proc = Path(proc)
        self._cpu_prev: dict[tuple[int, int], tuple[float, int]] = {}
        self._cycle_cache: dict[tuple[int, int], float | None] = {}

    def stat(self, pid: int) -> dict | None:
        try:
            return parse_stat((self.proc / str(pid) / "stat").read_text())
        except (OSError, ValueError):
            return None

    def uid(self, pid: int) -> int | None:
        try:
            for line in (self.proc / str(pid) / "status").read_text().splitlines():
                if line.startswith("Uid:"):
                    return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return None

    def exe(self, pid: int) -> str | None:
        try:
            return os.readlink(self.proc / str(pid) / "exe")
        except OSError:
            return None

    def cmdline(self, pid: int) -> list[str]:
        try:
            raw = (self.proc / str(pid) / "cmdline").read_bytes()
        except OSError:
            return []
        return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]

    def cgroup(self, pid: int) -> str:
        try:
            return (self.proc / str(pid) / "cgroup").read_text()
        except OSError:
            return ""

    def pids(self) -> list[int]:
        try:
            return [int(p.name) for p in self.proc.iterdir() if p.name.isdigit()]
        except OSError:
            return []

    def children_map(self) -> dict[int, list[int]]:
        kids: dict[int, list[int]] = {}
        for pid in self.pids():
            st = self.stat(pid)
            if st:
                kids.setdefault(st["ppid"], []).append(pid)
        return kids

    def begin_cycle(self):
        self._cycle_cache = {}

    def cpu_pct(self, pid: int, start_time: int, ticks: int) -> float | None:
        """Delta CPU time / monotonic elapsed * 100 (100% = one logical CPU). Sampled once per cycle."""
        key = (pid, start_time)
        if key in self._cycle_cache:
            return self._cycle_cache[key]
        now = time.monotonic()
        prev = self._cpu_prev.get(key)
        self._cpu_prev[key] = (now, ticks)
        val = None
        if prev and now > prev[0] and ticks >= prev[1]:
            val = 100.0 * (ticks - prev[1]) / CLK_TCK / (now - prev[0])
        self._cycle_cache[key] = val
        return val

    def prune(self, alive: set[tuple[int, int]]):
        for k in list(self._cpu_prev):
            if k not in alive:
                del self._cpu_prev[k]

    def host_fields(self, pid: int) -> dict:
        """user, command, exe, start_time, cpu_pct, host_mem (RSS bytes) for a PID."""
        st = self.stat(pid)
        if not st:
            return {}
        exe = self.exe(pid)
        return {
            "start_time": st["start_time"],
            "user": user_name(self.uid(pid)),
            "command": os.path.basename(exe) if exe else st["comm"],
            "exe": exe,
            "cpu_pct": self.cpu_pct(pid, st["start_time"], st["ticks"]),
            "host_mem": st["rss_pages"] * PAGE,
            "ppid": st["ppid"],
        }
