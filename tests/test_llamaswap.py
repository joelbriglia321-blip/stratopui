"""llama-swap: the running model comes from /running, not from the catalogue; live activity from the upstream."""
import time

import pytest

from stratop.demo import build_demo_snapshot
from stratop.discovery.engine import DiscoveryEngine
from stratop.model import Listener, ModelInfo, Owner, Platform
from stratop.platforms.base import FORBIDDEN_SUBSTRINGS
from stratop.platforms.llamacpp import LlamaCpp
from stratop.platforms.llamaswap import LlamaSwap, upstream_addr
from stratop.platforms.others import OpenAICompat

CATALOGUE = ["exaone-deep-32b-q8_0", "gemma4-26b", "qwen3.8-27b-bf16"]


def catalogue(loaded=()):
    return {"object": "list", "data": [
        {"id": i, "owned_by": "llama-swap", "context_length": 32768,
         "status": {"value": "loaded" if i in loaded else "unloaded"}} for i in CATALOGUE]}


def slot(task=7, decoded=100, busy=True):
    return [{"id": 0, "is_processing": busy, "id_task": task, "n_ctx": 131072, "n_prompt_tokens": 1859 + decoded,
             "n_prompt_tokens_processed": 229, "n_prompt_tokens_cache": 1630, "next_token": [{"n_decoded": decoded}]}]


def runner_routes(slots):
    return {"/slots": (200, {}, slots),
            "/v1/models": (200, {}, {"object": "list", "data": [
                {"id": "/secret/path/model.gguf", "meta": {"n_params": 27320697856, "size": 54646738944, "ftype": "BF16"}}]})}


def running(*items):
    return (200, {}, {"running": [{"model": m, "state": s, "proxy": f"http://localhost:{port}", "ttl": 900,
                                   "cmd": "llama-server --api-key sk-SECRET"} for m, s, port in items]})


def platform(server, kind="llamaswap"):
    return Platform(id="P1", kind=kind, name=kind, port=server.port)


@pytest.fixture
def swap(fake_http):
    runner = fake_http(runner_routes(slot()))
    proxy = fake_http({"/running": running(("qwen3.8-27b-bf16", "ready", runner.port)),
                       "/v1/models": (200, {}, catalogue(["qwen3.8-27b-bf16"])),
                       "/api/version": (200, {}, {"version": "v285", "commit": "8b453f3"})})
    return proxy, runner


def test_fingerprint_is_llamaswap_not_generic(swap):
    proxy, _ = swap
    for comm in ("llama-swap", None):  # also when the owner cannot be read
        eng = DiscoveryEngine(enabled=False, connect_defaults=False)
        a, m, _, _ = eng._fingerprint(Listener(port=proxy.port, bind="127.0.0.1", family="ipv4", owner=Owner(pid=1, comm=comm)),
                                      time.monotonic() + 8)
        assert a.kind == "llamaswap" and m.confidence == "confirmed" and m.version == "v285"


def test_running_model_is_primary_not_first_in_catalogue(swap):
    proxy, runner = swap
    p = platform(proxy)
    LlamaSwap().read(p, None, time.time(), True)
    assert p.primary_model.id == "qwen3.8-27b-bf16" and [m.id for m in p.loaded_models] == ["qwen3.8-27b-bf16"]
    assert {m.id: m.state for m in p.models}["exaone-deep-32b-q8_0"] == "available"
    m, a = p.primary_model, p.activity
    assert (m.params, m.quant, m.context) == ("27.3B", "BF16", 131072)
    assert (a.stage, a.output_tokens, a.context_used, a.context_limit) == ("Generating", 100, 1959, 131072)
    assert "SECRET" not in repr(p) and "/secret/path" not in repr(p)
    for s in (proxy, runner):
        for method, path, _ in s.requests:
            assert method == "GET" and not any(x in path for x in FORBIDDEN_SUBSTRINGS) and "/upstream" not in path


