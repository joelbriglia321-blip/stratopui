"""Command-line entry point (section 3 of the brief)."""
from __future__ import annotations

import argparse
import os
import sys
import time
from urllib.parse import urlsplit

from . import __version__
from .jsonout import discovery_json, dumps, snapshot_json
from .platforms import KINDS

KIND_ALIASES = {"llama.cpp": "llamacpp", "llama-cpp": "llamacpp", "llama-swap": "llamaswap", "lm-studio": "lmstudio", "openai": "openai-compat",
                "text-generation-webui": "textgen-webui", "open-webui": "openwebui"}


class UsageError(Exception):
    pass


def norm_kind(k: str) -> str:
    k = k.strip().lower()
    k = KIND_ALIASES.get(k, k)
    if k not in KINDS:
        raise UsageError(f"unknown platform kind '{k}' (known: {', '.join(KINDS)})")
    return k


def parse_endpoint(spec: str) -> tuple[str | None, str, int]:
    """[KIND=]http://127.0.0.1:PORT or http://[::1]:PORT, root path only."""
    kind = None
    if "=" in spec.split("://", 1)[0]:
        k, _, spec = spec.partition("=")
        kind = norm_kind(k)
    u = urlsplit(spec)
    if u.scheme != "http":
        raise UsageError(f"endpoint must use http:// (got {spec!r})")
    if u.username or u.password:
        raise UsageError("endpoint must not contain user info")
    if u.hostname not in ("127.0.0.1", "::1"):
        raise UsageError("endpoint host must be 127.0.0.1 or [::1] (loopback only)")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise UsageError("endpoint must be an origin without path, query or fragment")
    try:
        port = u.port
    except ValueError:
        port = None
    if not port:
        raise UsageError("endpoint must include a port")
    return kind, u.hostname, port


def parse_credentials(specs: list[str]) -> dict[str, str]:
    creds = {}
    for s in specs:
        if "=" in s:
            k, _, name = s.partition("=")
            kind = norm_kind(k)
        else:
            kind, name = "strata", s
        val = os.environ.get(name)
        if not val:
            raise UsageError(f"environment variable {name} is not set (needed for --credential-env)")
        creds[kind] = val
    return creds


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stratop",
        description="Read-only Ubuntu terminal monitor for local LLM platforms, models and GPUs. "
                    "Platforms are discovered on loopback automatically.",
        epilog="From Windows/PowerShell: ssh -t user@gpu-host stratop")
    p.add_argument("--version", action="version", version=f"stratop {__version__}")
    p.add_argument("--demo", action="store_true", help="use checked-in synthetic fixtures only")
    p.add_argument("--once", action="store_true", help="collect one snapshot and exit (requires --json)")
    p.add_argument("--json", action="store_true", help="print JSON (with --once or --discover)")
    p.add_argument("--discover", action="store_true", help="run one platform discovery pass, print it and exit")
    p.add_argument("--no-discover", action="store_true", help="disable automatic platform discovery")
    p.add_argument("--discover-ports", metavar="LIST", help="restrict fingerprinting to ports/ranges, e.g. 1234,8000-8010")
    p.add_argument("--discover-interval", type=float, default=30.0, metavar="SECONDS", help="socket rescan period (10-600, default 30)")
    p.add_argument("--platform", metavar="KIND|ID", help="initially selected platform (e.g. ollama or P2)")
    p.add_argument("--device", metavar="PCI_ADDRESS", help="initially selected GPU, e.g. 0000:01:00.0")
    p.add_argument("--interval", type=float, default=1.0, metavar="SECONDS", help="polling interval (0.5-10, default 1.0)")
    p.add_argument("--endpoint", action="append", default=[], metavar="[KIND=]URL", help="explicit loopback platform endpoint (repeatable)")
    p.add_argument("--credential-env", action="append", default=[], metavar="[KIND=]NAME", help="env var holding a platform key (repeatable)")
    p.add_argument("--strata-metrics", action="store_true", help="opt into supplemental STRATA JSON /metrics")
    p.add_argument("--metrics-credential-env", metavar="NAME", help="env var for the supplemental /metrics route only")
    p.add_argument("--strata-snapshot", metavar="PATH", help="read the local STRATA snapshot file contract")
    p.add_argument("--ascii", action="store_true", help="ASCII borders, bars and plot marks")
    return p


