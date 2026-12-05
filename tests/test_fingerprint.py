"""Fingerprint ladder against loopback fake servers: identification, collisions, auth, non-HTTP, route safety."""
import json
import time
from importlib import resources

import pytest

from stratop.discovery.engine import DiscoveryEngine
from stratop.model import Listener, Owner
from stratop.platforms.base import FORBIDDEN_SUBSTRINGS

TELEMETRY = json.loads(resources.files("stratop").joinpath("fixtures/demo.json").read_text())["strata_telemetry"]


def fp(port, comm=None, unit=None, per_port=12):
    eng = DiscoveryEngine(enabled=False, connect_defaults=False, per_port=per_port)
    lst = Listener(port=port, bind="127.0.0.1", family="ipv4", owner=Owner(pid=1, comm=comm, unit=unit))
    adapter, match, host, reason = eng._fingerprint(lst, time.monotonic() + 8)
    return (adapter.kind if adapter else None), match, reason, eng.request_log


def assert_safe(server):
    for method, path, headers in server.requests:
        assert method == "GET", (method, path)
        assert not any(s in path for s in FORBIDDEN_SUBSTRINGS), path
        assert "Authorization" not in headers and "authorization" not in {k.lower() for k in headers}


def test_ollama_confirmed(fake_http):
    s = fake_http({"/": (200, {}, "Ollama is running"), "/api/version": (200, {}, {"version": "0.40.21"})})
    kind, m, _, _ = fp(s.port, comm="ollama")
    assert kind == "ollama" and m.confidence == "confirmed" and m.version == "0.40.21"
    assert_safe(s)


def test_strata_confirmed_on_8080_style_port(fake_http):
    s = fake_http({"/v1/telemetry": (200, {}, TELEMETRY)})
    kind, m, _, _ = fp(s.port)
    assert kind == "strata" and m.confidence == "confirmed"
    assert_safe(s)


def test_llamacpp_props_not_mistaken_for_strata(fake_http):
    s = fake_http({"/props": (200, {"Server": "llama.cpp"}, {"default_generation_settings": {}, "total_slots": 1,
                                                             "build_info": "b6000"}),
                   "/v1/models": (200, {}, {"object": "list", "data": [{"id": "m", "owned_by": "llamacpp"}]})},
                  default=(404, {"Server": "llama.cpp"}, "nope"))
    kind, m, _, _ = fp(s.port, comm="llama-server")
    assert kind == "llamacpp" and m.confidence == "confirmed"
    assert_safe(s)


def test_llamacpp_header_only_is_likely(fake_http):
    s = fake_http({}, default=(404, {"Server": "llama.cpp"}, "nope"))
    kind, m, _, _ = fp(s.port, comm="llama-server")
    assert kind == "llamacpp" and m.confidence == "likely"


def test_vllm_needs_owned_by(fake_http):
    s = fake_http({"/version": (200, {}, {"version": "0.11.0"}),
                   "/v1/models": (200, {}, {"object": "list", "data": [{"id": "Qwen/Qwen3-8B", "owned_by": "vllm"}]})})
    kind, m, _, _ = fp(s.port)
    assert kind == "vllm" and m.confidence == "confirmed"
    assert_safe(s)


def test_generic_openai_compatible_is_not_named(fake_http):
    s = fake_http({"/v1/models": (200, {}, {"object": "list", "data": [{"id": "x", "owned_by": "someone"}]})})
    kind, m, _, _ = fp(s.port)
    assert kind == "openai-compat" and m.confidence == "generic"
    assert_safe(s)


def test_bare_401_is_protected_not_strata(fake_http):
    s = fake_http({}, default=(401, {}, "unauthorized"))
    kind, m, _, _ = fp(s.port)
    assert kind == "openai-compat" and m.confidence == "protected" and m.auth == "required"
    assert_safe(s)


def test_401_on_strata_owned_socket_is_likely_strata(fake_http):
    s = fake_http({}, default=(401, {}, "unauthorized"))
    kind, m, _, _ = fp(s.port, comm="strata-server")
    assert kind == "strata" and m.confidence == "likely" and m.auth == "required"


def test_unknown_http_service(fake_http):
    s = fake_http({"/": (200, {}, "<html>n8n</html>")})
    kind, m, reason, _ = fp(s.port, comm="node")
    assert kind is None and m is None and reason == "unknown_http"
    assert_safe(s)


def test_https_only_port_is_tls(fake_http):
    s = fake_http({}, default=(400, {}, "Client sent an HTTP request to an HTTPS server."))
    kind, _, reason, _ = fp(s.port)
    assert kind is None and reason == "tls"
    assert len(s.requests) == 1


def test_non_http_banner(banner_server):
    b = banner_server(b"SSH-2.0-OpenSSH_9.9\r\n")
    kind, _, reason, log = fp(b.port)
    assert kind is None and reason == "not_http"
    assert len(log) == 1


def test_per_port_request_cap(fake_http):
    s = fake_http({}, default=(404, {}, "nope"))
    fp(s.port, per_port=3)
    assert len(s.requests) <= 3


def test_frontend_open_webui(fake_http):
    s = fake_http({"/api/config": (200, {}, {"name": "Open WebUI", "version": "0.6.0", "features": {}})})
    kind, m, _, _ = fp(s.port, comm="open-webui")
    assert kind == "openwebui" and m.confidence == "frontend"


@pytest.mark.parametrize("path", ["/api/generate", "/v1/chat/completions", "/api/pull", "/api/show", "/models/load"])
def test_prober_refuses_forbidden_routes(path):
    from stratop.platforms.base import Prober
    with pytest.raises(AssertionError):
        Prober("127.0.0.1", 1, time.monotonic() + 1).get(path)
