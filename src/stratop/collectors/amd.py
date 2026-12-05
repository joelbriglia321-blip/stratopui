"""AMD devices from amdgpu sysfs and DRM fdinfo (read-only, unprivileged)."""
from __future__ import annotations

import os
import time
from pathlib import Path

from ..model import Device

GEN_BY_SPEED = {"2.5": 1, "5.0": 2, "8.0": 3, "16.0": 4, "32.0": 5, "64.0": 6}
PCI_IDS = ("/usr/share/misc/pci.ids", "/usr/share/hwdata/pci.ids")


def _read(p: Path) -> str | None:
    try:
        return p.read_text().strip()
    except OSError:
        return None


def _int(p: Path) -> int | None:
    s = _read(p)
    try:
        return int(s) if s is not None else None
    except ValueError:
        return None


def pci_name(vendor: str, device: str) -> str | None:
    """Look up a device name in the system pci.ids database."""
    vendor, device = vendor.lower().removeprefix("0x"), device.lower().removeprefix("0x")
    for path in PCI_IDS:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                in_vendor = False
                for line in fh:
                    if line.startswith("#") or not line.strip():
                        continue
                    if not line.startswith("\t"):
                        in_vendor = line.startswith(vendor + " ")
                    elif in_vendor and line.startswith("\t" + device + " "):
                        return line.strip()[len(device):].strip()
        except OSError:
            continue
    return None


class AmdCollector:
    def __init__(self, sys: str = "/sys", proc: str = "/proc"):
        self.sys = Path(sys)
        self.proc = Path(proc)
        self._cards = self._enumerate()
        self.ok = bool(self._cards)
        self.reason = None if self.ok else "no amdgpu devices"
        self._fd_prev: dict[tuple[str, str], tuple[float, int]] = {}

    def _enumerate(self) -> list[tuple[str, Path]]:
        seen, out = set(), []
        drm = self.sys / "class/drm"
        try:
            cards = sorted(p for p in drm.iterdir() if p.name.startswith("card") and "-" not in p.name)
        except OSError:
            return []
        for c in cards:
            dev = c / "device"
            try:
                driver = os.path.basename(os.readlink(dev / "driver"))
            except OSError:
                continue
            if driver != "amdgpu":
                continue
            pci = os.path.basename(os.path.realpath(dev)).lower()
            if pci in seen:
                continue
            seen.add(pci)
            out.append((pci, dev))
        return out

    def devices(self) -> list[Device]:
        out = []
        now = time.time()
        for pci, dev in self._cards:
            r: dict[str, str] = {}
            vend, devid = _read(dev / "vendor") or "", _read(dev / "device") or ""
            name = pci_name(vend, devid) or f"AMD GPU {devid}"
            vram_total = _int(dev / "mem_info_vram_total")
            # APUs report a small carve-out and no usable PCIe link; treat as integrated.
            integrated = vram_total is not None and vram_total <= 4 * 1024**3
            d = Device(key=pci, vendor="AMD", name=("AMD " + name) if not name.startswith("AMD") else name,
                       kind="integrated" if integrated else "discrete", provider="amdgpu sysfs",
                       vram_label="iGPU VRAM" if integrated else "VRAM", sampled_at=now, reasons=r)
            busy = _int(dev / "gpu_busy_percent")
            d.load_pct = float(busy) if busy is not None else None
            if busy is None:
                r["load_pct"] = "unsupported"
            d.vram_used, d.vram_total = _int(dev / "mem_info_vram_used"), vram_total
            hw = next(iter(sorted((dev / "hwmon").glob("hwmon*"))), None) if (dev / "hwmon").exists() else None
            if hw:
                t = _int(hw / "temp1_input")
                d.temp_c = t / 1000.0 if t is not None else None
                pw = _int(hw / "power1_average")
                if pw is None:
                    pw = _int(hw / "power1_input")
                d.power_w = pw / 1e6 if pw is not None else None
                cap = _int(hw / "power1_cap")
                d.power_cap_w = cap / 1e6 if cap else None
                rpm = _int(hw / "fan1_input")
                d.fan_rpm = float(rpm) if rpm is not None else None
                sclk, mclk = _int(hw / "freq1_input"), _int(hw / "freq2_input")
                d.clock_gfx_mhz = sclk / 1e6 if sclk else None
                d.clock_mem_mhz = mclk / 1e6 if mclk else None
            for f, v in (("temp_c", d.temp_c), ("power_w", d.power_w), ("fan", d.fan_rpm)):
                if v is None:
                    r[f] = "unsupported"
            if not integrated:
                spd = (_read(dev / "current_link_speed") or "").split(" ")[0]
                d.pcie_gen = GEN_BY_SPEED.get(spd)
                d.pcie_width = _int(dev / "current_link_width")
            r["pcie_rx"] = r["pcie_tx"] = "unsupported"
            out.append(d)
        return out

    def processes(self) -> list[dict]:
        """DRM fdinfo clients on amdgpu devices, deduplicated by (pdev, client-id). Readable PIDs only."""
        clients: dict[tuple[str, str], dict] = {}
        pcis = {p for p, _ in self._cards}
        if not pcis:
            return []
        try:
            pids = [p for p in self.proc.iterdir() if p.name.isdigit()]
        except OSError:
            return []
        now = time.monotonic()
        for pdir in pids:
            fdinfo = pdir / "fdinfo"
            try:
                entries = list(fdinfo.iterdir())
            except OSError:
                continue
            for e in entries:
                try:
                    text = e.read_text()
                except OSError:
                    continue
                if "drm-pdev" not in text:
                    continue
                kv = {}
                for line in text.splitlines():
                    k, _, v = line.partition(":")
                    kv[k.strip()] = v.strip()
                pdev = kv.get("drm-pdev", "").lower()
                cid = kv.get("drm-client-id")
                if pdev not in pcis or cid is None or (pdev, cid) in clients:
                    continue
                vram = kv.get("drm-memory-vram")
                vram_b = None
                if vram:
                    n, _, unit = vram.partition(" ")
                    mult = {"KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}.get(unit, 1)
                    vram_b = int(n) * mult
                gfx = kv.get("drm-engine-gfx", "").split(" ")[0]
                gpu_pct = None
                if gfx.isdigit():
                    ns = int(gfx)
                    prev = self._fd_prev.get((pdev, cid))
                    self._fd_prev[(pdev, cid)] = (now, ns)
                    if prev and now > prev[0] and ns >= prev[1]:
                        gpu_pct = min(100.0, 100.0 * (ns - prev[1]) / 1e9 / (now - prev[0]))
                clients[(pdev, cid)] = {"pid": int(pdir.name), "device_key": pdev, "type": "Graphics" if gfx else "Unknown",
                                        "gpu_mem": vram_b, "gpu_pct": gpu_pct}
        return list(clients.values())
