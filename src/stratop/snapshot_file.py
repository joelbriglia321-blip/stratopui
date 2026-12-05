"""Application-owned local STRATA snapshot contract (--strata-snapshot PATH)."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime

from .fmt import clean
from .model import STAGES, ModelInfo, Platform, Request

MAX_BYTES = 2 * 1024 * 1024
DONE = {"Done", "Error", "Cancelled"}


def _iso(s) -> float | None:
    if not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo else None


def _n(v, typ=int):
    if v is None or isinstance(v, bool):
        return None
    if typ is int and isinstance(v, int) and v >= 0:
        return v
    if typ is float and isinstance(v, (int, float)) and v >= 0:
        return float(v)
    return None


def parse_snapshot(doc, interval: float, now: float | None = None) -> tuple[Platform | None, str | None, float | None]:
    """Return (platform, error, age_s). A malformed document returns (None, error, None)."""
    now = now or time.time()
    if not isinstance(doc, dict):
        return None, "snapshot is not a JSON object", None
    if doc.get("schema_version") != 1:
        return None, "unsupported schema_version (expected 1)", None
    sampled = _iso(doc.get("sampled_at"))
    if sampled is None:
        return None, "sampled_at missing or not UTC ISO 8601", None
    age = max(0.0, now - sampled)
    p = Platform(id="P1", kind="strata", name="STRATA", confidence="configured", evidence=[("--strata-snapshot", "file")],
                 status="Stale" if age > max(3 * interval, 5.0) else "Live", last_ok=sampled)
    p.config_source = clean(doc.get("endpoint"), 120) or "local snapshot"
    mid = clean(doc.get("model_id"), 160)
    if mid:
        p.models = [ModelInfo(id=mid, state="serving", context=_n(doc.get("context_limit_tokens")), source="snapshot")]
    a = p.activity
    st = doc.get("stage")
    a.stage = st if st in STAGES else "Unknown"
    a.stage_source = "snapshot"
    a.request_id = clean(doc.get("active_request_id"), 64) or None
    a.output_tokens = _n(doc.get("output_tokens"))
    cap = _n(doc.get("output_limit_tokens"))
    a.output_cap = cap if cap else None
    a.decode_tok_s = _n(doc.get("decode_tok_per_s"), float)
    a.context_used, a.context_limit = _n(doc.get("context_used_tokens")), _n(doc.get("context_limit_tokens"))
    a.experts_resident, a.experts_bytes = _n(doc.get("experts_resident")), _n(doc.get("experts_resident_bytes"))
    a.experts_capacity = _n(doc.get("experts_capacity"))
    a.active_requests, a.queued_requests = _n(doc.get("active_requests")), _n(doc.get("queued_requests"))
    rows, seen = [], set()
    for r in doc.get("recent_requests") or []:
        if not isinstance(r, dict):
            continue
        rid, t, status = r.get("id"), _iso(r.get("started_at")), r.get("status")
        if rid is None or t is None or status not in DONE or rid in seen:
            continue
        seen.add(rid)
        rows.append(Request(id=clean(rid, 64), started_at=t, status=status, prompt_tokens=_n(r.get("prompt_tokens")),
                            reused_tokens=_n(r.get("reused_tokens")), output_tokens=_n(r.get("output_tokens")),
                            tok_s=_n(r.get("decode_tok_per_s"), float), duration_s=_n(r.get("duration_s"), float)))
    rows.sort(key=lambda r: r.started_at, reverse=True)
    p.requests = rows[:200]
    p.requests_reason = None if rows else "snapshot has no recent_requests"
    return p, None, age


class SnapshotFileReader:
    """Reads the file each poll; keeps the last valid platform (marked stale) after a failed update."""

    def __init__(self, path: str, interval: float):
        self.path, self.interval = path, interval
        self.last: Platform | None = None
        self.error: str | None = None

    def read(self) -> Platform | None:
        try:
            if os.path.getsize(self.path) > MAX_BYTES:
                raise ValueError("snapshot exceeds 2 MiB")
            with open(self.path, encoding="utf-8") as fh:
                doc = json.load(fh)
            p, err, _ = parse_snapshot(doc, self.interval)
        except (OSError, ValueError) as e:
            p, err = None, f"{type(e).__name__}: {e}"
        self.error = err
        if p is not None:
            p.runs_as.comm = os.path.basename(self.path)
            self.last = p
        elif self.last is not None:
            self.last.status, self.last.error = "Stale", err
        return self.last
