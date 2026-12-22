"""Pure Rich renderers for the views. All untrusted strings go through Text (never markup)."""
from __future__ import annotations

import time
from datetime import datetime

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .. import fmt
from ..model import Device, Platform, Request, Snapshot
from ..stats import ModelStats

MINT, CYAN, AMBER, VIOLET, RED = "#57dfa6", "#5ec3ee", "#f0b44a", "#b39cff", "#ff7070"
FG, DIM, BRIGHT, BORDER, TRACK = "#c9d4dc", "#6f808c", "#eef3f6", "#2a3a46", "#1c2a33"


class Glyphs:
    def __init__(self, ascii_mode: bool):
        self.ascii = ascii_mode
        self.box = box.ASCII if ascii_mode else box.SQUARE
        self.bar = "=" if ascii_mode else "━"
        self.track = "-" if ascii_mode else "━"
        self.spark = " .:-=+*#" if ascii_mode else "▁▂▃▄▅▆▇█"
        self.dot_on, self.dot_off = ("*", "o") if ascii_mode else ("●", "○")
        self.sep = "|" if ascii_mode else "•"
        self.arrow = "->" if ascii_mode else "→"
        self.ell = "..." if ascii_mode else "…"


def t(s, style=FG) -> Text:
    return Text(fmt.clean(s) if not isinstance(s, Text) else s.plain, style=style)


def join(*parts) -> Text:
    out = Text()
    for p in parts:
        if isinstance(p, Text):
            out.append_text(p)
        elif isinstance(p, tuple):
            out.append(fmt.clean(p[0], 400), style=p[1] if len(p) > 1 else FG)
        elif p:
            out.append(fmt.clean(p, 400), style=FG)
    return out


def bar(frac: float | None, width: int, color: str, g: Glyphs) -> Text:
    width = max(1, width)
    if frac is None:
        return Text(g.track * width, style=TRACK)
    n = max(0, min(width, round(width * frac)))
    return join((g.bar * n, color), (g.track * (width - n), TRACK))


def spark(values, g: Glyphs, n: int = 10, lo: float = 0.0, hi: float | None = None) -> Text:
    vals = [v for v in values if v is not None][-n:]
    if not vals:
        return Text("")
    top = hi if hi is not None else max(max(vals), 1e-9)
    s = ""
    for v in vals:
        idx = 0 if top <= lo else int((min(v, top) - lo) / (top - lo) * (len(g.spark) - 1) + 0.5)
        s += g.spark[max(0, min(len(g.spark) - 1, idx))]
    return Text(s)


def panel(body, title: str | None = None, color: str = BORDER, g: Glyphs | None = None, title_style=FG,
          subtitle: str | None = None) -> Panel:
    return Panel(body, title=Text(f" {title} ", style=f"bold {title_style}") if title else None,
                 title_align="left", subtitle=Text(f" {subtitle} ", style=DIM) if subtitle else None,
                 subtitle_align="right", border_style=color, box=g.box if g else box.SQUARE, padding=(0, 1))


def grid(cells, cols: int):
    tb = Table.grid(expand=True, padding=(0, 1))
    for _ in range(cols):
        tb.add_column(ratio=1)
    row = []
    for c in cells:
        row.append(c)
        if len(row) == cols:
            tb.add_row(*row)
            row = []
    if row:
        tb.add_row(*(row + [""] * (cols - len(row))))
    return tb


def lr(left: Text, right: Text) -> Table:
    tb = Table.grid(expand=True)
    tb.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    tb.add_column(justify="right", no_wrap=True)
    if right.plain:
        right = Text("  ") + right
    tb.add_row(left, right)
    return tb


