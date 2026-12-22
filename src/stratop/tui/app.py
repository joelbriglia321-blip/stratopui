"""Textual application: seven views, keyboard-only, read-only."""
from __future__ import annotations

import threading
import time
from collections import deque

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import ContentSwitcher, DataTable, Input, Static

from .. import fmt
from ..model import Snapshot
from ..stats import MIN_OUTPUT, model_stats
from . import render as R

VIEWS = ["overview", "platforms", "requests", "engine", "hardware", "logs", "connect"]
VIEW_TITLE = dict(zip(VIEWS, R.TABS))
SORTS = [("GPU mem", "gpu_mem", True), ("GPU%", "gpu_pct", True), ("CPU%", "cpu_pct", True), ("Host mem", "host_mem", True),
         ("PID", "pid", False), ("Platform", "platform_id", False), ("Command", "command", False)]
COMPARE_SORTS = [("speed", "tok_s", True), ("reading speed", "prompt_tok_s", True), ("requests", "requests", True),
                 ("failed", "failed", True), ("last used", "last_at", True)]
REQ_ROWS = 200  # rows drawn; the filter still searches the whole history
HELP = """[b]StraTop[/b] — read-only monitor. Nothing here can stop, load or change anything.

[b]1-7[/b]  views: Overview, Platforms, Requests, Engine, Hardware, Logs, Connect
[b]p / P[/b]  next / previous platform        [b][ / ][/b]  previous / next GPU
[b]d[/b]  rediscover platforms now           [b]r[/b]  refresh now (also while frozen)
[b]Space[/b]  freeze / resume the display     [b]/[/b]  filter the table in this view
[b]s[/b]  cycle sort (Hardware, model comparison)   [b]Enter[/b]  open row detail
[b]m[/b]  compare models / list requests (Requests)
[b]Tab[/b]  move focus     [b]arrows, PgUp/PgDn[/b]  scroll / move in tables
[b]Esc[/b]  close dialog / clear filter      [b]q[/b]  quit (platforms keep running)

Platforms are found by reading this host's listening sockets and sending
read-only GET requests on loopback. No credentials are sent while probing.
From Windows: ssh -t user@gpu-host stratop"""


class TextModal(ModalScreen):
    BINDINGS = [Binding("escape,q,enter", "dismiss", "close")]
    DEFAULT_CSS = """
    TextModal { align: center middle; }
    TextModal > VerticalScroll { width: 90%; max-width: 120; height: auto; max-height: 85%;
        border: solid #5ec3ee; background: #0f161d; padding: 1 2; }
    """

    def __init__(self, body, markup: bool = False):
        super().__init__()
        self.body, self.markup = body, markup

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(self.body, markup=self.markup)
            yield Static(Text("Esc closes", style=R.DIM))


