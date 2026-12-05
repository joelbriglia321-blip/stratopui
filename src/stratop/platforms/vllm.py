"""vLLM OpenAI-compatible server adapter."""
from __future__ import annotations

from ..fmt import clean
from ..model import Platform
from .base import Adapter, Match, openai_models, parse_prometheus

METRICS = {"vllm:num_requests_running", "vllm:num_requests_waiting", "vllm:kv_cache_usage_perc",
           "vllm:gpu_cache_usage_perc"}


class Vllm(Adapter):
    kind = "vllm"
    name = "vLLM"
    default_ports = (8000,)
    owner_hints = ("vllm",)
    worker_names = ("VLLM::EngineCore", "VLLM::Worker", "python")
    routes = ("GET /version", "GET /v1/models", "GET /metrics")

    def fingerprint(self, pr, owner):
        v = pr.get("/version")
        vj = v.json() if v.ok else None
        if isinstance(vj, dict) and "version" in vj:
            m = pr.get("/v1/models").json() or {}
            if any(isinstance(x, dict) and x.get("owned_by") == "vllm" for x in m.get("data", []) or []):
                return Match("confirmed", [("GET /version", str(v.status)), ("GET /v1/models", "owned_by=vllm")],
                             version=clean(vj.get("version"), 32))
        return None

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, "/v1/models", credential)
        if r.error in ("refused", "timeout"):
            p.status, p.error = "Offline", r.error
            return
        if r.status in (401, 403):
            p.status, p.auth = "Protected", "rejected" if credential else "required"
            return
        p.models = openai_models(r)
        m = self._get(p, "/metrics", credential)
        a = p.activity
        if m.ok:
            vals = parse_prometheus(m.text(), METRICS)
            a.active_requests = int(vals["vllm:num_requests_running"]) if "vllm:num_requests_running" in vals else None
            a.queued_requests = int(vals["vllm:num_requests_waiting"]) if "vllm:num_requests_waiting" in vals else None
            a.stage = "Generating" if a.active_requests else "Queued" if a.queued_requests else "Idle"
            a.stage_source = "/metrics"
        p.requests_reason = "vLLM does not expose request history"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)
