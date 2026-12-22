"""Per-model summary of finished requests, for comparing models on this host."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .model import Request

MIN_OUTPUT = 20  # shorter replies give a meaningless decode rate


@dataclass
class ModelStats:
    model: str
    requests: int
    failed: int  # errors and cancelled requests
    tok_s: float | None = None  # median decode rate
    tok_s_min: float | None = None
    tok_s_max: float | None = None
    prompt_tok_s: float | None = None
    prompt_tokens: float | None = None  # median prompt size, reused tokens included
    reused_pct: float | None = None
    output_tokens: float | None = None
    duration_s: float | None = None
    last_at: float = 0.0


def _median(values):
    values = [v for v in values if v is not None]
    return median(values) if values else None


def model_stats(requests: list[Request]) -> list[ModelStats]:
    """One row per model, fastest median decode rate first. Requests without a model name are left out."""
    groups: dict[str, list[Request]] = {}
    for r in requests:
        if r.model:
            groups.setdefault(r.model, []).append(r)
    out = []
    for model, rows in groups.items():
        done = [r for r in rows if r.status == "Done"]
        rates = [r.tok_s for r in done if r.tok_s and (r.output_tokens or 0) >= MIN_OUTPUT]
        reuse = [r for r in done if r.prompt_tokens and r.reused_tokens is not None]
        total = sum(r.prompt_tokens for r in reuse)
        out.append(ModelStats(
            model=model, requests=len(rows), failed=sum(r.status in ("Error", "Cancelled") for r in rows),
            tok_s=_median(rates), tok_s_min=min(rates, default=None), tok_s_max=max(rates, default=None),
            prompt_tok_s=_median(r.prompt_tok_s for r in done), prompt_tokens=_median(r.prompt_tokens for r in done),
            reused_pct=100.0 * sum(r.reused_tokens for r in reuse) / total if total else None,
            output_tokens=_median(r.output_tokens for r in done), duration_s=_median(r.duration_s for r in done),
            last_at=max(r.ended_at for r in rows)))
    out.sort(key=lambda s: (s.tok_s is None, -(s.tok_s or 0), s.model))
    return out
