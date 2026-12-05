"""Textual pilot workflow in demo mode: every view renders, keys work, filter does not swallow navigation."""
import asyncio

from stratop.demo import DemoSource
from stratop.tui.app import StratopApp


def run(coro_fn, size=(180, 50)):
    async def go():
        app = StratopApp(DemoSource(1.0), interval=1.0)
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.3)
            await coro_fn(app, pilot)
    asyncio.run(go())


def text_of(app, wid):
    from rich.console import Console
    c = Console(width=200, record=True, file=open("/dev/null", "w"))
    c.print(app.query_one(wid).content)
    return c.export_text()


def test_all_views_render():
    async def body(app, pilot):
        for key, view in zip("1234567", ["overview", "platforms", "requests", "engine", "hardware", "logs", "connect"]):
            await pilot.press(key)
            await pilot.pause(0.05)
            assert app.view == view
    run(body)


def test_platform_cycle_and_header():
    async def body(app, pilot):
        assert app.sel_platform == "P1"
        await pilot.press("p")
        await pilot.pause(0.05)
        assert app.sel_platform == "P2"
        assert "Ollama" in text_of(app, "#hdr")
        await pilot.press("P")
        await pilot.pause(0.05)
        assert app.sel_platform == "P1"
    run(body)


def test_device_cycle_and_freeze():
    async def body(app, pilot):
        first = app.sel_device
        await pilot.press("right_square_bracket")
        await pilot.pause(0.05)
        assert app.sel_device != first
        await pilot.press("space")
        await pilot.pause(0.05)
        assert app.frozen
    run(body)


def test_filter_input_does_not_eat_view_keys():
    async def body(app, pilot):
        await pilot.press("2")
        await pilot.press("slash")
        await pilot.press("o", "l", "l")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert app.view == "platforms"
        await pilot.press("5")
        await pilot.pause(0.05)
        assert app.view == "hardware"
    run(body)


def test_narrow_and_small_terminals():
    async def narrow(app, pilot):
        assert app.view == "overview"
    run(narrow, size=(90, 40))

    async def small(app, pilot):
        assert app.query_one("#small").display
    run(small, size=(60, 15))
