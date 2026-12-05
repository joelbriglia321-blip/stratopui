"""NVIDIA devices and processes through NVML (nvidia-ml-py). Each capability fails independently."""
from __future__ import annotations

import time

from ..model import Device


def norm_pci(bus_id) -> str:
    """'00000000:01:00.0' -> '0000:01:00.0' (lower case)."""
    if isinstance(bus_id, bytes):
        bus_id = bus_id.decode()
    s = str(bus_id).strip().lower()
    dom, _, rest = s.partition(":")
    if rest and len(dom) > 4:
        dom = dom[-4:]
    return f"{dom}:{rest}" if rest else s


class NvidiaCollector:
    def __init__(self):
        self.ok = False
        self.reason = None
        self.version = None
        self._nv = None
        self._handles = []
        self._last_ts: dict[int, int] = {}
        try:
            import pynvml as nv  # provided by nvidia-ml-py

            nv.nvmlInit()
            self._nv = nv
            self.ok = True
            try:
                self.version = nv.nvmlSystemGetDriverVersion()
                if isinstance(self.version, bytes):
                    self.version = self.version.decode()
            except Exception:
                pass
            for i in range(nv.nvmlDeviceGetCount()):
                self._handles.append(nv.nvmlDeviceGetHandleByIndex(i))
        except ImportError:
            self.reason = "nvidia-ml-py not installed"
        except Exception as e:  # driver/library missing
            self.reason = f"NVML unavailable: {type(e).__name__}"
            self.ok = False

    def _try(self, fn, *a, reasons=None, name=None):
        try:
            return fn(*a)
        except Exception as e:
            if reasons is not None and name:
                msg = type(e).__name__
                reasons[name] = "unsupported" if "NotSupported" in msg else "permission_denied" if "NoPermission" in msg else "source_unavailable"
            return None

    def devices(self) -> list[tuple[Device, object]]:
        if not self.ok:
            return []
        nv = self._nv
        out = []
        now = time.time()
        for h in self._handles:
            r: dict[str, str] = {}
            pci = self._try(nv.nvmlDeviceGetPciInfo, h)
            key = norm_pci(pci.busId) if pci is not None else None
            name = self._try(nv.nvmlDeviceGetName, h) or "NVIDIA GPU"
            if isinstance(name, bytes):
                name = name.decode()
            uuid = self._try(nv.nvmlDeviceGetUUID, h)
            if isinstance(uuid, bytes):
                uuid = uuid.decode()
            d = Device(key=key or uuid or f"nvml:{len(out)}", vendor="NVIDIA", name=name, provider="NVML",
                       uuid=uuid, sampled_at=now, reasons=r)
            util = self._try(nv.nvmlDeviceGetUtilizationRates, h, reasons=r, name="load_pct")
            d.load_pct = float(util.gpu) if util is not None else None
            mem = self._try(nv.nvmlDeviceGetMemoryInfo, h, reasons=r, name="vram")
            if mem is not None:
                d.vram_used, d.vram_total = int(mem.used), int(mem.total)
            g = self._try(nv.nvmlDeviceGetClockInfo, h, nv.NVML_CLOCK_GRAPHICS, reasons=r, name="clock_gfx_mhz")
            m = self._try(nv.nvmlDeviceGetClockInfo, h, nv.NVML_CLOCK_MEM, reasons=r, name="clock_mem_mhz")
            d.clock_gfx_mhz = float(g) if g is not None else None
            d.clock_mem_mhz = float(m) if m is not None else None
            t = self._try(nv.nvmlDeviceGetTemperature, h, nv.NVML_TEMPERATURE_GPU, reasons=r, name="temp_c")
            d.temp_c = float(t) if t is not None else None
            f = self._try(nv.nvmlDeviceGetFanSpeed, h, reasons=r, name="fan_pct")
            d.fan_pct = float(f) if f is not None else None
            p = self._try(nv.nvmlDeviceGetPowerUsage, h, reasons=r, name="power_w")
            d.power_w = p / 1000.0 if p is not None else None
            c = self._try(nv.nvmlDeviceGetEnforcedPowerLimit, h, reasons=r, name="power_cap_w")
            d.power_cap_w = c / 1000.0 if c is not None else None
            d.pcie_gen = self._try(nv.nvmlDeviceGetCurrPcieLinkGeneration, h, reasons=r, name="pcie_gen")
            d.pcie_width = self._try(nv.nvmlDeviceGetCurrPcieLinkWidth, h, reasons=r, name="pcie_width")
            # NVML documents KB/s; adopted as KiB/s as in nvtop (see README units note).
            rx = self._try(nv.nvmlDeviceGetPcieThroughput, h, nv.NVML_PCIE_UTIL_RX_BYTES, reasons=r, name="pcie_rx")
            tx = self._try(nv.nvmlDeviceGetPcieThroughput, h, nv.NVML_PCIE_UTIL_TX_BYTES, reasons=r, name="pcie_tx")
            d.pcie_rx_bps = rx * 1024.0 if rx is not None else None
            d.pcie_tx_bps = tx * 1024.0 if tx is not None else None
            out.append((d, h))
        return out

    def processes(self, handle, device_key: str) -> list[dict]:
        """[{pid, type, gpu_mem, gpu_pct}] merged across compute/graphics, without double-counting VRAM."""
        if not self.ok:
            return []
        nv = self._nv
        rows: dict[int, dict] = {}
        for typ, fn in (("Compute", "nvmlDeviceGetComputeRunningProcesses"),
                        ("Graphics", "nvmlDeviceGetGraphicsRunningProcesses")):
            procs = self._try(getattr(nv, fn), handle) or []
            for p in procs:
                mem = getattr(p, "usedGpuMemory", None)
                mem = int(mem) if isinstance(mem, int) and mem >= 0 else None
                r = rows.get(p.pid)
                if r is None:
                    rows[p.pid] = {"pid": p.pid, "type": typ, "gpu_mem": mem, "gpu_pct": None}
                else:
                    r["type"] = "Both"
                    if r["gpu_mem"] is None:
                        r["gpu_mem"] = mem
                    elif mem is not None:
                        r["gpu_mem"] = max(r["gpu_mem"], mem)
        # per-process SM utilization samples since our last poll
        last = self._last_ts.get(id(handle), 0)
        samples = self._try(nv.nvmlDeviceGetProcessUtilization, handle, last)
        if samples:
            newest = last
            for s in samples:
                if s.pid in rows:
                    rows[s.pid]["gpu_pct"] = float(s.smUtil)
                newest = max(newest, s.timeStamp)
            self._last_ts[id(handle)] = newest
        return list(rows.values())