def validate(a) -> None:
    if a.once != a.json and not (a.json and a.discover):
        raise UsageError("--once and --json must be used together (or --discover --json)")
    if a.once and a.discover:
        raise UsageError("use either --once --json or --discover [--json]")
    if not 0.5 <= a.interval <= 10.0:
        raise UsageError("--interval must be between 0.5 and 10.0")
    if not 10 <= a.discover_interval <= 600:
        raise UsageError("--discover-interval must be between 10 and 600")
    if sum(bool(x) for x in (a.demo, a.strata_snapshot, a.endpoint)) > 1:
        raise UsageError("--demo, --strata-snapshot and --endpoint are mutually exclusive sources")
    if a.strata_snapshot and a.discover:
        raise UsageError("--discover cannot be combined with --strata-snapshot")
    if (a.strata_metrics or a.metrics_credential_env) and not a.endpoint:
        raise UsageError("--strata-metrics/--metrics-credential-env require --endpoint")
    if a.metrics_credential_env and not a.strata_metrics:
        raise UsageError("--metrics-credential-env requires --strata-metrics")
    if a.credential_env and (a.demo or a.strata_snapshot):
        raise UsageError("--credential-env applies to live platform endpoints only")


def hostport(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def print_discovery_table(snap, out=None) -> None:
    out = out or sys.stdout
    color = out.isatty() and os.environ.get("NO_COLOR") is None
    C = {"b": "\033[1m", "g": "\033[32m", "y": "\033[33m", "c": "\033[36m", "d": "\033[2m", "m": "\033[35m", "0": "\033[0m"}
    c = (lambda k, s: f"{C[k]}{s}{C['0']}") if color else (lambda k, s: s)
    d = snap.discovery
    mode = " (demo fixture)" if snap.mode == "demo" else ""
    out.write(c("b", f"stratop {__version__}") + f" · local platform discovery{mode} · loopback only · no credentials sent\n")
    out.write(f"listeners {d.get('listeners', 0)} · probed {d.get('probed', 0)} · platforms {d.get('platforms', 0)} · "
              f"frontends {d.get('frontends', 0)} · skipped {d.get('skipped', 0)} · {d.get('elapsed_s', 0)} s\n\n")
    cols = [("ID", 4), ("PLATFORM", 18), ("ENDPOINT", 18), ("OWNER", 26), ("MATCH", 26), ("MODEL", 0)]
    out.write(c("b", "".join(h.ljust(w) if w else h for h, w in cols)) + "\n")
    hints = []
    for p in snap.platforms:
        o = p.runs_as
        owner = f"{o.unit or o.comm or '?'} · {o.user or o.pid or '?'}" if (o.unit or o.comm) else "unknown owner"
        match = f"{p.confidence} · {p.evidence[0][0].replace('GET ', '') if p.evidence else ''}"
        if p.auth == "required":
            match = f"{p.confidence} · auth required"
        if p.role != "engine":
            models = "not a model host"
        elif p.loaded_models:
            models = ", ".join(m.id for m in p.loaded_models[:2]) + (f" +{len(p.loaded_models) - 2}" if len(p.loaded_models) > 2 else "")
            inst = len([m for m in p.models if m.state == "installed"])
            avail = len([m for m in p.models if m.state == "available"])
            models += "  loaded" + (f" · {inst} installed" if inst else "") + (f" · {avail} available" if avail else "")
        elif p.model_hints:
            models = p.model_hints[0]["id"] + " *"
            hints.append("* model from the owning process's model flag (value only); confirm with the platform API")
        else:
            inst = len([m for m in p.models if m.state in ("installed", "available")])
            word = "installed" if any(m.state == "installed" for m in p.models) else "available"
            models = (f"{p.primary_model.id}  loading" if p.primary_model else "none loaded") + (f" · {inst} {word}" if inst else "")
        col = "g" if p.status in ("Live", "Idle") and p.confidence == "confirmed" else "y" if p.status in ("Protected", "Offline") or p.confidence in ("likely", "protected") else "c"
        ep = hostport(p.bind if p.exposed_all else p.probe_host, p.port)
        row = [c("m", p.id.ljust(4)), c(col, (p.title)[:17].ljust(18)), ep[:17].ljust(18), owner[:25].ljust(26),
               match[:25].ljust(26), models]
        out.write("".join(row) + "\n")
        if p.exposed_all:
            hints.append(f"! {p.name} :{p.port} is exposed on all interfaces ({p.bind})")
        if p.auth == "required":
            hints.append(f"hint: stratop --credential-env {p.kind}=YOUR_KEY_VARIABLE")
    other = [l for l in snap.listeners if l.decision in ("skipped", "not_http", "tls", "unknown_http", "non_loopback_bind",
                                                         "internal", "not_probed")]
    # Skipped listeners sharing a reason (privileged ports, databases) collapse to one line each.
    groups: dict[str, list] = {}
    for l in other:
        if l.decision == "skipped":
            groups.setdefault(l.reason, []).append(l)
    shown = set()
    for l in other:
        if l.decision == "skipped" and len(groups[l.reason]) > 2:
            if l.reason not in shown:
                shown.add(l.reason)
                ports = ",".join(map(str, sorted({x.port for x in groups[l.reason]})))
                out.write(c("d", f"{'--'.ljust(4)}{'skipped'.ljust(18)}{f'{len(groups[l.reason])} listeners'.ljust(18)}"
                                 f"{('ports ' + ports)[:43].ljust(44)}{l.reason}") + "\n")
            continue
        who = l.owner.comm or "unknown owner"
        out.write(c("d", f"{'--'.ljust(4)}{l.decision[:17].ljust(18)}{hostport(l.bind, l.port)[:17].ljust(18)}"
                         f"{who[:25].ljust(26)}{l.reason}") + "\n")
    if not snap.platforms:
        out.write("\nNo platform detected. Is the platform running and bound to 127.0.0.1, ::1 or all interfaces?\n")
    out.write("\n")
    for h in dict.fromkeys(hints):
        out.write(c("y" if h.startswith("!") else "c", h) + "\n")


def select_platform(snap, spec: str | None):
    eng = [p for p in snap.platforms if p.role == "engine"]
    if spec:
        s = spec.strip()
        for p in snap.platforms:
            if p.id.lower() == s.lower():
                return p, None
        try:
            k = norm_kind(s)
            for p in eng:
                if p.kind == k:
                    return p, None
        except UsageError:
            pass
        msg = f"platform '{spec}' not found"
    else:
        msg = None
    active = [p for p in eng if p.activity.active_requests]
    loaded = [p for p in eng if p.confidence == "confirmed" and p.loaded_models]
    pick = (active or loaded or eng or [None])[0]
    return pick, msg


def make_source(a, credentials):
    if a.demo:
        from .demo import DemoSource
        return DemoSource(a.interval)
    from .discovery.engine import DiscoveryEngine, parse_ports
    from .sampler import LiveSampler
    explicit = [parse_endpoint(e) for e in a.endpoint]
    ports = parse_ports(a.discover_ports)
    snap_reader = None
    if a.strata_snapshot:
        from .snapshot_file import SnapshotFileReader
        snap_reader = SnapshotFileReader(a.strata_snapshot, a.interval)
    engine = DiscoveryEngine(ports=ports, explicit=explicit,
                             enabled=not a.no_discover and not a.strata_snapshot)
    src = LiveSampler(interval=a.interval, discovery=engine, credentials=credentials,
                      discover_interval=a.discover_interval)
    if snap_reader:
        src.snapshot_reader = snap_reader
        orig = src.collect

        def collect(with_discovery=True):
            p = snap_reader.read()
            src.platforms = [p] if p else []
            s = orig(with_discovery=False)
            s.mode = "snapshot"
            s.source_status["strata_snapshot"] = {"status": "error" if snap_reader.error else (p.status.lower() if p else "absent"),
                                                 "reason": snap_reader.error, "path": a.strata_snapshot}
            return s

        src.poll_platforms = lambda now: None
        src.collect = collect
    return src


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    try:
        validate(a)
        for e in a.endpoint:
            parse_endpoint(e)
        if a.discover_ports:
            from .discovery.engine import parse_ports
            try:
                parse_ports(a.discover_ports)
            except ValueError as e:
                raise UsageError(str(e))
        credentials = parse_credentials(a.credential_env)
        if a.metrics_credential_env and not os.environ.get(a.metrics_credential_env):
            raise UsageError(f"environment variable {a.metrics_credential_env} is not set")
    except UsageError as e:
        parser.print_usage(sys.stderr)
        print(f"stratop: error: {e}", file=sys.stderr)
        return 2
    try:
        src = make_source(a, credentials)
        if a.discover:
            if a.demo:
                snap = src.collect()
            else:
                src.run_discovery()
                snap = src.collect(with_discovery=False)
            if a.json:
                print(dumps(discovery_json(snap)))
            else:
                print_discovery_table(snap)
            return 0
        if a.once:
            if a.demo:
                snap = src.collect()
            else:
                src.collect()
                time.sleep(a.interval)
                snap = src.collect(with_discovery=False)
            sel, _ = select_platform(snap, a.platform)
            print(dumps(snapshot_json(snap, sel)))
            return 0
        from .tui.app import StratopApp
        app = StratopApp(src, interval=a.interval, ascii_mode=a.ascii or not _utf8(), platform=a.platform,
                             device=a.device)
        app.run()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:  # unexpected fatal error
        print(f"stratop: fatal: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


def _utf8() -> bool:
    enc = (sys.stdout.encoding or "").lower()
    lang = " ".join(os.environ.get(k, "") for k in ("LC_ALL", "LC_CTYPE", "LANG")).lower()
    return "utf" in enc or "utf" in lang