def test_model_swap_is_followed_between_inventories(swap, fake_http):
    proxy, _ = swap
    p, a = platform(proxy), LlamaSwap()
    a.read(p, None, time.time(), True)
    second = fake_http(runner_routes(slot(busy=False)))
    proxy.routes["/running"] = running(("gemma4-26b", "starting", second.port))
    a.read(p, None, time.time(), False)
    assert p.primary_model.id == "gemma4-26b" and p.loaded_models == [] and p.activity.stage == "Loading"
    assert second.requests == []  # a starting runner is left alone
    proxy.routes["/running"] = running(("gemma4-26b", "ready", second.port))
    a.read(p, None, time.time(), False)
    assert [m.id for m in p.loaded_models] == ["gemma4-26b"] and p.activity.stage == "Idle"
    assert p.activity.output_tokens is None and p.activity.request_id is None
    proxy.routes["/running"] = running()
    a.read(p, None, time.time(), False)
    assert p.primary_model is None and p.activity.stage == "Idle"


def test_details_survive_inventory_and_are_not_refetched(swap):
    proxy, runner = swap
    p, a = platform(proxy), LlamaSwap()
    for _ in range(3):
        a.read(p, None, time.time(), True)
    assert p.primary_model.params == "27.3B" and runner.paths.count("/v1/models") == 1


def test_busy_model_leads_when_several_are_loaded(fake_http):
    idle, busy = fake_http(runner_routes(slot(busy=False))), fake_http(runner_routes(slot()))
    proxy = fake_http({"/running": running(("gemma4-26b", "ready", idle.port), ("qwen3.8-27b-bf16", "ready", busy.port)),
                       "/v1/models": (200, {}, catalogue())})
    p = platform(proxy)
    LlamaSwap().read(p, None, time.time(), True)
    assert [m.id for m in p.loaded_models] == ["qwen3.8-27b-bf16", "gemma4-26b"] and p.activity.stage == "Generating"


@pytest.mark.parametrize("url", ["http://192.168.1.5:80", "http://example.com:80", "https://localhost:9", "http://localhost",
                                 "http://u:p@localhost:9", "http://localhost:99999", None])
def test_only_plain_loopback_upstreams_are_read(url):
    assert upstream_addr(url) is None


def test_decode_rate_and_reset_between_requests(fake_http):
    s = fake_http({"/props": (200, {}, {"default_generation_settings": {"n_ctx": 131072}}), **runner_routes(slot(decoded=0))})
    p, a = platform(s, "llamacpp"), LlamaCpp()
    a.read(p, None, time.time(), True)
    assert p.activity.stage == "Reading" and p.activity.decode_tok_s is None
    time.sleep(0.2)
    s.routes["/slots"] = (200, {}, slot(decoded=10))
    a.read(p, None, time.time(), False)
    assert 5 < p.activity.decode_tok_s < 60
    s.routes["/slots"] = (200, {}, slot(busy=False))
    a.read(p, None, time.time(), False)
    act = p.activity
    assert (act.stage, act.decode_tok_s, act.output_tokens, act.request_id) == ("Idle", None, None, None)


def test_generic_catalogue_is_not_claimed_as_loaded(fake_http):
    s = fake_http({"/v1/models": (200, {}, {"object": "list", "data": [{"id": "a"}, {"id": "b"}]})})
    p = platform(s, "openai-compat")
    OpenAICompat().read(p, None, time.time(), True)
    assert p.loaded_models == [] and p.primary_model is None and len(p.models) == 2
    s.routes["/v1/models"] = (200, {}, {"object": "list", "data": [{"id": "only"}]})
    OpenAICompat().read(p, None, time.time(), True)
    assert p.primary_model.id == "only"


def test_offline_platform_has_no_current_model():
    p = Platform(id="P1", kind="ollama", name="Ollama", models=[ModelInfo(id="x", state="loaded")], status="Offline")
    assert p.loaded_models == [] and p.primary_model is None


@pytest.mark.parametrize("pinned,expected", [(False, "P2"), (True, "P1")])
def test_selection_follows_the_running_model_unless_pinned(pinned, expected):
    import asyncio

    from stratop.demo import DemoSource
    from stratop.tui.app import StratopApp

    async def go():
        app = StratopApp(DemoSource(1.0), interval=1.0)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause(0.3)
            assert app.sel_platform == "P1"
            if pinned:
                await pilot.press("p", "P")
            snap = build_demo_snapshot()
            p1 = snap.platform("P1")
            p1.models, p1.activity.active_requests = [], 0  # the model moved to P2
            app.snap = snap
            app._resolve_selection()
            assert app.sel_platform == expected
            await pilot.press("2")
            await pilot.pause(0.2)
            assert app.pinned is pinned
    asyncio.run(go())
