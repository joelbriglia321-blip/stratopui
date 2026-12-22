"""JSON output for --once --json and --discover --json. No args, prompts or credentials."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone

from .model import Device, Platform, Snapshot
from .stats import model_stats

SCHEMA_VERSION = 1
RECENT_MAX = 100


def iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def m(value, unit: str | None, source: str, sampled_at, reason: str | None = None) -> dict:
    return {"value": value, "unit": unit, "source": source, "sampled_at": iso(sampled_at),
            "status": "live" if value is not None else "n/a", "reason": None if value is not None else (reason or "unsupported")}


def device_json(d: Device) -> dict:
    s, t = d.provider, d.sampled_at
    r = d.reasons
    return {
        "key": d.key, "label": d.label, "vendor": d.vendor, "name": d.name, "kind": d.kind, "provider": d.provider,
        "uuid": d.uuid, "status": d.status,
        "load": m(d.load_pct, "percent", s, t, r.get("load_pct")),
        "vram_used": m(d.vram_used, "bytes", s, t, r.get("vram")),
        "vram_total": m(d.vram_total, "bytes", s, t, r.get("vram")),
        "vram_occupancy": m(round(d.vram_pct, 3) if d.vram_pct is not None else None, "percent", s, t),
        "vram_label": d.vram_label,
        "clock_graphics": m(d.clock_gfx_mhz, "MHz", s, t, r.get("clock_gfx_mhz")),
        "clock_memory": m(d.clock_mem_mhz, "MHz", s, t, r.get("clock_mem_mhz")),
        "temperature": m(d.temp_c, "celsius", s, t, r.get("temp_c")),
        "fan_target": m(d.fan_pct, "percent", s, t, r.get("fan_pct")),
        "fan_speed": m(d.fan_rpm, "rpm", s, t, r.get("fan")),
        "power": m(d.power_w, "W", s, t, r.get("power_w")),
        "power_cap": m(d.power_cap_w, "W", s, t, r.get("power_cap_w")),
        "pcie_generation": m(d.pcie_gen, None, s, t, r.get("pcie_gen")),
        "pcie_width": m(d.pcie_width, "lanes", s, t, r.get("pcie_width")),
        "pcie_rx": m(d.pcie_rx_bps, "bytes/s", s, t, r.get("pcie_rx")),
        "pcie_tx": m(d.pcie_tx_bps, "bytes/s", s, t, r.get("pcie_tx")),
    }


def platform_json(p: Platform) -> dict:
    return {
        "id": p.id, "kind": p.kind, "role": p.role, "name": p.name, "version": p.version, "endpoint": p.endpoint,
        "bind": p.bind, "port": p.port, "exposed_all_interfaces": p.exposed_all,
        "match": {"confidence": p.confidence, "evidence": [{"route": r, "status": s} for r, s in p.evidence]},
        "auth": p.auth, "status": p.status, "error": p.error,
        "runs_as": asdict(p.runs_as), "config_source": p.config_source,
        "loaded_models": [x.id for x in p.loaded_models],
        "models": [asdict(x) for x in p.models],
        "model_hints": p.model_hints,
        "devices": p.devices,
        "internal_ports": p.internal_ports,
        "activity": asdict(p.activity),
        "gpu_mem_bytes": p.gpu_bytes,
        "routes": p.routes,
    }


def discovery_json(snap: Snapshot) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": snap.mode,
        "captured_at": iso(snap.captured_at),
        "budget": {k: snap.discovery.get(k) for k in ("requests", "elapsed_s", "truncated")},
        "summary": {k: snap.discovery.get(k) for k in ("listeners", "probed", "platforms", "frontends", "skipped")},
        "listeners": [{"port": l.port, "bind": l.bind, "family": l.family, "via_connect": l.via_connect,
                       "owner": {"pid": l.owner.pid, "user": l.owner.user, "comm": l.owner.comm, "unit": l.owner.unit,
                                 "container": l.owner.container},
                       "decision": l.decision, "reason": l.reason, "platform": l.platform_id}
                      for l in snap.listeners],
        "platforms": [platform_json(p) for p in snap.platforms],
    }


def snapshot_json(snap: Snapshot, selected: Platform | None) -> dict:
    h = snap.host
    t = h.sampled_at
    requests = selected.requests if selected else []
    model = None
    if selected:
        pm = selected.primary_model
        a = selected.activity
        model = {
            "platform": selected.id, "id": pm.id if pm else None, "stage": a.stage, "stage_source": a.stage_source,
            "request_id": a.request_id, "output_tokens": a.output_tokens, "output_limit_tokens": a.output_cap,
            "decode_tok_per_s": a.decode_tok_s, "context_used_tokens": a.context_used,
            "context_limit_tokens": a.context_limit, "experts_resident": a.experts_resident,
            "experts_resident_bytes": a.experts_bytes, "experts_capacity": a.experts_capacity,
            "active_requests": a.active_requests, "queued_requests": a.queued_requests, "reason": a.reason,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": snap.mode,
        "captured_at": iso(snap.captured_at),
        "source_status": snap.source_status,
        "discovery": discovery_json(snap),
        "platforms": [platform_json(p) for p in snap.platforms],
        "selected_platform": selected.id if selected else None,
        "model": model,
        "host": {
            "cpu_busy": m(h.cpu_pct, "percent", "/proc/stat", t, h.reasons.get("cpu_pct")),
            "cores": h.cores, "threads": h.threads,
            "ram_used": m(h.ram_used, "bytes", "/proc/meminfo", t, h.reasons.get("ram")),
            "ram_total": m(h.ram_total, "bytes", "/proc/meminfo", t, h.reasons.get("ram")),
            "disk_read": m(h.disk_read_bps, "bytes/s", "/proc/diskstats", t, h.reasons.get("disk")),
            "disk_write": m(h.disk_write_bps, "bytes/s", "/proc/diskstats", t, h.reasons.get("disk")),
            "disk_scope": h.disk_scope,
        },
        "devices": [device_json(d) for d in snap.devices],
        "processes": [{"pid": p.pid, "user": p.user, "device": p.device_key, "type": p.type, "gpu_pct": p.gpu_pct,
                       "gpu_mem_bytes": p.gpu_mem, "vram_pct": p.vram_pct, "cpu_pct": p.cpu_pct,
                       "host_mem_bytes": p.host_mem, "command": p.command, "platform": p.platform_id,
                       "coverage": p.coverage} for p in snap.processes],
        "recent_requests": [{"id": r.id, "started_at": iso(r.started_at), "status": r.status,
                             "raw_finish": r.raw_finish, "prompt_tokens": r.prompt_tokens,
                             "reused_tokens": r.reused_tokens, "output_tokens": r.output_tokens,
                             "decode_tok_per_s": r.tok_s, "duration_s": r.duration_s,
                             "model": r.model, "prompt_tok_per_s": r.prompt_tok_s}
                            for r in requests[:RECENT_MAX]],
        "recent_requests_total": len(requests),
        "model_stats": [asdict(x) | {"last_at": iso(x.last_at)} for x in model_stats(requests)],
    }


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, default=str)