def hostport(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


# ---------------------------------------------------------------- frame
def header(snap: Snapshot, view: str, sel: Platform | None, dev: Device | None, frozen: bool, interval: float,
           g: Glyphs, width: int = 200) -> Group:
    badge = {"demo": " DEMO FIXTURE ", "live": " LIVE ", "snapshot": " SNAPSHOT "}.get(snap.mode, snap.mode)
    right1 = join((" FROZEN ", f"bold black on {AMBER}"), "  ") if frozen else Text("")
    right1.append(badge, style=f"bold {MINT} on #163f33")
    l1 = join(("stratop", f"bold {BRIGHT}"), ("  ·  ", DIM), (view, FG))
    if sel:
        pm = sel.primary_model
        ctx = pm.context if pm and pm.context else sel.activity.context_limit
        l2 = join((f"{sel.id} {sel.title}", f"bold {VIOLET}"), (f" {g.sep} ", DIM), (sel.endpoint, FG))
        if pm:
            l2.append_text(join((f" {g.sep} ", DIM), (pm.id, FG)))
        elif sel.model_hints:
            l2.append_text(join((f" {g.sep} ", DIM), (sel.model_hints[0]["id"] + " (cmdline)", DIM)))
        if ctx:
            l2.append_text(join((f" {g.sep} ", DIM), (f"{fmt.ctx_short(ctx)} context", FG)))
        if dev:
            l2.append_text(join((f" {g.sep} ", DIM), (dev.label, CYAN)))
    else:
        l2 = join(("No platform detected", AMBER), (f" — 7 Connect explains why", DIM))
    eng = len([p for p in snap.platforms if p.role == "engine"])
    r2 = Text(f"platforms {eng} {g.sep} devices {len(snap.devices)} {g.sep} interval {interval:g} s", style=DIM)
    if width < 140:
        r2 = Text("")
    return Group(lr(l1, right1), lr(l2, r2))


TABS = ["Overview", "Platforms", "Requests", "Engine", "Hardware", "Logs", "Connect"]


def nav(view: str, compact: bool) -> Text:
    out = Text()
    for i, name in enumerate(TABS, 1):
        label = f" {i} {name[:4] if compact else name} "
        out.append(label, style=f"bold {CYAN} underline" if name == view else DIM)
        out.append(" ")
    return out


def footer(keys: list[tuple[str, str]], width: int) -> Table:
    left = Text()
    for k, label in keys:
        left.append(k, style=f"bold {CYAN}")
        left.append(f" {label}   ", style=DIM)
    right = join(("READ ONLY", f"bold {MINT}"), (" • ", DIM), ("q", f"bold {CYAN}"), (" detaches", MINT))
    return lr(left, right)


# ---------------------------------------------------------------- overview
STAGE_COLOR = {"Generating": MINT, "Reading": CYAN, "Queued": AMBER, "Loading": AMBER, "Loaded": AMBER, "Error": RED, "Idle": DIM,
               "Unloaded": DIM, "Unknown": DIM}


def overview(snap: Snapshot, sel: Platform | None, dev: Device | None, trends: dict, width: int, g: Glyphs):
    parts = []
    a = sel.activity if sel else None
    # With nothing running, show the last finished request instead of a screen of N/As, always labelled as past.
    past = last_request(sel) if a and a.stage in ("Idle", "Loaded", "Unloaded") else None
    left = join(("Model activity", f"bold {MINT}"), "   ")
    if a:
        left.append_text(join((g.dot_on + " ", STAGE_COLOR.get(a.stage, DIM)), (a.stage, f"bold {BRIGHT}")))
        scope = [f"{sel.id} {sel.name}"]
        if a.request_id:
            scope.append(f"request {a.request_id}")
        if a.reason == "not_exposed_by_platform":
            scope.append("request activity not exposed by this platform")
        if a.reason == "auth_required":
            scope.append("telemetry key required")
        if past:
            scope.append(f"last request {fmt.ago(snap.captured_at - past.ended_at)}{f': {past.model}' if past.model else ''}")
        left.append(f"    {f' {g.sep} '.join(scope)}", style=DIM)
    else:
        left.append("No platform detected", style=AMBER)
    if a and a.output_tokens is not None and a.output_cap:
        frac = a.output_tokens / a.output_cap
        right = join(("Output  ", DIM), (f"{a.output_tokens:,} / {a.output_cap:,} tokens", BRIGHT),
                     (f"   {100 * frac:.1f}%", f"bold {MINT}"))
    elif a and a.output_tokens is not None:
        frac, right = None, join(("Output  ", DIM), (f"{a.output_tokens:,} tokens", BRIGHT), ("  (no cap reported)", DIM))
    else:
        frac = None
        q = f"queued {a.queued_requests}" if a and a.queued_requests else ""
        right = Text(q, style=AMBER)
    parts += [lr(left, right), bar(frac, width - 2, MINT, g), Text("")]

    h = snap.host
    d = dev
    dl = d.label if d else "no GPU"
    if past and past.tok_s and a.decode_tok_s is None:
        decode = ("Last decode speed", f"{past.tok_s:.1f} tok/s", FG,
                  f"{clock(past.ended_at)} {g.sep} {past.model or 'last request'}", None, MINT, None)
    else:
        decode = ("Decode speed", f"{a.decode_tok_s:.1f} tok/s" if a and a.decode_tok_s is not None else "N/A", MINT,
                  f"{sel.id} {'active request' if a and a.request_id else 'engine rate'}" if sel else "no platform",
                  trends.get("decode"), MINT, None)
    cards = [
        decode,
        ("GPU load", fmt.pct0(d.load_pct) if d else "N/A", CYAN, f"{dl} {g.sep} {d.short_name}" if d else "no GPU detected",
         trends.get(f"load:{d.key}") if d else None, CYAN, 100),
        ("VRAM", f"{fmt.gib(d.vram_used)} / {fmt.gib(d.vram_total)} GiB" if d and d.vram_total else "N/A", AMBER,
         f"{dl} {g.sep} {fmt.pct(d.vram_pct)} occupied" if d else "", trends.get(f"vram:{d.key}") if d else None, AMBER, 100),
        ("GPU temp", f"{d.temp_c:.0f} °C" if d and d.temp_c is not None else "N/A", CYAN, f"{dl} {g.sep} core temperature",
         trends.get(f"temp:{d.key}") if d else None, CYAN, None),
        ("GPU power", f"{d.power_w:.0f} / {d.power_cap_w:.0f} W" if d and d.power_w is not None and d.power_cap_w
         else (f"{d.power_w:.0f} W" if d and d.power_w is not None else "N/A"), CYAN, f"{dl} {g.sep} enforced cap",
         trends.get(f"power:{d.key}") if d else None, CYAN, None),
        ("PCIe", f"Gen{d.pcie_gen} x{d.pcie_width}" if d and d.pcie_gen else "N/A", CYAN,
         f"{dl} {g.sep} RX {fmt.rate(d.pcie_rx_bps)} / TX {fmt.rate(d.pcie_tx_bps)}" if d else "", None, CYAN, None),
        ("Host CPU", fmt.pct0(h.cpu_pct), MINT, f"{h.cores or '?'} cores / {h.threads or '?'} threads", trends.get("cpu"), MINT, 100),
        ("Disk I/O", f"{fmt.disk_rate(h.disk_read_bps)} read", MINT,
         f"{fmt.disk_rate(h.disk_write_bps)} write {g.sep} {h.disk_scope}", trends.get("disk"), MINT, None),
    ]
    cells = []
    for title, value, vc, sub, tr, sc, hi in cards:
        sp = spark(tr or [], g, hi=hi)
        sp.stylize(sc)
        body = Group(lr(Text(value, style=f"bold {vc}"), sp),
                     Text(fmt.clean(sub), style=DIM, no_wrap=True, overflow="ellipsis"))
        cells.append(panel(body, title, g=g))
    cols = 4 if width >= 120 else 2 if width >= 90 else 1
    parts.append(grid(cells, cols))

    # capacity + recent requests
    inner = (width // 3 if width >= 120 else width) - 6
    cap = []
    if past and past.prompt_tokens and a.context_used is None:
        used = past.prompt_tokens + (past.output_tokens or 0)
        limit = next((x.context for x in sel.models if x.id == past.model), None) or a.context_limit
        cap += [lr(Text("Last context", style=f"bold {MINT}"),
                   join((f"{fmt.num(used)}{f' / {fmt.num(limit)}' if limit else ''}", FG),
                        (f" {g.sep} {fmt.pct(100 * used / limit)}" if limit else " tokens", DIM))),
                bar(used / limit if limit else None, inner, DIM, g)]
    elif a and a.context_limit and a.context_used is None:
        cap += [lr(Text("Context", style=f"bold {MINT}"),
                   join((f"limit {fmt.num(a.context_limit)}", FG), (f" {g.sep} usage not exposed", DIM))), Text("")]
    elif a and a.context_limit:
        cf = a.context_used / a.context_limit if a.context_used is not None else None
        cap += [lr(Text("Context fill", style=f"bold {MINT}"),
                   join((f"{fmt.num(a.context_used)} / {fmt.num(a.context_limit)}", FG), (f" {g.sep} ", DIM),
                        (fmt.pct(100 * cf) if cf is not None else "N/A", f"bold {MINT}"))),
                bar(cf, inner, MINT, g)]
    else:
        cap += [lr(Text("Context fill", style=f"bold {MINT}"), Text("not exposed", style=DIM)), Text("")]
    cap.append(Text(""))
    if a and (a.experts_resident is not None or a.experts_bytes is not None):
        cap += [lr(Text("Experts in VRAM", style=f"bold {MINT}"),
                   join((fmt.num(a.experts_resident) if a.experts_resident is not None else "N/A", FG), (f" {g.sep} ", DIM),
                        (fmt.size(a.experts_bytes), FG))),
                Text("engine-wide • no expert capacity reported" if not a.experts_capacity else "", style=DIM)]
    else:
        cap += model_memory(sel, snap.captured_at, g)
    cap.append(Text(""))
    cap += [lr(Text("System RAM", style=f"bold {MINT}"),
               join((f"{fmt.gib(h.ram_used, 1)} / {fmt.gib(h.ram_total, 1)} GiB", FG), (f" {g.sep} ", DIM),
                    (fmt.pct(h.ram_pct), f"bold {MINT}"))),
            bar(h.ram_pct / 100 if h.ram_pct is not None else None, inner, MINT, g)]
    cap_p = panel(Group(*cap), "Capacity", g=g, subtitle=sel.id if sel else None)
    req_p = panel(requests_table(sel, 6, g), "Recent requests", g=g, title_style=MINT,
                  subtitle=f"{sel.id} {sel.name}" if sel else None)
    if width >= 120:
        tb = Table.grid(expand=True, padding=(0, 1))
        tb.add_column(ratio=1)
        tb.add_column(ratio=2)
        tb.add_row(cap_p, req_p)
        parts.append(tb)
    else:
        parts += [cap_p, req_p]

    # platforms strip
    parts.append(lr(Text("Platforms", style=f"bold {VIOLET}"),
                    Text(f"key 2 → Platforms {g.sep} found on loopback, no credentials sent {g.sep} p cycles", style=DIM)))
    pcells = []
    for p in snap.platforms:
        pcells.append(platform_cell(p, snap, p is sel, g))
    if not pcells:
        pcells = [panel(Text("No platform detected on loopback. Press d to rescan; see 7 Connect.", style=DIM), g=g)]
    parts.append(grid(pcells, 3 if width >= 120 else 1))
    parts.append(lr(Text("Devices", style=f"bold {CYAN}"), Text(f"key 5 → Hardware {g.sep} device history and processes", style=DIM)))
    dcells = []
    for x in snap.devices:
        host = next((p.id for p in snap.platforms if x.key in p.devices), "—")
        body = lr(join((x.label, f"bold {BRIGHT}"), (f"  {x.short_name}", FG), (f"  {fmt.pct0(x.load_pct)}", CYAN),
                       (f"  {fmt.gib(x.vram_used, 2)}/{fmt.gib(x.vram_total, 2)} GiB", AMBER),
                       (f"  {x.temp_c:.0f} °C" if x.temp_c is not None else "  N/A", FG)),
                  Text(host, style=f"bold {VIOLET}" if host != "—" else DIM))
        dcells.append(panel(body, color=CYAN if dev and x.key == dev.key else BORDER, g=g))
    if not dcells:
        dcells = [panel(Text("No GPU detected (host-only mode).", style=DIM), g=g)]
    parts.append(grid(dcells, 3 if width >= 120 else 1))
    return Group(*parts)


def platform_cell(p: Platform, snap: Snapshot, selected: bool, g: Glyphs) -> Panel:
    live = p.status in ("Live", "Frontend")
    pm = p.primary_model
    l1 = lr(join((g.dot_on + " " if live else g.dot_off + " ", MINT if live else DIM), (f"{p.id} ", f"bold {VIOLET}"),
                 (p.title, f"bold {BRIGHT}")), Text(f":{p.port}", style=FG))
    if p.role != "engine":
        l2, l3 = Text("frontend • not a model host", style=DIM), Text(p.runs_as.comm or "", style=DIM)
    elif pm:
        extra = []
        if pm.resident_bytes:
            extra.append(fmt.size(pm.resident_bytes))
        if pm.on_gpu_pct is not None:
            extra.append(f"{pm.on_gpu_pct:.0f}% GPU")
        n_loaded = len(p.loaded_models)
        l2 = join((pm.id, FG), (f"  {' • '.join(extra)}" if extra else "", DIM), (f"  +{n_loaded - 1} loaded" if n_loaded > 1 else "", DIM))
        devs = ", ".join(snap.device(k).label for k in p.devices if snap.device(k)) or "device unknown"
        l3 = join((devs, CYAN), (f" {g.sep} ", DIM), (p.activity.stage, STAGE_COLOR.get(p.activity.stage, DIM)),
                  (f" {g.sep} keep-alive {fmt.duration_short(pm.expires_in_s)}" if pm.expires_in_s is not None else "", DIM))
    else:
        inst = len([m for m in p.models if m.state in ("installed", "available")])
        word = "installed" if any(m.state == "installed" for m in p.models) else "available"
        hint = p.model_hints[0]["id"] + " (cmdline)" if p.model_hints else "no model loaded"
        l2 = join((hint, DIM), (f" {g.sep} {inst} {word}" if inst else "", DIM))
        past = last_request(p) if p.status == "Live" else None
        l3 = join((p.status, AMBER if p.status in ("Protected", "Offline", "Partial") else DIM),
                  (f" {g.sep} {p.error}" if p.error else "", DIM),
                  (f" {g.sep} last used {fmt.ago(snap.captured_at - past.ended_at)}: {past.model}" if past and past.model else "", DIM))
    return panel(Group(l1, l2, l3), color=VIOLET if selected else BORDER, g=g)


def clock(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M:%S")


def last_request(p: Platform | None) -> Request | None:
    return p.requests[0] if p and p.requests else None


def model_memory(p: Platform | None, now: float, g: Glyphs) -> list:
    """Two lines: GPU memory of the loaded model, and when it unloads."""
    lm = p.primary_model if p else None
    n = len(p.loaded_models) if p else 0
    if lm and lm.resident_bytes:
        value = join((fmt.size(lm.resident_bytes), FG),
                     (f" {g.sep} {fmt.pct0(lm.on_gpu_pct)} on GPU" if lm.on_gpu_pct is not None else "", DIM))
    elif lm and p.gpu_bytes:
        value = join((fmt.size(p.gpu_bytes), FG), (f" {g.sep} on GPU{f', {n} models' if n > 1 else ''}", DIM))
    else:
        value = Text("N/A" if lm else "no model loaded", style=FG if lm else DIM)
    note = ""
    if lm and lm.expires_in_s is not None:
        note = f"unloads in {fmt.duration_short(lm.expires_in_s)} if idle"
    elif lm and lm.keep_alive_s:
        note = f"unloads {fmt.duration_short(lm.keep_alive_s)} after its last request"
    elif lm and lm.keep_alive_s == 0:
        note = "stays loaded: no idle unload set"
    elif not lm and p and p.unloaded:
        note = f"{p.unloaded[0]} unloaded {fmt.ago(now - p.unloaded[1])}"
    return [lr(Text("Model memory", style=f"bold {MINT}"), value), Text(note, style=DIM, no_wrap=True, overflow="ellipsis")]


def status_text(status: str) -> Text:
    return Text(status, style=MINT if status == "Done" else RED if status == "Error" else AMBER)


def filter_requests(rows: list[Request], flt: str) -> list[Request]:
    f = flt.lower()
    return [r for r in rows if f in r.status.lower() or f in (r.model or "").lower() or f in clock(r.started_at)] if f else rows


def requests_table(p: Platform | None, limit: int, g: Glyphs) -> Table | Text:
    if p is None:
        return Text("No platform selected.", style=DIM)
    if not p.requests:
        return Text(p.requests_reason or "no request history", style=DIM)
    named = any(r.model for r in p.requests[:limit])
    tb = Table(box=None, expand=True, header_style=DIM, padding=(0, 1), show_edge=False)
    cols = [("START", "left"), ("MODEL", "left"), ("STATUS", "left"), ("PROMPT", "right"), ("REUSED", "right"),
            ("OUTPUT", "right"), ("TOK/S", "right"), ("DURATION", "right")]
    for name, j in cols:
        if name != "MODEL" or named:
            tb.add_column(name, justify=j, no_wrap=True, overflow="ellipsis", max_width=30 if name == "MODEL" else None)
    for r in p.requests[:limit]:
        row = [clock(r.started_at), Text(r.model or "N/A", style=BRIGHT), status_text(r.status),
               fmt.num(r.prompt_tokens), fmt.num(r.reused_tokens), fmt.num(r.output_tokens),
               f"{r.tok_s:.1f}" if r.tok_s is not None else "N/A", fmt.secs(r.duration_s)]
        tb.add_row(*(row if named else row[:1] + row[2:]))
    return tb


MODEL_COLUMNS = ("MODEL", "TOK/S", "SLOWEST-FASTEST", "READ TOK/S", "PROMPT", "REUSED", "OUTPUT", "DURATION", "REQUESTS", "FAILED",
                 "LAST USED")


def model_row(s: ModelStats, top: float, now: float, g: Glyphs) -> list:
    """One line of the model comparison. `top` is the fastest median, for the bar."""
    def n(v, f="{:,.0f}"):
        return Text(f.format(v), justify="right") if v is not None else Text("N/A", style=DIM, justify="right")

    speed = n(s.tok_s, "{:6.1f} ")
    if s.tok_s and top:
        speed.append_text(bar(s.tok_s / top, 10, MINT, g))
    spread = f"{s.tok_s_min:.0f}-{s.tok_s_max:.0f}" if s.tok_s is not None else "N/A"
    return [Text(s.model, style=BRIGHT), speed, Text(spread, style=DIM), n(s.prompt_tok_s), n(s.prompt_tokens),
            n(s.reused_pct, "{:.0f}%"), n(s.output_tokens), n(s.duration_s, "{:.1f} s"), n(s.requests),
            Text(str(s.failed), style=RED if s.failed else DIM, justify="right"), Text(fmt.ago(now - s.last_at), style=DIM)]


# ---------------------------------------------------------------- platforms detail
def platform_detail(p: Platform | None, snap: Snapshot, width: int, g: Glyphs):
    if p is None:
        return Text("No platform detected. See 7 Connect for the listeners that were checked.", style=DIM)
    o = p.runs_as
    rows = [
        ("Endpoint", join((p.endpoint, FG), (f"   bind {p.bind}{' (all interfaces!)' if p.exposed_all else ''} {g.sep} {p.config_source}", DIM))),
        ("Runs as", join((o.unit or o.container or o.comm or "unknown", FG),
                         (f" {g.sep} user {o.user or '?'} {g.sep} pid {o.pid or '?'}", DIM))),
        ("Match", join((p.confidence, MINT if p.confidence == "confirmed" else AMBER),
                       (f" {g.sep} " + ", ".join(f"{r} {s}" for r, s in p.evidence), DIM))),
        ("Auth", Text({"none": "none", "env": "key from environment", "required": "key required (--credential-env)",
                       "rejected": "key rejected"}.get(p.auth, p.auth), style=AMBER if p.auth in ("required", "rejected") else FG)),
        ("Status", join((p.status, MINT if p.status == "Live" else AMBER), (f" {g.sep} {p.error}" if p.error else "", DIM),
                        (f" {g.sep} updated {max(0, time.time() - p.last_ok):.0f} s ago" if p.last_ok else "", DIM))),
    ]
    devs = [snap.device(k) for k in p.devices]
    gp = [x for x in snap.processes if x.platform_id == p.id]
    if gp:
        rows.append(("GPU link", join((", ".join(f"pid {x.pid} ({x.command})" for x in gp[:3]), FG), (f" {g.arrow} ", DIM),
                                      (", ".join(f"{d.label} {d.short_name}" for d in devs if d) or "no GPU memory", CYAN))))
    else:
        rows.append(("GPU link", Text("no GPU processes linked to this platform", style=DIM)))
    if p.internal_ports:
        rows.append(("Internal", Text(f"runner listeners {', '.join(':' + str(x) for x in p.internal_ports)} folded into {p.id}", style=DIM)))
    a = p.activity
    rows.append(("Activity", join((a.stage, STAGE_COLOR.get(a.stage, DIM)), (f" {g.sep} source {a.stage_source}" if a.stage_source else "", DIM),
                                  (f" {g.sep} {a.reason}" if a.reason else "", DIM))))
    rows.append(("Reads", join((" • ".join(p.routes) if p.routes else "—", MINT), ("  (read-only GET)", DIM))))
    tb = Table.grid(padding=(0, 2))
    tb.add_column(style=DIM, no_wrap=True)
    tb.add_column()
    for k, v in rows:
        tb.add_row(k, v)
    left = panel(tb, f"{p.id} {p.name} {g.sep} how it runs on this host", color=VIOLET, title_style=VIOLET, g=g)
    right = panel(models_table(p, g), f"Models on {p.id}", g=g, subtitle=", ".join(sorted({m.source for m in p.models})) or None)
    if width >= 140:
        tbl = Table.grid(expand=True, padding=(0, 1))
        tbl.add_column(ratio=5)
        tbl.add_column(ratio=6)
        tbl.add_row(left, right)
        return tbl
    return Group(left, right)


def models_table(p: Platform, g: Glyphs, limit: int = 12):
    if p.role != "engine":
        return Text("Frontends and gateways are not model hosts.", style=DIM)
    if not p.models:
        txt = "no models reported"
        if p.model_hints:
            txt += f" {g.sep} cmdline model flag: {p.model_hints[0]['id']}"
        return Text(txt, style=DIM)
    tb = Table(box=None, expand=True, header_style=DIM, padding=(0, 1), show_edge=False)
    # Memory and keep-alive columns only appear for platforms that report them, leaving room for the rest.
    cols = [("MODEL", "left"), ("STATE", "left"), ("PARAMS", "right"), ("QUANT", "left"), ("CONTEXT", "right"), ("DISK", "right"),
            ("RESIDENT", "right"), ("ON GPU", "right"), ("KEEP-ALIVE", "right")]
    show = [True] * 6 + [any(m.resident_bytes for m in p.models), any(m.on_gpu_pct is not None for m in p.models),
                         any(m.expires_in_s is not None for m in p.models)]
    for (name, j), on in zip(cols, show):
        if not on:
            continue
        tb.add_column(name, justify=j, no_wrap=True, overflow="ellipsis", max_width=40 if name == "MODEL" else None)
    for m in p.models[:limit]:
        dash = Text("—", style=DIM)
        row = [Text(m.id, style=BRIGHT if m.state in ("loaded", "serving") else FG),
                   Text(m.state, style=MINT if m.state in ("loaded", "serving") else DIM),
                   m.params or dash, m.quant or dash, fmt.num(m.context) if m.context else dash,
                   fmt.size(m.disk_bytes) if m.disk_bytes else dash, fmt.size(m.resident_bytes) if m.resident_bytes else dash,
                   Text(fmt.pct0(m.on_gpu_pct), style=CYAN) if m.on_gpu_pct is not None else dash,
                   fmt.duration_short(m.expires_in_s) if m.expires_in_s is not None else dash]
        tb.add_row(*(c for c, on in zip(row, show) if on))
    extra = len(p.models) - limit
    if extra > 0:
        return Group(tb, Text(f"+{extra} more {'installed' if p.kind == 'ollama' else 'models'} • Enter opens platform detail", style=DIM))
    return tb


# ---------------------------------------------------------------- engine
def engine_view(p: Platform | None, g: Glyphs):
    if p is None:
        return Text("No platform selected.", style=DIM)
    a = p.activity
    pm = p.primary_model
    src = a.stage_source or "—"
    # Say why a live field is empty: nothing running is not the same as a platform that never reports it.
    why = "not exposed by platform"
    if p.status == "Live" and not pm and a.stage in ("Idle", "Unloaded"):
        why = "no model loaded"
    elif a.active_requests == 0:
        why = "no active request"

    def row(k, v, source, reason=None):
        return (k, Text(v, style=FG) if v not in (None, "N/A") else Text(f"N/A ({reason or why})", style=DIM), source if v not in (None, "N/A") else "—")

    rows = [
        row("Model", pm.id if pm else None, pm.source if pm else "—"),
        row("Model state", pm.state if pm else None, pm.source if pm else "—"),
        row("Context limit", fmt.num(a.context_limit) if a.context_limit else (fmt.num(pm.context) if pm and pm.context else None), src),
        row("Context used (active slot)", fmt.num(a.context_used) if a.context_used is not None else None, src),
        row("Stage", a.stage, src),
        row("Active request", a.request_id, src),
        row("Output emitted", fmt.num(a.output_tokens) if a.output_tokens is not None else None, src),
        row("Output cap (this request)", fmt.num(a.output_cap) if a.output_cap else None, src, "no request-scoped cap"),
        row("Decode rate", f"{a.decode_tok_s:.1f} tok/s" if a.decode_tok_s is not None else None, src),
        row("Active / queued", f"{fmt.na(a.active_requests)} / {fmt.na(a.queued_requests)}"
            if a.active_requests is not None or a.queued_requests is not None else None, src),
        row("Experts resident", fmt.num(a.experts_resident) if a.experts_resident is not None else None, src, "not exposed by platform"),
        row("Expert cache allocation", fmt.size(a.experts_bytes) if a.experts_bytes is not None else None, src,
            "not exposed by platform"),
        row("Expert capacity", fmt.num(a.experts_capacity) if a.experts_capacity else None, src, "not supplied"),
    ]
    if pm and pm.resident_bytes:
        rows.append(row("Model resident size", fmt.size(pm.resident_bytes), pm.source))
        rows.append(row("Share on GPU", fmt.pct0(pm.on_gpu_pct), pm.source))
    if p.gpu_bytes:
        rows.append(row("GPU memory (all its processes)", fmt.size(p.gpu_bytes), "GPU driver"))
    if pm and (pm.expires_in_s is not None or pm.keep_alive_s):
        rows.append(row("Idle unload", f"in {fmt.duration_short(pm.expires_in_s)}" if pm.expires_in_s is not None
                        else f"{fmt.duration_short(pm.keep_alive_s)} after its last request", pm.source))
    tb = Table(box=None, header_style=DIM, padding=(0, 2), show_edge=False)
    tb.add_column("FIELD", style=DIM, no_wrap=True)
    tb.add_column("VALUE")
    tb.add_column("SOURCE", style=DIM)
    for r in rows:
        tb.add_row(*r)
    return panel(tb, f"{p.id} {p.title} {g.sep} engine fields", g=g, color=VIOLET, title_style=VIOLET)


# ---------------------------------------------------------------- hardware
def braille(series, width: int, height: int, t0: float, t1: float):
    """series: [(points[(t, v)], style, dashed)] on 0..100. Returns list[Text]."""
    W, H = width * 2, height * 4
    cells: dict[tuple[int, int], list] = {}
    bitmap = [[0x01, 0x02, 0x04, 0x40], [0x08, 0x10, 0x20, 0x80]]
    for pts, style, dashed in series:
        prev = None
        for (tt, v) in pts:
            if v is None or tt < t0:
                prev = None  # plot gap
                continue
            x = int((tt - t0) / max(1e-9, t1 - t0) * (W - 1))
            y = int(round((100 - max(0, min(100, v))) / 100 * (H - 1)))
            xs = [x] if prev is None else range(prev[0] + 1, x + 1) if x > prev[0] else [x]
            for xi in xs:
                yi = y if prev is None or x == prev[0] else int(round(prev[1] + (y - prev[1]) * (xi - prev[0]) / (x - prev[0])))
                if dashed and (xi // 3) % 2:
                    continue
                c = cells.setdefault((xi // 2, yi // 4), [0, style])
                c[0] |= bitmap[xi % 2][yi % 4]
            prev = (x, y)
    lines = []
    for row in range(height):
        tx = Text()
        for col in range(width):
            c = cells.get((col, row))
            tx.append(chr(0x2800 + c[0]) if c else " ", style=c[1] if c else None)
        lines.append(tx)
    return lines


def ascii_chart(series, width, height, t0, t1):
    grid_ = [[" "] * width for _ in range(height)]
    styles = [[None] * width for _ in range(height)]
    for pts, style, dashed in series:
        for tt, v in pts:
            if v is None or tt < t0:
                continue
            x = int((tt - t0) / max(1e-9, t1 - t0) * (width - 1))
            y = int(round((100 - v) / 100 * (height - 1)))
            grid_[y][x] = ":" if dashed else "*"
            styles[y][x] = style
    return [Text.assemble(*[(grid_[r][c], styles[r][c]) for c in range(width)]) for r in range(height)]


def hardware_top(snap: Snapshot, dev: Device | None, width: int, g: Glyphs):
    parts = [lr(Text("GPU devices", style=f"bold {CYAN}"),
                Text(f"{len(snap.devices)} detected {g.sep} RX/TX from GPU perspective", style=DIM))]
    if not snap.devices:
        parts.append(Text("No GPU detected. NVML: " + str(snap.source_status.get("nvidia", {}).get("reason") or "n/a")
                          + f" {g.sep} amdgpu: " + str(snap.source_status.get("amd", {}).get("reason") or "n/a"), style=DIM))
        return Group(*parts)
    tb = Table(box=None, expand=True, header_style=f"{DIM} on #111a22", padding=(0, 1), show_edge=False)
    for name, kw in (("DEV", {}), ("DEVICE", {"ratio": 3}), ("GPU%", {"justify": "right"}), ("VRAM USED / TOTAL", {}),
                     ("CORE / MEM MHz", {}), ("TEMP", {}), ("FAN", {}), ("POWER / CAP", {}), ("MODEL HOST", {"ratio": 2})):
        tb.add_column(name, no_wrap=True, overflow="ellipsis", **kw)
    for d in snap.devices:
        hosts = [p for p in snap.platforms if d.key in p.devices]
        fan = f"{d.fan_pct:.0f}% target" if d.fan_pct is not None else f"{d.fan_rpm:.0f} RPM" if d.fan_rpm is not None else "N/A"
        pwr = (f"{d.power_w:.0f} / {d.power_cap_w:.0f} W" if d.power_w is not None and d.power_cap_w
               else f"{d.power_w:.0f} W" if d.power_w is not None else "N/A")
        clk = f"{fmt.na(d.clock_gfx_mhz, lambda x: f'{x:.0f}')} / {fmt.na(d.clock_mem_mhz, lambda x: f'{x:.0f}')}"
        pcie = (f"PCIe Gen{d.pcie_gen} x{d.pcie_width} {g.sep} RX {fmt.rate(d.pcie_rx_bps)}   TX {fmt.rate(d.pcie_tx_bps)}"
                if d.kind == "discrete" else f"Integrated {g.sep} PCIe N/A {g.sep} {d.vram_label}")
        star = "*" if d.vram_label != "VRAM" else ""
        host_t = Group(Text(", ".join(f"{p.id} {p.name}" for p in hosts) or "—", style=f"bold {VIOLET}" if hosts else DIM),
                       Text(", ".join(p.primary_model.id for p in hosts if p.primary_model), style=DIM, no_wrap=True,
                            overflow="ellipsis"))
        style = "on #15303a" if dev and d.key == dev.key else None
        tb.add_row(Text(d.label, style=BRIGHT), Group(Text(d.name), Text(pcie, style=DIM)), Text(fmt.pct0(d.load_pct), style=CYAN),
                   Text(f"{fmt.gib(d.vram_used)} / {fmt.gib(d.vram_total)} GiB{star}", style=AMBER), clk,
                   f"{d.temp_c:.0f} °C" if d.temp_c is not None else "N/A", Text(fan, style=DIM if fan == "N/A" else FG),
                   Text(pwr, style=DIM if pwr == "N/A" else FG), host_t, style=style)
    parts.append(tb)
    if dev:
        reasons = ", ".join(f"{k}: {v}" for k, v in sorted(dev.reasons.items())) or "all fields supported"
        parts.append(Text(f"Selected {dev.label} {g.sep} {dev.key} {g.sep} {dev.provider} {g.sep} {reasons}", style=DIM,
                          no_wrap=True, overflow="ellipsis"))
    parts.append(Text(""))
    parts.append(lr(Text("History", style=f"bold {CYAN}"),
                    join((f"last 120 s {g.sep} ", DIM), ("GPU% " + ("*" if g.ascii else "⣿") + " solid", CYAN), (f" {g.sep} ", DIM),
                         ("VRAM% " + (":" if g.ascii else "⠒") + " dashed", AMBER), (f" {g.sep} 0–100%", DIM))))
    now = snap.captured_at
    charts = []
    ordered = sorted(snap.devices, key=lambda d: d.key != (dev.key if dev else None)) if width < 120 else snap.devices
    per_row = 3 if width >= 120 else 1
    cw = max(10, (width // per_row) - 12)
    for d in ordered:
        pts = snap.history.get(d.key, [])
        series = [([(t_, v) for t_, _, v in pts], AMBER, True), ([(t_, l) for t_, l, _ in pts], CYAN, False)]
        lines = (ascii_chart if g.ascii else braille)(series, cw, 4, now - 120, now)
        axis = ["100", "   ", " 50", "  0"]
        body = [lr(Text(""), join((f"GPU {fmt.pct0(d.load_pct)}", CYAN), ("   ", None), (f"VRAM {fmt.pct(d.vram_pct)}", AMBER)))]
        for i, ln in enumerate(lines):
            body.append(join((axis[i] + " │ " if not g.ascii else axis[i] + " | ", DIM), ln))
        body.append(lr(Text("      -120s", style=DIM), Text("now", style=DIM)))
        hosts = ", ".join(p.id for p in snap.platforms if d.key in p.devices)
        charts.append(panel(Group(*body), f"{d.label}  {d.short_name}", color=CYAN if dev and d.key == dev.key else BORDER,
                            g=g, title_style=BRIGHT, subtitle=hosts or None))
    parts.append(grid(charts, per_row))
    parts.append(Text(""))
    return Group(*parts)


# ---------------------------------------------------------------- connect
def connect_view(snap: Snapshot, sel: Platform | None, width: int, g: Glyphs):
    parts = []
    st = snap.source_status
    tb = Table(box=None, header_style=DIM, padding=(0, 2), show_edge=False)
    tb.add_column("PROVIDER", style=DIM)
    tb.add_column("STATUS")
    tb.add_column("DETAIL", style=DIM)
    for k, v in st.items():
        detail = ", ".join(f"{kk}={vv}" for kk, vv in v.items() if kk != "status" and vv not in (None, ""))
        s = v.get("status", "?")
        tb.add_row(k, Text(s, style=MINT if s in ("live", "demo") else AMBER), detail)
    d = snap.discovery
    parts.append(panel(tb, "Sources", g=g))
    summary = (f"listeners {d.get('listeners', 0)} {g.sep} probed {d.get('probed', 0)} {g.sep} platforms {d.get('platforms', 0)} "
               f"{g.sep} frontends {d.get('frontends', 0)} {g.sep} requests {d.get('requests', 0)} {g.sep} "
               f"{d.get('elapsed_s', 0)} s {g.sep} credentials sent while probing: 0")
    lt = Table(box=None, expand=True, header_style=DIM, padding=(0, 1), show_edge=False)
    for c in ("PORT", "BIND", "OWNER", "USER", "UNIT / CONTAINER", "DECISION", "PLATFORM", "REASON"):
        lt.add_column(c, no_wrap=True, overflow="ellipsis", ratio=3 if c == "REASON" else None)
    groups: dict[str, list] = {}
    for l in snap.listeners:
        if l.decision == "skipped":
            groups.setdefault(l.reason, []).append(l)
    shown = set()
    for l in snap.listeners:
        if l.decision == "skipped" and len(groups[l.reason]) > 2:
            if l.reason not in shown:
                shown.add(l.reason)
                ports = ",".join(map(str, sorted({x.port for x in groups[l.reason]})))
                lt.add_row(Text(ports, style=DIM), f"{len(groups[l.reason])} listeners", "", "", "", Text("skipped", style=DIM),
                           "", fmt.clean(l.reason))
            continue
        dc = MINT if l.decision in ("platform", "frontend") else AMBER if l.decision in ("protected", "non_loopback_bind", "not_probed") else DIM
        lt.add_row(str(l.port), l.bind, f"{l.owner.comm or '?'}{' (' + str(l.owner.pid) + ')' if l.owner.pid else ''}",
                   l.owner.user or "?", l.owner.unit or l.owner.container or "—", Text(l.decision, style=dc),
                   Text(l.platform_id or "", style=VIOLET), fmt.clean(l.reason))
    parts.append(panel(Group(Text(summary, style=DIM), lt), "Discovery (loopback only)", g=g, color=VIOLET, title_style=VIOLET))
    cmds = ["stratop --discover                       # re-run discovery and print it",
            "stratop --discover-ports 1234,8000-8010  # limit probing to these ports"]
    for p in snap.platforms:
        if p.role == "engine":
            cmds.append(f"stratop --endpoint {p.kind}={p.endpoint} --no-discover   # pin {p.id}")
        if p.auth in ("required", "rejected"):
            cmds.append(f"stratop --credential-env {p.kind}=YOUR_KEY_VARIABLE   # {p.id} needs a key")
    cmds.append("ssh -t user@this-host stratop            # from Windows PowerShell / Windows Terminal")
    parts.append(panel(Group(*[Text(c, style=FG) for c in cmds]), "Commands for next launch", g=g))
    for n in snap.notes:
        parts.append(Text(n, style=AMBER))
    if snap.mode == "live" and not snap.devices:
        parts.append(Text("No GPU visible: NVML or amdgpu unavailable to this user.", style=AMBER))
    return Group(*parts)
