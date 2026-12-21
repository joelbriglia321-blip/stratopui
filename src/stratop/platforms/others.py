"""Smaller adapters: SGLang, TGI, KoboldCpp, text-generation-webui, LocalAI, TabbyAPI, Jan,
generic OpenAI-compatible servers, and frontends/gateways (Open WebUI, LiteLLM)."""
from __future__ import annotations

from ..fmt import clean
from ..model import ModelInfo, Platform
from .base import Adapter, Match, openai_models, parse_prometheus


class _Simple(Adapter):
    """Adapter whose model list comes from one JSON route."""

    model_route = "/v1/models"
    header = "Authorization"

    def models_from(self, j) -> list[ModelInfo]:
        return []

    def read(self, p: Platform, credential, now, inventory):
        r = self._get(p, self.model_route, credential, header=self.header)
        if r.error in ("refused", "timeout"):
            p.status, p.error = "Offline", r.error
            return
        if r.status in (401, 403):
            p.status, p.auth = "Protected", "rejected" if credential else "required"
            p.error = f"HTTP {r.status}"
            return
        p.models = self.models_from(r.json()) if self.model_route != "/v1/models" else openai_models(r)
        if not p.models and self.model_route != "/v1/models":
            p.models = openai_models(self._get(p, "/v1/models", credential, header=self.header))
        p.activity.stage = "Unknown"
        p.activity.reason = "not_exposed_by_platform"
        p.requests_reason = f"{self.name} does not expose request history"
        p.status, p.error, p.last_ok = "Live", None, now
        p.routes = list(self.routes)


class SGLang(_Simple):
    kind, name = "sglang", "SGLang"
    default_ports = (30000,)
    owner_hints = ("sglang",)
    model_route = "/get_model_info"
    routes = ("GET /get_model_info", "GET /metrics")

    def fingerprint(self, pr, owner):
        r = pr.get("/get_model_info")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and "model_path" in j:
            return Match("confirmed", [("GET /get_model_info", str(r.status))])
        return None

    def models_from(self, j):
        if isinstance(j, dict) and j.get("model_path"):
            return [ModelInfo(id=clean(j["model_path"], 160), state="serving", source="/get_model_info")]
        return []

    def read(self, p, credential, now, inventory):
        super().read(p, credential, now, inventory)
        m = self._get(p, "/metrics", credential)
        if m.ok:
            v = parse_prometheus(m.text(), {"sglang:num_running_reqs", "sglang:num_queue_reqs"})
            a = p.activity
            if v:
                a.active_requests = int(v.get("sglang:num_running_reqs", 0))
                a.queued_requests = int(v.get("sglang:num_queue_reqs", 0))
                a.stage = "Generating" if a.active_requests else "Queued" if a.queued_requests else "Idle"
                a.stage_source, a.reason = "/metrics", None


class Tgi(_Simple):
    kind, name = "tgi", "TGI"
    default_ports = (3000, 8080)
    owner_hints = ("text-generation",)
    worker_names = ("text-generation-server",)
    model_route = "/info"
    routes = ("GET /info",)

    def fingerprint(self, pr, owner):
        r = pr.get("/info")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and "model_id" in j and ("max_total_tokens" in j or "max_input_tokens" in j or "router" in j):
            return Match("confirmed", [("GET /info", str(r.status))], version=clean(j.get("version"), 32) or None)
        return None

    def models_from(self, j):
        if isinstance(j, dict) and j.get("model_id"):
            ctx = j.get("max_total_tokens")
            return [ModelInfo(id=clean(j["model_id"], 160), state="serving", context=ctx if isinstance(ctx, int) else None,
                              source="/info")]
        return []


class KoboldCpp(_Simple):
    kind, name = "koboldcpp", "KoboldCpp"
    default_ports = (5001,)
    owner_hints = ("koboldcpp",)
    model_route = "/api/v1/model"
    routes = ("GET /api/extra/version", "GET /api/v1/model")

    def fingerprint(self, pr, owner):
        r = pr.get("/api/extra/version")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and j.get("result") == "KoboldCpp":
            return Match("confirmed", [("GET /api/extra/version", str(r.status))], version=clean(j.get("version"), 32) or None)
        return None

    def models_from(self, j):
        if isinstance(j, dict) and isinstance(j.get("result"), str):
            return [ModelInfo(id=clean(j["result"].removeprefix("koboldcpp/"), 160), state="loaded", source="/api/v1/model")]
        return []


