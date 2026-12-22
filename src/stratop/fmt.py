"""Display formatting. Values are stored numerically; these only format."""
from __future__ import annotations

import re

KIB = 1024
MIB = 1024**2
GIB = 1024**3

_CTRL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text, maxlen: int = 256) -> str:
    """Sanitize untrusted text for literal display: strip escapes/control chars, bound length."""
    if text is None:
        return ""
    s = _CTRL.sub("", str(text)).replace("\t", " ").replace("\n", " ")
    return s if len(s) <= maxlen else s[: maxlen - 1] + "…"


def elide(text: str, width: int) -> str:
    if width <= 0:
        return ""
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def na(v, fmt=lambda x: str(x), missing="N/A") -> str:
    return missing if v is None else fmt(v)


def num(v) -> str:
    return "N/A" if v is None else f"{int(round(v)):,}"


def pct(v, nd: int = 1) -> str:
    return "N/A" if v is None else f"{v:.{nd}f}%"


def pct0(v) -> str:
    return "N/A" if v is None else f"{v:.0f}%"


def gib(v, nd: int = 3) -> str:
    return "N/A" if v is None else f"{v / GIB:.{nd}f}"


def size(v) -> str:
    """Bytes as an IEC size with a sensible unit."""
    if v is None:
        return "N/A"
    if v >= GIB:
        return f"{v / GIB:.1f} GiB"
    if v >= MIB:
        return f"{v / MIB:.0f} MiB"
    if v >= KIB:
        return f"{v / KIB:.0f} KiB"
    return f"{v:.0f} B"


def mib(v) -> str:
    return "N/A" if v is None else f"{v / MIB:.0f} MiB"


def rate(v) -> str:
    """Bytes/s with IEC unit."""
    if v is None:
        return "N/A"
    if v >= MIB:
        return f"{v / MIB:.2f} MiB/s" if v < 100 * MIB else f"{v / MIB:.1f} MiB/s"
    if v >= KIB:
        return f"{v / KIB:.1f} KiB/s"
    return f"{v:.0f} B/s"


def disk_rate(v) -> str:
    return "N/A" if v is None else f"{v / MIB:.1f} MiB/s"


def secs(v) -> str:
    return "N/A" if v is None else f"{v:.1f} s"


def duration_short(v) -> str:
    if v is None:
        return "N/A"
    v = int(v)
    if v < 60:
        return f"{v}s"
    if v < 3600:
        return f"{v // 60}m {v % 60:02d}s"
    return f"{v // 3600}h {(v % 3600) // 60:02d}m"


def ago(seconds) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return "just now"
    if s < 86400:
        return f"{s // 60}m ago" if s < 3600 else f"{s // 3600}h {(s % 3600) // 60:02d}m ago"
    return f"{s // 86400}d ago"


def ctx_short(n) -> str:
    if n is None:
        return "N/A"
    if n >= 1024 and n % 1024 == 0:
        return f"{n // 1024}K"
    return f"{n:,}"
