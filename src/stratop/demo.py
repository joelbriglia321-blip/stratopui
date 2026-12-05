"""Demo source built exclusively from the checked-in fixture. No host, socket, driver or HTTP access."""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime
from importlib import resources

from .fmt import GIB, KIB, MIB
from .model import (Device, GpuProcess, HostSample, Listener, ModelInfo, Owner, Platform, RunsAs, Snapshot)
from .platforms.strata import parse_telemetry


def _fixture() -> dict:
    return json.loads(resources.files("stratop").joinpath("fixtures/demo.json").read_text())


def _clock(hms: str) -> float:
    t = datetime.strptime(hms, "%H:%M:%S.%f" if "." in hms else "%H:%M:%S").time()
    return datetime.combine(date.today(), t).timestamp()


def _gib(v):
    return None if v is None else int(round(v * GIB))


def build_demo_snapshot(now: float | None = None) -> Snapshot:
    fx = _fixture()
    now = now or time.time()
    snap = Snapshot(mode="demo", captured_at=now)
    h = fx["host"]
    snap.host = HostSample(cpu_pct=h["cpu_pct"], cores=h["cores"], threads=h["threads"], ram_used=_gib(h["ram_used_gib"]),
                           ram_total=_gib(h["ram_total_gib"]), disk_read_bps=h["disk_read_mib_s"] * MIB,
                           disk_write_bps=h["disk_write_mib_s"] * MIB, disk_scope=h["disk_scope"], sampled_at=now)
    for d in fx["devices"]:
        dev = Device(key=d["key"], label=d["label"], vendor=d["vendor"], name=d["name"], kind=d["kind"],
                     provider=d["provider"], vram_label=d.get("vram_label", "VRAM"), load_pct=d.get("load_pct"),
                     vram_used=_gib(d.get("vram_used_gib")), vram_total=_gib(d.get("vram_total_gib")),
                     clock_gfx_mhz=d.get("clock_gfx_mhz"), clock_mem_mhz=d.get("clock_mem_mhz"), temp_c=d.get("temp_c"),
                     fan_pct=d.get("fan_pct"), power_w=d.get("power_w"), power_cap_w=d.get("power_cap_w"),
                     pcie_gen=d.get("pcie_gen"), pcie_width=d.get("pcie_width"), sampled_at=now)
        if "pcie_rx_mib_s" in d:
            dev.pcie_rx_bps = d["pcie_rx_mib_s"] * MIB
        if "pcie_rx_kib_s" in d:
            dev.pcie_rx_bps = d["pcie_rx_kib_s"] * KIB
        if "pcie_tx_mib_s" in d:
            dev.pcie_tx_bps = d["pcie_tx_mib_s"] * MIB
        for f in ("fan_pct", "power_w", "power_cap_w", "pcie_gen"):
            if getattr(dev, f) is None:
                dev.reasons[f] = "unsupported"
        snap.devices.append(dev)
    by_key = {d.key: d for d in snap.devices}
    for p in fx["processes"]:
        dev = by_key[p["device"]]
        mem = p["gpu_mem_mib"] * MIB if p["gpu_mem_mib"] is not None else None
        snap.processes.append(GpuProcess(
            pid=p["pid"], device_key=p["device"], user=p["user"], type=p["type"], gpu_pct=p["gpu_pct"], gpu_mem=mem,
            vram_pct=100.0 * mem / dev.vram_total if mem is not None and dev.vram_total else None, cpu_pct=p["cpu_pct"],
            host_mem=p["host_mem_mib"] * MIB, command=p["command"], platform_id=p.get("platform")))

    # P1 STRATA through the real telemetry mapper
    tel = json.loads(json.dumps(fx["strata_telemetry"]))
    for r in tel["recent"]:
        r["time"] = _clock(r["time"])
    p1 = Platform(id="P1", kind="strata", name="STRATA", version="0.1.26", port=8080, confidence="confirmed",
                  evidence=[("GET /v1/telemetry", "200")], auth="env", status="Live",
                  runs_as=RunsAs(pid=397728, user="operator", comm="llama-server"), config_source="port from command-line flag",
                  routes=["GET /v1/telemetry"], devices=["0000:01:00.0"], last_ok=now)
    parse_telemetry(tel, p1, now, {})
    p1.activity.experts_bytes = 31 * GIB
    p2 = Platform(id="P2", kind="ollama", name="Ollama", version="0.12.6", port=11434, confidence="confirmed",
                  evidence=[("GET /", "200")], status="Live",
                  runs_as=RunsAs(pid=1893, user="ollama", comm="ollama", unit="ollama.service"),
                  config_source="default port (OLLAMA_HOST unset)", internal_ports=[41877],
                  routes=["GET /", "GET /api/version", "GET /api/ps", "GET /api/tags"], devices=["0000:0c:00.0"],
                  last_ok=now, requests_reason="Ollama does not expose request history or queue state")
    for m in fx["ollama_models"]:
        p2.models.append(ModelInfo(id=m["id"], state=m["state"], params=m.get("params"), quant=m.get("quant"),
                                   family=m.get("family"), context=m.get("context"), disk_bytes=_gib(m.get("disk_gib")),
                                   resident_bytes=_gib(m.get("resident_gib")), vram_bytes=_gib(m.get("vram_gib")),
                                   expires_in_s=m.get("expires_in_s"),
                                   source="/api/ps" if m["state"] == "loaded" else "/api/tags"))
    p2.activity.stage, p2.activity.stage_source, p2.activity.reason = "Loaded", "/api/ps", "not_exposed_by_platform"
    p2.activity.context_limit = 8192
    p3 = Platform(id="P3", kind="lmstudio", name="LM Studio", port=1234, confidence="confirmed",
                  evidence=[("GET /api/v0/models", "200")], status="Idle",
                  runs_as=RunsAs(pid=5120, user="operator", comm="lm-studio"), config_source="default port",
                  routes=["GET /api/v0/models"], last_ok=now, requests_reason="LM Studio does not expose request history")
    p3.models = [ModelInfo(id=m["id"], state=m["state"], quant=m.get("quant"), context=m.get("context"),
                           source="/api/v0/models") for m in fx["lmstudio_models"]]
    p3.activity.stage, p3.activity.stage_source, p3.activity.reason = "Idle", "/api/v0/models", "not_exposed_by_platform"
    f1 = Platform(id="F1", kind="openwebui", name="Open WebUI", role="frontend", port=3000, bind="0.0.0.0", exposed_all=True,
                  confidence="frontend", evidence=[("GET /api/config", "200")], status="Frontend",
                  runs_as=RunsAs(user="root", comm="docker-proxy"), config_source="Docker published port",
                  requests_reason="frontends are not model hosts")
    f1.activity.reason = "frontend: not a model host"
    snap.platforms = [p1, p2, p3, f1]
    for p in snap.platforms:
        p.pids = {gp.pid for gp in snap.processes if gp.platform_id == p.id}
    for l in fx["listeners"]:
        snap.listeners.append(Listener(port=l["port"], bind=l["bind"], family="ipv4",
                                       owner=Owner(pid=l.get("pid"), user=l.get("user"), comm=l.get("comm"), unit=l.get("unit")),
                                       decision=l["decision"], reason=l.get("reason", ""), platform_id=l.get("platform")))
    snap.discovery = {"listeners": 9, "probed": 5, "platforms": 3, "frontends": 1, "skipped": 3, "requests": 14,
                      "elapsed_s": 1.4, "truncated": False, "credentials_sent": 0, "enabled": True}
    # deterministic 120 s histories ending at the current samples
    for d in snap.devices:
        pts = []
        for i in range(121):
            t = now - 120 + i
            if d.label == "GPU 0":
                load = 99.0 if i == 120 else (88.0 if 68 <= i <= 80 else 96 + 3 * math.sin(i / 6))
                vram = 38.8 if i < 50 else d.vram_pct
            elif d.label == "GPU 1":
                load, vram = 0.0, (4.4 if i < 24 else 40.0 if i < 28 else d.vram_pct)
            else:
                load, vram = 0.0, d.vram_pct
            pts.append((t, load, vram))
        snap.history[d.key] = pts
    snap.source_status = {k: {"status": "demo"} for k in ("host", "nvidia", "amd", "processes", "discovery", "platforms")}
    return snap


class DemoSource:
    mode = "demo"

    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self.logs = []

    def collect(self, with_discovery: bool = True) -> Snapshot:
        return build_demo_snapshot()

    def request_discovery(self):
        pass