class TextGenWebUI(_Simple):
    kind, name = "textgen-webui", "text-generation-webui"
    default_ports = (5000,)
    owner_hints = ("text-generation-webui", "server.py")
    model_route = "/v1/internal/model/info"
    routes = ("GET /v1/internal/model/info",)

    def fingerprint(self, pr, owner):
        r = pr.get("/v1/internal/model/info")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and "model_name" in j:
            return Match("confirmed", [("GET /v1/internal/model/info", str(r.status))])
        return None

    def models_from(self, j):
        if isinstance(j, dict) and j.get("model_name") and j["model_name"] != "None":
            return [ModelInfo(id=clean(j["model_name"], 160), state="loaded", source="/v1/internal/model/info")]
        return []


class TabbyApi(_Simple):
    kind, name = "tabbyapi", "TabbyAPI"
    default_ports = (5000,)
    owner_hints = ("tabby",)
    model_route = "/v1/model"
    header = "x-api-key"
    routes = ("GET /v1/model",)

    def fingerprint(self, pr, owner):
        r = pr.get("/v1/model")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and j.get("id") and "parameters" in j:
            return Match("confirmed", [("GET /v1/model", str(r.status))])
        if r.status in (401, 403) and self.owner_matches(owner):
            return Match("likely", [("GET /v1/model", str(r.status))], auth="required")
        return None

    def models_from(self, j):
        if isinstance(j, dict) and j.get("id"):
            p = j.get("parameters") if isinstance(j.get("parameters"), dict) else {}
            return [ModelInfo(id=clean(j["id"], 160), state="loaded", source="/v1/model",
                              context=p.get("max_seq_len") if isinstance(p.get("max_seq_len"), int) else None)]
        return []


class _OwnerGated(_Simple):
    """OpenAI-compatible servers identifiable only with owner evidence."""

    def fingerprint(self, pr, owner):
        if not self.owner_matches(owner):
            return None
        r = pr.get("/v1/models")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and isinstance(j.get("data"), list):
            return Match("likely", [("GET /v1/models", str(r.status)), ("owner", owner.comm or "")])
        return None


class LocalAI(_OwnerGated):
    kind, name = "localai", "LocalAI"
    default_ports = (8080,)
    owner_hints = ("local-ai", "localai")
    routes = ("GET /v1/models",)

    def read(self, p, credential, now, inventory):
        super().read(p, credential, now, inventory)
        for m in p.models:
            m.state = "available"


class Jan(_OwnerGated):
    kind, name = "jan", "Jan"
    default_ports = (1337,)
    owner_hints = ("jan",)
    routes = ("GET /v1/models",)


class OpenAICompat(_Simple):
    kind, name = "openai-compat", "OpenAI-compatible"
    routes = ("GET /v1/models",)

    def fingerprint(self, pr, owner):
        r = pr.get("/v1/models")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and j.get("object") == "list" and isinstance(j.get("data"), list):
            return Match("generic", [("GET /v1/models", str(r.status))])
        if r.status in (401, 403):
            return Match("protected", [("GET /v1/models", str(r.status))], auth="required")
        return None

    def read(self, p, credential, now, inventory):
        super().read(p, credential, now, inventory)
        # A catalogue is not proof of what is running: without a per-model status, several entries are only "available".
        serving = [m for m in p.models if m.state == "serving"]
        if len(serving) > 1:
            for m in serving:
                m.state = "available"
        p.models.sort(key=lambda m: m.state not in ("serving", "loaded"))


class _Frontend(Adapter):
    role = "frontend"

    def read(self, p, credential, now, inventory):
        p.status, p.last_ok = "Frontend", now
        p.activity.stage, p.activity.reason = "Unknown", "frontend: not a model host"
        p.requests_reason = "frontends are not model hosts"


class OpenWebUI(_Frontend):
    kind, name = "openwebui", "Open WebUI"
    default_ports = (8080, 3000)
    owner_hints = ("open-webui", "open_webui")
    routes = ("GET /api/config",)

    def fingerprint(self, pr, owner):
        r = pr.get("/api/config")
        j = r.json() if r.ok else None
        if isinstance(j, dict) and "open webui" in str(j.get("name", "")).lower():
            return Match("frontend", [("GET /api/config", str(r.status))], version=clean(j.get("version"), 32) or None)
        return None


class LiteLLM(_Frontend):
    kind, name = "litellm", "LiteLLM proxy"
    role = "gateway"
    default_ports = (4000,)
    owner_hints = ("litellm",)
    routes = ("GET /health/liveliness",)

    def fingerprint(self, pr, owner):
        r = pr.get("/health/liveliness")
        if r.ok and "alive" in r.text().lower():
            return Match("frontend", [("GET /health/liveliness", str(r.status))])
        return None
