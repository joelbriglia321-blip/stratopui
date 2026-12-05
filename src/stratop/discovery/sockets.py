"""Passive listener inventory and owner resolution from /proc (no commands, no privileges)."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from pathlib import Path

from ..collectors.procs import ProcReader, user_name
from ..model import Listener, Owner

LISTEN = "0A"

# Only these command-line flags are ever looked at; everything else is discarded immediately.
PORT_FLAGS = {"--port", "-p", "--listen-port"}
HOST_FLAGS = {"--host", "--listen", "--bind"}
MODEL_FLAGS = {"-m", "--model", "--model-path", "--served-model-name", "--model-alias"}
ENV_VARS = {"OLLAMA_HOST", "LLAMA_ARG_PORT", "LLAMA_ARG_HOST", "VLLM_PORT", "LMS_SERVER_PORT"}


def decode_addr(hexaddr: str, family: str) -> str:
    raw = bytes.fromhex(hexaddr)
    if family == "ipv4":
        return socket.inet_ntop(socket.AF_INET, raw[::-1])
    # IPv6: four 32-bit words, each in host (little-endian) byte order
    words = b"".join(raw[i : i + 4][::-1] for i in range(0, 16, 4))
    return socket.inet_ntop(socket.AF_INET6, words)


def parse_proc_net(text: str, family: str) -> list[tuple[str, int, int]]:
    """Return [(addr, port, inode)] for LISTEN rows of /proc/net/tcp or tcp6."""
    out = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 10 or f[3] != LISTEN:
            continue
        addr_hex, port_hex = f[1].split(":")
        try:
            addr = decode_addr(addr_hex, family)
        except (ValueError, OSError):
            continue
        out.append((addr, int(port_hex, 16), int(f[9])))
    return out


def classify_bind(addr: str) -> str:
    """loopback | all | other"""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return "other"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "loopback"
    if ip.is_unspecified:
        return "all"
    return "other"


def probe_host_for(addr: str) -> str:
    kind = classify_bind(addr)
    if kind == "loopback":
        try:
            ip = ipaddress.ip_address(addr)
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                return str(ip.ipv4_mapped)
        except ValueError:
            pass
        return addr
    return "::1" if ":" in addr else "127.0.0.1"


def parse_cgroup(text: str) -> tuple[str | None, str | None]:
    """Return (unit, container) from /proc/<pid>/cgroup."""
    unit = container = None
    for line in text.splitlines():
        path = line.split(":", 2)[-1]
        for part in reversed(path.split("/")):
            m = re.match(r"(?:docker|libpod|cri-containerd|crio)-([0-9a-f]{12,64})\.scope$", part)
            if m and not container:
                container = m.group(1)[:12]
            elif part.endswith(".service") and not unit:
                unit = part
        if unit or container:
            break
    return unit, container


def cmdline_hints(argv: list[str]) -> dict[str, str]:
    """Extract allowlisted flag values only. Model paths are reduced to a basename without extension."""
    hints: dict[str, str] = {}
    if not argv:
        return hints
    for i, a in enumerate(argv[1:], start=1):
        flag, eq, val = a.partition("=")
        if not eq:
            val = argv[i + 1] if i + 1 < len(argv) else ""
        if flag in PORT_FLAGS and val.isdigit():
            hints.setdefault("port", val)
        elif flag in HOST_FLAGS and val and not val.startswith("-"):
            hints.setdefault("host", val[:64])
        elif flag in MODEL_FLAGS and val and not val.startswith("-"):
            base = os.path.basename(val.rstrip("/"))
            hints.setdefault("model", re.sub(r"\.(gguf|safetensors|bin)$", "", base)[:128])
    # `vllm serve <model>`
    if len(argv) > 2 and os.path.basename(argv[0]) == "vllm" and argv[1] == "serve" and not argv[2].startswith("-"):
        hints.setdefault("model", argv[2][:128])
    return hints


def unit_env(unit: str | None, roots=("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system")) -> dict[str, str]:
    """Allowlisted Environment= values from a readable unit file and its drop-ins."""
    env: dict[str, str] = {}
    if not unit:
        return env
    files = []
    for r in roots:
        files.append(Path(r) / unit)
        d = Path(r) / f"{unit}.d"
        if d.is_dir():
            files.extend(sorted(d.glob("*.conf")))
    for f in files:
        try:
            text = f.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("Environment="):
                continue
            for item in re.findall(r'"([^"]*)"|(\S+)', line[len("Environment="):]):
                kv = item[0] or item[1]
                k, _, v = kv.partition("=")
                if k in ENV_VARS:
                    env[k] = v[:128]
    return env


class SocketInventory:
    def __init__(self, proc: str = "/proc"):
        self.proc = Path(proc)
        self.reader = ProcReader(proc)

    def listeners(self) -> list[Listener]:
        out: dict[tuple[str, int], Listener] = {}
        for fam, fname in (("ipv4", "tcp"), ("ipv6", "tcp6")):
            try:
                text = (self.proc / "net" / fname).read_text()
            except OSError:
                continue
            for addr, port, inode in parse_proc_net(text, fam):
                key = (addr, port)
                if key not in out:
                    out[key] = Listener(port=port, bind=addr, family=fam, inode=inode)
        return sorted(out.values(), key=lambda l: (l.port, l.family))

    def inode_pids(self, inodes: set[int]) -> dict[int, int]:
        found: dict[int, int] = {}
        if not inodes:
            return found
        for pid in self.reader.pids():
            fd_dir = self.proc / str(pid) / "fd"
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue  # other users' processes: not readable unprivileged
            for fd in fds:
                try:
                    link = os.readlink(fd_dir / fd)
                except OSError:
                    continue
                if link.startswith("socket:["):
                    ino = int(link[8:-1])
                    if ino in inodes and ino not in found:
                        found[ino] = pid
            if len(found) == len(inodes):
                break
        return found

    def owner(self, pid: int) -> Owner:
        st = self.reader.stat(pid) or {}
        uid = self.reader.uid(pid)
        exe = self.reader.exe(pid)
        unit, container = parse_cgroup(self.reader.cgroup(pid))
        return Owner(pid=pid, ppid=st.get("ppid"), start_time=st.get("start_time"), uid=uid, user=user_name(uid),
                     comm=st.get("comm"), exe=os.path.basename(exe) if exe else None, unit=unit, container=container,
                     hints=cmdline_hints(self.reader.cmdline(pid)))

    def all_owners(self) -> list[Owner]:
        """World-readable owner records for every process, used only when a socket's fds are unreadable."""
        return [o for o in (self.owner(p) for p in self.reader.pids()) if o.comm]

    def ancestors(self, pid: int, limit: int = 32) -> list[int]:
        chain = []
        cur = pid
        for _ in range(limit):
            st = self.reader.stat(cur)
            if not st or st["ppid"] in (0, 1) or st["ppid"] == cur:
                break
            cur = st["ppid"]
            chain.append(cur)
        return chain


def tcp_connect(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
