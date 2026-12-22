"""Normalized, immutable-by-convention snapshot records shared by collectors, UI and JSON."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

STAGES = ("Idle", "Unloaded", "Loading", "Loaded", "Reading", "Generating", "Queued", "Error", "Unknown")


@dataclass
class Device:
    key: str  # normalized PCI address or provider UUID
    label: str = ""  # session label "GPU 0"
    vendor: str = ""
    name: str = ""
    kind: str = "discrete"  # discrete | integrated
    provider: str = ""
    uuid: str | None = None
    load_pct: float | None = None
    vram_used: int | None = None
    vram_total: int | None = None
    vram_label: str = "VRAM"
    clock_gfx_mhz: float | None = None
    clock_mem_mhz: float | None = None
    temp_c: float | None = None
    fan_pct: float | None = None
    fan_rpm: float | None = None
    power_w: float | None = None
    power_cap_w: float | None = None
    pcie_gen: int | None = None
    pcie_width: int | None = None
    pcie_rx_bps: float | None = None
    pcie_tx_bps: float | None = None
    status: str = "Live"
    reasons: dict[str, str] = field(default_factory=dict)
    sampled_at: float | None = None

    @property
    def vram_pct(self) -> float | None:
        if self.vram_used is None or not self.vram_total:
            return None
        return 100.0 * self.vram_used / self.vram_total

    @property
    def short_name(self) -> str:
        n = self.name
        for pre in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon ", "AMD "):
            if n.startswith(pre):
                n = n[len(pre):]
                break
        n = n.replace(" Blackwell Workstation Edition", "").replace(" Workstation Edition", "")
        if self.kind == "integrated" and self.vendor == "AMD":
            return "AMD iGPU"
        return n


@dataclass
class GpuProcess:
    pid: int
    device_key: str
    start_time: int | None = None
    user: str | None = None
    type: str = "Unknown"  # Compute | Graphics | Both | Unknown
    gpu_pct: float | None = None
    gpu_mem: int | None = None
    vram_pct: float | None = None
    cpu_pct: float | None = None
    host_mem: int | None = None
    command: str | None = None
    exe: str | None = None
    platform_id: str | None = None
    coverage: str = "Live"  # Live | Partial


@dataclass
class HostSample:
    cpu_pct: float | None = None
    cores: int | None = None
    threads: int | None = None
    ram_used: int | None = None
    ram_total: int | None = None
    disk_read_bps: float | None = None
    disk_write_bps: float | None = None
    disk_scope: str = "physical devices"
    reasons: dict[str, str] = field(default_factory=dict)
    sampled_at: float | None = None

    @property
    def ram_pct(self) -> float | None:
        if self.ram_used is None or not self.ram_total:
            return None
        return 100.0 * self.ram_used / self.ram_total


@dataclass
class ModelInfo:
    id: str
    state: str = "unknown"  # loaded | serving | loading | installed | available | unknown
    params: str | None = None
    quant: str | None = None
    family: str | None = None
    context: int | None = None
    disk_bytes: int | None = None
    resident_bytes: int | None = None
    vram_bytes: int | None = None
    expires_in_s: float | None = None
    keep_alive_s: float | None = None  # configured idle time before unload; 0 = never unloads
    source: str = ""

    @property
    def on_gpu_pct(self) -> float | None:
        if self.vram_bytes is None or not self.resident_bytes:
            return None
        return 100.0 * self.vram_bytes / self.resident_bytes


@dataclass
class Request:
    id: str
    started_at: float  # unix seconds
    status: str  # Done | Error | Cancelled | Unknown
    raw_finish: str | None = None
    prompt_tokens: int | None = None
    reused_tokens: int | None = None
    output_tokens: int | None = None
    tok_s: float | None = None
    duration_s: float | None = None
    model: str | None = None
    prompt_tok_s: float | None = None

    @property
    def ended_at(self) -> float:
        return self.started_at + (self.duration_s or 0.0)


@dataclass
class Activity:
    stage: str = "Unknown"
    stage_source: str = ""
    request_id: str | None = None
    output_tokens: int | None = None
    output_cap: int | None = None
    decode_tok_s: float | None = None
    context_used: int | None = None
    context_limit: int | None = None
    experts_resident: int | None = None
    experts_bytes: int | None = None
    experts_capacity: int | None = None
    active_requests: int | None = None
    queued_requests: int | None = None
    reason: str | None = None


@dataclass
class RunsAs:
    pid: int | None = None
    user: str | None = None
    comm: str | None = None
    unit: str | None = None
    container: str | None = None


@dataclass
class Platform:
    id: str  # session label P1 / F1
    kind: str
    name: str
    role: str = "engine"  # engine | frontend | gateway
    version: str | None = None
    probe_host: str = "127.0.0.1"
    port: int = 0
    bind: str = "127.0.0.1"
    exposed_all: bool = False
    confidence: str = "generic"
    evidence: list[tuple[str, str]] = field(default_factory=list)  # (route, status)
    auth: str = "none"  # none | required | env | rejected
    status: str = "Live"  # Live | Idle | Protected | Stale | Offline | Frontend
    runs_as: RunsAs = field(default_factory=RunsAs)
    config_source: str = ""
    models: list[ModelInfo] = field(default_factory=list)
    model_hints: list[dict[str, str]] = field(default_factory=list)
    pids: set[int] = field(default_factory=set)
    devices: list[str] = field(default_factory=list)  # device keys
    activity: Activity = field(default_factory=Activity)
    requests: list[Request] = field(default_factory=list)
    requests_reason: str | None = None
    routes: list[str] = field(default_factory=list)
    explicit: bool = False
    last_ok: float | None = None
    error: str | None = None
    internal_ports: list[int] = field(default_factory=list)
    gpu_bytes: int | None = None  # GPU memory held by this platform's linked processes
    unloaded: tuple[str, float] | None = None  # (model, time) of the last unload seen while watching

    @property
    def endpoint(self) -> str:
        host = f"[{self.probe_host}]" if ":" in self.probe_host else self.probe_host
        return f"http://{host}:{self.port}"

    @property
    def title(self) -> str:
        return f"{self.name} {self.version}" if self.version else self.name

    @property
    def loaded_models(self) -> list[ModelInfo]:
        if self.status == "Offline":
            return []  # the last known list is history, not a running model
        return [m for m in self.models if m.state in ("loaded", "serving")]

    @property
    def primary_model(self) -> ModelInfo | None:
        lm = self.loaded_models or [m for m in self.models if m.state == "loading" and self.status != "Offline"]
        return lm[0] if lm else None


@dataclass
class Owner:
    pid: int | None = None
    ppid: int | None = None
    start_time: int | None = None
    uid: int | None = None
    user: str | None = None
    comm: str | None = None
    exe: str | None = None
    unit: str | None = None
    container: str | None = None
    hints: dict[str, str] = field(default_factory=dict)  # allowlisted cmdline values only


@dataclass
class Listener:
    port: int
    bind: str
    family: str  # ipv4 | ipv6
    inode: int | None = None
    owner: Owner = field(default_factory=Owner)
    decision: str = "pending"  # platform | frontend | generic | protected | internal | skipped | not_http | tls | unknown_http | non_loopback_bind | not_probed
    reason: str = ""
    platform_id: str | None = None
    via_connect: bool = False


@dataclass
class LogEntry:
    t: float
    source: str
    severity: str
    message: str


@dataclass
class Snapshot:
    mode: str  # live | demo | snapshot
    captured_at: float
    host: HostSample = field(default_factory=HostSample)
    devices: list[Device] = field(default_factory=list)
    processes: list[GpuProcess] = field(default_factory=list)
    platforms: list[Platform] = field(default_factory=list)
    listeners: list[Listener] = field(default_factory=list)
    discovery: dict[str, Any] = field(default_factory=dict)
    source_status: dict[str, dict[str, Any]] = field(default_factory=dict)
    history: dict[str, list[tuple[float, float | None, float | None]]] = field(default_factory=dict)
    logs: list[LogEntry] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def platform(self, pid: str | None) -> Platform | None:
        return next((p for p in self.platforms if p.id == pid), None)

    def device(self, key: str | None) -> Device | None:
        return next((d for d in self.devices if d.key == key), None)