class StratopApp(App):
    TITLE = "stratop"
    AUTO_FOCUS = None
    CSS = """
    Screen { background: #0a0f14; color: #c9d4dc; }
    #hdr { height: 2; background: #111a22; padding: 0 1; }
    #nav { height: 1; padding: 0 1; }
    #switch { height: 1fr; }
    #switch > VerticalScroll { padding: 0 1; }
    #footer { height: 1; background: #111a22; padding: 0 1; dock: bottom; }
    #filter { dock: bottom; display: none; height: 3; border: solid #5ec3ee; background: #0f161d; }
    #small { display: none; height: 1fr; content-align: center middle; }
    DataTable { height: auto; max-height: 24; background: #0a0f14; }
    DataTable > .datatable--header { background: #111a22; color: #6f808c; }
    DataTable > .datatable--cursor { background: #15303a; }
    .section { margin-top: 1; }
    """
    BINDINGS = [
        *[Binding(str(i + 1), f"view('{v}')", VIEW_TITLE[v], show=False) for i, v in enumerate(VIEWS)],
        Binding("left_square_bracket", "device(-1)", "prev GPU", show=False),
        Binding("right_square_bracket", "device(1)", "next GPU", show=False),
        Binding("p", "platform(1)", "next platform", show=False),
        Binding("P", "platform(-1)", "prev platform", show=False),
        Binding("d", "rediscover", "rediscover", show=False),
        Binding("space", "freeze", "freeze", show=False),
        Binding("r", "refresh", "refresh", show=False),
        Binding("question_mark", "help", "help", show=False),
        Binding("slash", "filter", "filter", show=False),
        Binding("s", "sort", "sort", show=False),
        Binding("m", "compare", "compare models", show=False),
        Binding("escape", "escape", "close", show=False),
        Binding("q", "quit", "quit", show=False),
        Binding("ctrl+c", "quit", "quit", show=False, priority=True),
    ]

    def __init__(self, source, interval: float = 1.0, ascii_mode: bool = False, platform: str | None = None,
                 device: str | None = None):
        super().__init__()
        self.source = source
        self.interval = interval
        self.g = R.Glyphs(ascii_mode)
        self.view = "overview"
        self.snap: Snapshot | None = None
        self.latest: Snapshot | None = None
        self.frozen = False
        self.sel_platform: str | None = None
        self.sel_device: str | None = None
        self.want_platform, self.want_device = platform, device
        self.pinned = platform is not None  # the user chose a platform: never switch it for them
        self.sort_idx = 0
        self.compare = False
        self.compare_sort = 0
        self._req_sig: tuple | None = None
        self.filters = {v: "" for v in VIEWS}
        self.trends: dict[str, deque] = {}
        self._busy = threading.Lock()
        self._notice: str | None = None

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Static(id="hdr")
        yield Static(id="nav")
        with ContentSwitcher(initial="overview", id="switch"):
            with VerticalScroll(id="overview"):
                yield Static(id="ov")
            with VerticalScroll(id="platforms"):
                yield DataTable(id="plat_table", cursor_type="row", zebra_stripes=False)
                yield Static(id="plat_detail", classes="section")
            with VerticalScroll(id="requests"):
                yield Static(id="req_note")
                yield DataTable(id="req_table", cursor_type="row")
            with VerticalScroll(id="engine"):
                yield Static(id="eng")
            with VerticalScroll(id="hardware"):
                yield Static(id="hw_top")
                yield Static(id="proc_title")
                yield DataTable(id="proc_table", cursor_type="row")
            with VerticalScroll(id="logs"):
                yield DataTable(id="log_table", cursor_type="row")
            with VerticalScroll(id="connect"):
                yield Static(id="conn")
        yield Static(id="small")
        yield Input(placeholder="filter… Enter applies, Esc clears", id="filter", disabled=True)
        yield Static(id="footer")

    def on_mount(self) -> None:
        self.query_one("#plat_table", DataTable).add_columns("ID", "PLATFORM", "ENDPOINT", "RUNS AS", "MATCH", "AUTH",
                                                             "STATUS", "LOADED MODEL", "DEVICE")
        self.query_one("#proc_table", DataTable).add_columns("PID", "USER", "DEV", "TYPE", "GPU%", "GPU MEM", "VRAM%",
                                                             "CPU%", "HOST MEM", "PLATFORM", "COMMAND")
        self.query_one("#log_table", DataTable).add_columns("TIME", "SOURCE", "SEVERITY", "MESSAGE")
        self._paint_frame()
        self.trigger_collect(first=True)
        self.set_interval(self.interval, self.trigger_collect)
        if hasattr(self.source, "run_discovery"):
            self.set_interval(getattr(self.source, "discover_interval", 30.0), self.trigger_discovery)

    # ------------------------------------------------------------------ acquisition (workers)
    def trigger_collect(self, first: bool = False) -> None:
        if self._busy.locked():
            return
        self.collect_worker(first)

    @work(thread=True, group="collect")
    def collect_worker(self, first: bool = False) -> None:
        if not self._busy.acquire(blocking=False):
            return
        try:
            if first and hasattr(self.source, "run_discovery"):
                self.source.run_discovery()
            snap = self.source.collect(with_discovery=False)
        except Exception as e:  # keep the UI alive
            self.call_from_thread(self.notify, f"collection error: {type(e).__name__}: {e}", severity="error")
            return
        finally:
            self._busy.release()
        self.call_from_thread(self.on_snapshot, snap)

    def trigger_discovery(self) -> None:
        self.discovery_worker()

    @work(thread=True, group="discovery", exclusive=False)
    def discovery_worker(self) -> None:
        if hasattr(self.source, "run_discovery"):
            self.source.run_discovery()

    def on_snapshot(self, snap: Snapshot) -> None:
        self.latest = snap
        self._update_trends(snap)
        if self.frozen and self.snap is not None:
            self._paint_frame()
            return
        self.snap = snap
        self._resolve_selection()
        self.repaint()

    def _update_trends(self, snap: Snapshot) -> None:
        def push(k, v):
            self.trends.setdefault(k, deque(maxlen=30)).append(v)

        push("cpu", snap.host.cpu_pct)
        push("disk", (snap.host.disk_read_bps or 0) + (snap.host.disk_write_bps or 0) if snap.host.disk_read_bps is not None else None)
        for d in snap.devices:
            push(f"load:{d.key}", d.load_pct)
            push(f"vram:{d.key}", d.vram_pct)
            push(f"temp:{d.key}", d.temp_c)
            push(f"power:{d.key}", d.power_w)
        sel = snap.platform(self.sel_platform)
        push("decode", sel.activity.decode_tok_s if sel else None)

    def _resolve_selection(self) -> None:
        s = self.snap
        ids = [p.id for p in s.platforms]
        if self.want_platform is not None:
            from ..cli import select_platform
            p, msg = select_platform(s, self.want_platform)
            if msg:
                self.notify(msg + " — showing the default platform", severity="warning")
                self.pinned = False
            self.sel_platform = p.id if p else None
            self.want_platform = None
        elif self.sel_platform not in ids:
            from ..cli import select_platform
            p, _ = select_platform(s, None)
            if self.sel_platform is not None and p:
                self.notify(f"selected platform went away; now showing {p.id}", severity="warning")
            self.sel_platform = p.id if p else None
            self.pinned = False
        elif not self.pinned:
            # Follow the work: leave a platform that has no model only when another one has.
            from ..cli import select_platform
            cur, (p, _) = s.platform(self.sel_platform), select_platform(s, None)
            idle = cur.status == "Offline" or not (cur.primary_model or cur.activity.active_requests)
            if idle and p and p.id != cur.id and p.status != "Offline" and p.primary_model:
                self.sel_platform = p.id
                if p.devices:
                    self.sel_device = p.devices[0]
                self.notify(f"now showing {p.id} {p.name}: it has the running model")
        keys = [d.key for d in s.devices]
        if self.want_device is not None:
            want = self.want_device.lower()
            if want in keys:
                self.sel_device = want
            else:
                self.notify(f"device {self.want_device} not found; detected: {', '.join(keys) or 'none'}", severity="warning")
            self.want_device = None
        if self.sel_device not in keys:
            sel = s.platform(self.sel_platform)
            prefer = [k for k in (sel.devices if sel else []) if k in keys]
            discrete = [d.key for d in s.devices if d.kind == "discrete"]
            self.sel_device = (prefer or discrete or keys or [None])[0]

    # ------------------------------------------------------------------ painting
    def _paint_frame(self) -> None:
        w = self.size.width or 120
        s = self.snap
        if s is not None:
            sel = s.platform(self.sel_platform)
            dev = s.device(self.sel_device)
            self.query_one("#hdr", Static).update(R.header(s, VIEW_TITLE[self.view], sel, dev, self.frozen, self.interval, self.g, w))
        else:
            self.query_one("#hdr", Static).update(Text(" stratop  ·  starting…", style=R.DIM))
        self.query_one("#nav", Static).update(R.nav(VIEW_TITLE[self.view], w < 100))
        keys = [("1-7", "views"), ("p", "platform"), ("[ ]", "device"), ("/", "filter"), ("d", "rediscover"),
                ("Space", "resume" if self.frozen else "freeze"), ("r", "refresh"), ("?", "help")]
        if self.view == "hardware":
            keys.insert(4, ("s", "sort"))
            keys.insert(5, ("Enter", "detail"))
        elif self.view == "requests":
            keys.insert(1, ("m", "list requests" if self.compare else "compare models"))
            if self.compare:
                keys.insert(2, ("s", "sort"))
        if w < 100:
            keys = [k for k in keys if k[0] in ("1-7", "p", "m", "Space", "?")]
        self.query_one("#footer", Static).update(R.footer(keys, w))

    def repaint(self) -> None:
        self._paint_frame()
        s = self.snap
        if s is None:
            return
        small = self.size.width < 80 or self.size.height < 24
        self.query_one("#small", Static).display = small
        self.query_one("#switch").display = not small
        if small:
            self.query_one("#small", Static).update(Text(
                f"Terminal is {self.size.width}×{self.size.height}. StraTop needs at least 80×24.\n"
                "Resize the window, or press ? for help, q to quit.", style=R.AMBER, justify="center"))
            return
        w = max(80, self.size.width - 2)
        sel = s.platform(self.sel_platform)
        dev = s.device(self.sel_device)
        v = self.view
        if v == "overview":
            self.query_one("#ov", Static).update(R.overview(s, sel, dev, self.trends, w, self.g))
        elif v == "platforms":
            self._fill_platforms(s, sel)
            self.query_one("#plat_detail", Static).update(R.platform_detail(sel, s, w, self.g))
        elif v == "requests":
            self._fill_requests(sel)
        elif v == "engine":
            self.query_one("#eng", Static).update(R.engine_view(sel, self.g))
        elif v == "hardware":
            self.query_one("#hw_top", Static).update(R.hardware_top(s, dev, w, self.g))
            self._fill_procs(s)
        elif v == "logs":
            self._fill_logs(s)
        elif v == "connect":
            self.query_one("#conn", Static).update(R.connect_view(s, sel, w, self.g))

    def _keep_cursor(self, table: DataTable, key: str | None):
        if key is None:
            return
        try:
            table.move_cursor(row=table.get_row_index(key), animate=False)
        except Exception:
            pass

    def _fill_platforms(self, s, sel):
        t = self.query_one("#plat_table", DataTable)
        f = self.filters["platforms"].lower()
        t.clear()
        for p in s.platforms:
            pm = p.primary_model
            row = [Text(p.id, style=R.VIOLET), p.title, R.hostport(p.bind if p.exposed_all else p.probe_host, p.port),
                   f"{p.runs_as.unit or p.runs_as.comm or '?'} • pid {p.runs_as.pid or '?'} • {p.runs_as.user or '?'}",
                   Text(f"{p.confidence} • {p.evidence[0][0].replace('GET ', '') if p.evidence else ''}",
                        style=R.MINT if p.confidence == "confirmed" else R.AMBER),
                   {"none": "none", "env": "env key", "required": "required", "rejected": "rejected"}.get(p.auth, p.auth),
                   Text(p.status, style=R.MINT if p.status == "Live" else R.DIM if p.status in ("Idle", "Frontend") else R.AMBER),
                   (pm.id if pm else ("not a model host" if p.role != "engine" else "— none loaded")),
                   ", ".join(s.device(k).label for k in p.devices if s.device(k)) or "—"]
            if f and f not in " ".join(str(x) for x in row).lower():
                continue
            t.add_row(*row, key=p.id)
        self._keep_cursor(t, sel.id if sel else None)

    def _fill_requests(self, sel):
        """Requests, or the per-model comparison (m). Refilled only when the rows change, so the cursor stays put."""
        t = self.query_one("#req_table", DataTable)
        note = self.query_one("#req_note", Static)
        flt = self.filters["requests"]
        reqs = sel.requests if sel else []
        now = self.snap.captured_at
        minute = int(now // 60) if self.compare else 0  # "last used" ages
        sig = (sel.id if sel else None, self.compare, self.compare_sort, flt, len(reqs), reqs[0] if reqs else None, minute)
        if sel is None:
            note.update(Text("No platform selected.", style=R.DIM))
        if sig == self._req_sig:
            return
        same = self._req_sig is not None and sig[:4] == self._req_sig[:4]
        key = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value if same and t.row_count and t.cursor_row else None
        self._req_sig = sig
        t.clear(columns=True)
        if sel is None:
            return
        head = R.join((f"{sel.id} {sel.title}", f"bold {R.VIOLET}"))
        if not reqs:
            head.append(f"\n{sel.requests_reason or 'no request history'}", style=R.DIM)
            note.update(head)
            return
        since = f"{len(reqs):,} requests kept by {sel.name}, since {time.strftime('%d %b %H:%M', time.localtime(reqs[-1].started_at))}"
        if self.compare:
            self._fill_compare(t, head, since, reqs, flt, now)
        else:
            rows = R.filter_requests(reqs, flt)
            shown = rows[:REQ_ROWS]
            head.append_text(R.join((f"  {since}, newest first", R.DIM),
                                    (f"  showing {len(shown)} of {len(rows):,}" if len(rows) > len(shown) else "", R.DIM),
                                    (f"  filter: {flt} ({len(rows):,} match)" if flt else "", R.AMBER)))
            t.add_columns("START", "MODEL", "STATUS", "PROMPT", "REUSED", "OUTPUT", "TOK/S", "DURATION", "FINISH")
            for r in shown:
                t.add_row(R.clock(r.started_at), r.model or Text("N/A", style=R.DIM), R.status_text(r.status),
                          fmt.num(r.prompt_tokens), fmt.num(r.reused_tokens), fmt.num(r.output_tokens),
                          f"{r.tok_s:.1f}" if r.tok_s is not None else "N/A", fmt.secs(r.duration_s), r.raw_finish or "", key=r.id)
        note.update(head)
        if key is not None:
            self._keep_cursor(t, key)

    def _fill_compare(self, t, head, since, reqs, flt, now):
        stats = [x for x in model_stats(reqs) if flt.lower() in x.model.lower()]
        name, attr, desc = COMPARE_SORTS[self.compare_sort]
        stats.sort(key=lambda x: (getattr(x, attr) is None, -(getattr(x, attr) or 0) if desc else getattr(x, attr) or 0))
        head.append_text(R.join((f"  Model comparison {self.g.sep} {since} {self.g.sep} sort: {name} (s)", R.DIM),
                                (f"  filter: {flt}" if flt else "", R.AMBER)))
        head.append("\nTypical (median) values. Prompt sizes differ between models, so speeds are only a guide. "
                    f"Replies under {MIN_OUTPUT} tokens are left out of TOK/S.", style=R.DIM)
        if not stats:
            head.append("\nno model matches the filter" if flt else "\nthis platform does not say which model served each request",
                        style=R.DIM)
            return
        t.add_columns(*R.MODEL_COLUMNS)
        top = max((x.tok_s or 0 for x in stats), default=0)
        for x in stats:
            t.add_row(*R.model_row(x, top, now, self.g), key=x.model)

    def _proc_rows(self, s):
        name, attr, desc = SORTS[self.sort_idx]
        procs = list(s.processes)
        f = self.filters["hardware"].lower()
        if f:
            def hay(p):
                d = s.device(p.device_key)
                return " ".join(str(x) for x in (p.pid, p.user, d.label if d else "", p.type, p.platform_id, p.command)).lower()
            procs = [p for p in procs if f in hay(p)]
        present = [p for p in procs if getattr(p, attr) is not None]
        missing = [p for p in procs if getattr(p, attr) is None]
        present.sort(key=lambda p: getattr(p, attr), reverse=desc)
        return present + missing

    def _fill_procs(self, s):
        name, _, desc = SORTS[self.sort_idx]
        flt = self.filters["hardware"]
        self.query_one("#proc_title", Static).update(R.lr(
            Text("GPU processes", style=f"bold {R.CYAN}"),
            Text(f"Sort: {name} {'↓' if desc else '↑'} (s) • Enter opens row detail • arguments hidden"
                 + (f" • filter: {flt}" if flt else ""), style=R.DIM)))
        t = self.query_one("#proc_table", DataTable)
        cur = t.cursor_row
        t.clear()
        na = Text("N/A", style=R.DIM)
        for i, p in enumerate(self._proc_rows(s)):
            d = s.device(p.device_key)
            plat = s.platform(p.platform_id)
            t.add_row(str(p.pid), p.user or na, d.label.replace("GPU ", "") if d else "?", p.type,
                      fmt.pct0(p.gpu_pct) if p.gpu_pct is not None else na, fmt.mib(p.gpu_mem) if p.gpu_mem is not None else na,
                      fmt.pct(p.vram_pct) if p.vram_pct is not None else na, fmt.pct0(p.cpu_pct) if p.cpu_pct is not None else na,
                      fmt.mib(p.host_mem) if p.host_mem is not None else na,
                      Text(f"{plat.id} {plat.kind}", style=R.VIOLET) if plat else Text("—", style=R.DIM),
                      fmt.clean(p.command or "?", 60), key=f"{p.pid}:{p.device_key}:{i}")
        if cur is not None and t.row_count:
            t.move_cursor(row=min(cur, t.row_count - 1), animate=False)

    def _fill_logs(self, s):
        t = self.query_one("#log_table", DataTable)
        t.clear()
        logs = list(getattr(self.source, "logs", []) or s.logs)
        if s.mode == "demo" and not logs:
            from ..model import LogEntry
            now = time.time()
            logs = [LogEntry(now - 60, "monitor", "info", "demo mode: fixtures only, no providers called"),
                    LogEntry(now - 59, "discovery", "info", "fixture scan: 9 listeners, 5 probed, 3 platforms, 1 frontend"),
                    LogEntry(now - 30, "strata", "info", "P1 STRATA: Live (instance demo-instance-1)")]
        for e in reversed(logs[-200:]):
            t.add_row(time.strftime("%H:%M:%S", time.localtime(e.t)), e.source,
                      Text(e.severity, style=R.RED if e.severity == "error" else R.AMBER if e.severity == "warn" else R.DIM),
                      fmt.clean(e.message, 200))

    # ------------------------------------------------------------------ actions
    def action_view(self, name: str) -> None:
        self.view = name
        self.query_one("#switch", ContentSwitcher).current = name
        tables = {"platforms": "#plat_table", "requests": "#req_table", "hardware": "#proc_table", "logs": "#log_table"}
        self.repaint()
        if name in tables:
            self.query_one(tables[name]).focus()

    def action_platform(self, step: int) -> None:
        if not self.snap or not self.snap.platforms:
            return
        ids = [p.id for p in self.snap.platforms]
        i = ids.index(self.sel_platform) if self.sel_platform in ids else -1
        self.sel_platform = ids[(i + step) % len(ids)]
        self.pinned = True
        sel = self.snap.platform(self.sel_platform)
        if sel and sel.devices:
            self.sel_device = sel.devices[0]
        self.repaint()

    def action_device(self, step: int) -> None:
        if not self.snap or not self.snap.devices:
            return
        keys = [d.key for d in self.snap.devices]
        i = keys.index(self.sel_device) if self.sel_device in keys else -1
        self.sel_device = keys[(i + step) % len(keys)]
        self.repaint()

    def action_freeze(self) -> None:
        self.frozen = not self.frozen
        if not self.frozen and self.latest is not None:
            self.snap = self.latest
            self._resolve_selection()
        self.repaint()

    def action_refresh(self) -> None:
        if self.frozen and self.latest is not None:
            self.snap = self.latest  # one fresh displayed snapshot; stays frozen
            self._resolve_selection()
            self.repaint()
        self.trigger_collect()

    def action_rediscover(self) -> None:
        if hasattr(self.source, "run_discovery"):
            self.notify("rediscovering platforms on loopback…")
            self.discovery_worker()
        else:
            self.notify("discovery is not used in this mode")

    def action_help(self) -> None:
        self.push_screen(TextModal(HELP, markup=True))

    def action_filter(self) -> None:
        if self.view not in ("platforms", "requests", "hardware"):
            self.notify("no searchable table in this view")
            return
        inp = self.query_one("#filter", Input)
        inp.display = True
        inp.disabled = False
        inp.value = self.filters[self.view]
        inp.focus()

    def action_sort(self) -> None:
        if self.view == "hardware":
            self.sort_idx = (self.sort_idx + 1) % len(SORTS)
            self.repaint()
        elif self.view == "requests" and self.compare:
            self.compare_sort = (self.compare_sort + 1) % len(COMPARE_SORTS)
            self.repaint()

    def action_compare(self) -> None:
        if self.view == "requests":
            self.compare = not self.compare
            self.repaint()

    def action_escape(self) -> None:
        inp = self.query_one("#filter", Input)
        if inp.display:
            inp.display = False
            inp.disabled = True
            self.filters[self.view] = ""
            self.repaint()
            self.action_view(self.view)
        elif self.filters.get(self.view):
            self.filters[self.view] = ""
            self.repaint()

    @on(Input.Submitted, "#filter")
    def _apply_filter(self, event: Input.Submitted) -> None:
        self.filters[self.view] = event.value.strip()
        event.input.display = False
        event.input.disabled = True
        self.action_view(self.view)

    def on_key(self, event) -> None:
        inp = self.query_one("#filter", Input)
        if event.key == "escape" and inp.has_focus:
            event.stop()
            self.action_escape()

    @on(DataTable.RowHighlighted, "#plat_table")
    def _plat_highlight(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value if event.row_key else None
        if event.cursor_row != event.data_table.cursor_row:
            return  # stale event from refilling the table, not a user move
        if key and key != self.sel_platform and self.snap and self.snap.platform(key):
            self.sel_platform = key
            self.pinned = True
            self._paint_frame()
            self.query_one("#plat_detail", Static).update(R.platform_detail(self.snap.platform(key), self.snap,
                                                                            max(80, self.size.width - 2), self.g))

    @on(DataTable.RowSelected)
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        if self.snap is None:
            return
        tid = event.data_table.id
        key = event.row_key.value if event.row_key else None
        if tid == "plat_table":
            p = self.snap.platform(key)
            if p:
                self.push_screen(TextModal(self._platform_detail_text(p)))
        elif tid == "proc_table":
            rows = self._proc_rows(self.snap)
            idx = event.cursor_row
            if 0 <= idx < len(rows):
                self.push_screen(TextModal(self._proc_detail_text(rows[idx])))
        elif tid == "req_table" and key and self.compare:
            self.compare, self.filters["requests"] = False, key  # Enter on a model lists its requests
            self.repaint()
        elif tid == "req_table" and key:
            sel = self.snap.platform(self.sel_platform)
            r = next((x for x in sel.requests if x.id == key), None) if sel else None
            if r:
                self.push_screen(TextModal(Text(
                    f"Request {r.id}{f' • {r.model}' if r.model else ''}\nstatus {r.status} (raw finish: {r.raw_finish or 'n/a'})\nprompt {fmt.num(r.prompt_tokens)} • "
                    f"reused {fmt.num(r.reused_tokens)} • output {fmt.num(r.output_tokens)}\ndecode {fmt.na(r.tok_s, lambda x: f'{x:.1f} tok/s')}"
                    f" • prompt reading {fmt.na(r.prompt_tok_s, lambda x: f'{x:,.0f} tok/s')}"
                    f" • duration {fmt.secs(r.duration_s)} (end-to-end, source-reported)\nstarted {R.clock(r.started_at)}"
                    f" • ended {R.clock(r.ended_at)}")))

    def _platform_detail_text(self, p):
        tb = Table.grid(padding=(0, 2))
        tb.add_column(style=R.DIM)
        tb.add_column()
        for k, v in (("Platform", f"{p.id} {p.title} ({p.kind}, {p.role})"), ("Endpoint", p.endpoint),
                     ("Bind", f"{p.bind}{' — exposed on all interfaces' if p.exposed_all else ''}"),
                     ("Config", p.config_source), ("Runs as", f"unit={p.runs_as.unit} container={p.runs_as.container} "
                                                             f"user={p.runs_as.user} pid={p.runs_as.pid} comm={p.runs_as.comm}"),
                     ("Match", f"{p.confidence}: " + ", ".join(f"{r} → {s}" for r, s in p.evidence)),
                     ("Auth", p.auth), ("Status", f"{p.status} {p.error or ''}"),
                     ("PIDs", ", ".join(map(str, sorted(p.pids))) or "—"), ("Devices", ", ".join(p.devices) or "—"),
                     ("Internal ports", ", ".join(map(str, p.internal_ports)) or "—"),
                     ("Model hints", ", ".join(f"{h['id']} ({h['source']})" for h in p.model_hints) or "—"),
                     ("Routes", ", ".join(p.routes) or "—")):
            tb.add_row(k, Text(fmt.clean(v, 400)))
        from rich.console import Group
        return Group(tb, Text(""), R.models_table(p, self.g, limit=500))

    def _proc_detail_text(self, p):
        d = self.snap.device(p.device_key)
        plat = self.snap.platform(p.platform_id)
        lines = [f"PID {p.pid} (start time {p.start_time})", f"user {p.user or 'unknown'}",
                 f"executable {p.exe or 'not readable'}", f"command {p.command}",
                 f"device {d.label if d else '?'} {p.device_key}", f"type {p.type} • coverage {p.coverage}",
                 f"GPU memory {fmt.mib(p.gpu_mem)} ({fmt.pct(p.vram_pct)} of that device) • GPU {fmt.pct0(p.gpu_pct)}",
                 f"CPU {fmt.pct0(p.cpu_pct)} (100% = one logical CPU) • RSS {fmt.mib(p.host_mem)}",
                 f"platform {plat.id + ' ' + plat.title if plat else '— (not linked)'}",
                 "sources: NVML/fdinfo for GPU fields, /proc/<pid>/stat,status,exe for host fields",
                 "process arguments are never displayed"]
        return Text("\n".join(fmt.clean(x, 300) for x in lines))

    def on_resize(self, event) -> None:
        self.repaint()
