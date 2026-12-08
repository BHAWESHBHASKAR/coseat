"""Compatibility and co-presence tests against an in-memory desktop."""
from __future__ import annotations

import inspect
import io
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from PIL import Image

import cu.backends
from cu.backends.base import Backend, BackendError, Display
from cu.backends.fake import FakeBackend
from cu.core.state import EventLog, State
from cu.server import ComputerTools, ZOOM_MAX_EDGE


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def desktop() -> tuple[ComputerTools, FakeBackend, Clock]:
    clock = Clock()
    state = State(clock=clock, sleep=clock.sleep)
    backend = FakeBackend(on_pause=state.toggle_pause)
    backend.start(state.on_input)
    tools = ComputerTools(backend, state)
    assert isinstance(backend, Backend)
    tools.screenshot()
    return tools, backend, clock


def test_refuses_when_input_monitor_down(desktop):
    tools, backend, _ = desktop
    backend.monitor_alive = False
    result = tools.click(10, 10)
    assert result.startswith("NOT DONE") and "monitor" in result
    assert backend.events == []


@pytest.mark.parametrize("call", [
    lambda tools: tools.click(10, 10), lambda tools: tools.key("return"),
    lambda tools: tools.drag(1, 1, 5, 5), lambda tools: tools.scroll(5, 5),
    lambda tools: tools.type_text("hi"), lambda tools: tools.open_app("TextEdit"),
    lambda tools: tools.move_mouse(5, 5),
])
def test_secure_input_blocks_every_input_tool(desktop, call: Callable[[ComputerTools], str]):
    tools, backend, _ = desktop
    backend.secure = True
    assert call(tools).startswith("NOT DONE")
    assert backend.events == []


def test_paused_and_locked_refuse(desktop):
    tools, backend, _ = desktop
    backend.simulate_pause_hotkey()
    assert tools.click(1, 1).startswith("NOT DONE")
    backend.simulate_pause_hotkey()
    backend.screen_locked = True
    assert tools.key("a").startswith("NOT DONE")
    assert backend.events == []


def test_no_force_parameter_anywhere():
    for tool in (ComputerTools.click, ComputerTools.move_mouse, ComputerTools.drag,
                 ComputerTools.scroll, ComputerTools.key, ComputerTools.type_text):
        assert "force" not in inspect.signature(tool).parameters


def test_expect_app_is_exact(desktop):
    tools, backend, _ = desktop
    backend.front_window = ("Zen Browser Helper", "Inbox")
    assert tools.key("cmd+w", expect_app="Zen").startswith("NOT DONE")
    backend.front_window = ("zen", "Inbox")
    tools.get_context()
    assert tools.key("cmd+w", expect_app="Zen").startswith("done")


def test_click_refused_after_user_clicked_since_screenshot(desktop):
    tools, backend, _ = desktop
    backend.simulate_user_input("click", (4, 5))
    result = tools.click(5, 5)
    assert result.startswith("NOT DONE") and "new screenshot" in result


def test_key_refused_when_front_window_changed_since_last_look(desktop):
    tools, backend, _ = desktop
    backend.front_window = ("Messages", "Chat")
    result = tools.key("return")
    assert result.startswith("NOT DONE") and "Messages" in result
    assert backend.events == []


def test_key_refused_after_user_click_since_last_look(desktop):
    tools, backend, _ = desktop
    backend.simulate_user_input("click", (4, 5))
    backend.simulate_user_input("click", (6, 7))
    assert tools.key("a").startswith("NOT DONE")


def test_get_context_counts_as_looking(desktop):
    tools, backend, _ = desktop
    backend.front_window = ("Messages", "Chat")
    tools.get_context()
    assert tools.key("a").startswith("done")


def test_open_app_goes_through_preflight(desktop):
    tools, backend, _ = desktop
    backend.simulate_pause_hotkey()
    assert tools.open_app("TextEdit").startswith("NOT DONE")
    assert backend.events == []


def test_type_text_stops_when_user_types(desktop):
    tools, backend, _ = desktop

    def input_after_three(event):
        if len(backend.events) == 3:
            backend.simulate_user_input("key")

    backend.on_event = input_after_three
    result = tools.type_text("hello world")
    assert result.startswith("INTERRUPTED")
    assert "Typed 3 of 11" in result
    assert backend.events == [("text", char) for char in "hel"]


def test_type_text_stops_when_front_app_changes(desktop):
    tools, backend, _ = desktop

    def switch_after_sixteen(event):
        if len(backend.events) == 16:
            backend.front_window = ("Messages", "Chat")

    backend.on_event = switch_after_sixteen
    result = tools.type_text("x" * 40)
    assert result.startswith("INTERRUPTED") and "Messages" in result
    assert "Typed 16 of 40" in result


@pytest.mark.parametrize("change", ["secure", "screen_locked", "monitor_alive"])
def test_type_text_checks_safety_between_characters(desktop, change):
    tools, backend, _ = desktop

    def lose_safety(event):
        setattr(backend, change, change != "monitor_alive")

    backend.on_event = lose_safety
    result = tools.type_text("a\nb")
    assert result.startswith("INTERRUPTED")
    assert "Typed 1 of 3" in result
    assert backend.events == [("text", "a")]


def test_drag_releases_button_when_interrupted(desktop):
    tools, backend, _ = desktop

    def interrupt_drag(event):
        if event[:2] == ("mouse", "drag"):
            backend.simulate_user_input("move", (23, 14))

    backend.on_event = interrupt_drag
    result = tools.drag(0, 0, 100, 100)
    assert result.startswith("INTERRUPTED")
    assert [event[1] for event in backend.events] == ["move", "down", "drag", "up"]


def test_key_releases_modifiers_even_if_posting_fails(desktop, monkeypatch):
    tools, backend, _ = desktop
    original = backend.key

    def post(name, down, mods):
        if name == "w" and down:
            raise RuntimeError("boom")
        original(name, down, mods)

    monkeypatch.setattr(backend, "key", post)
    with pytest.raises(RuntimeError, match="boom"):
        tools.key("cmd+shift+w")
    assert backend.events == [
        ("key", "cmd", True, frozenset({"cmd"})),
        ("key", "shift", True, frozenset({"cmd", "shift"})),
        ("key", "shift", False, frozenset({"cmd"})),
        ("key", "cmd", False, frozenset()),
    ]


def test_zoom_crops_last_frame_and_caps_size(desktop):
    tools, backend, _ = desktop
    backend.display_list = [Display("main", 0, 0, 2000, 1500, 2, True)]
    backend.images["main"] = Image.new("RGB", (4000, 3000), "red")
    tools.screenshot()
    backend.images["main"] = Image.new("RGB", (4000, 3000), "green")
    before = backend.captures.copy()
    output, report = tools.zoom(0, 0, 1300, 900)
    image = Image.open(io.BytesIO(output.data))
    assert max(image.size) == ZOOM_MAX_EDGE
    assert image.getpixel((0, 0)) == (255, 0, 0)
    assert "Since last step" in report and backend.captures == before
    with pytest.raises(ValueError, match="outside the screenshot"):
        tools.zoom(5000, 5000, 10, 10)


def test_log_off_by_default(tmp_path):
    path = tmp_path / "x.log"
    EventLog(path).write("hello")
    assert not path.exists()


def test_log_redacts_titles_and_rotates(tmp_path):
    path = tmp_path / "x.log"
    log = EventLog(path, enabled=True, max_bytes=200)
    log.write("window in Telegram: 'Secret chat' -> 'Other chat'")
    assert "Secret" not in path.read_text()
    for _ in range(20):
        log.write("x" * 30)
    assert path.with_suffix(".log.1").exists()
    assert path.stat().st_size < 400


def test_first_report_drops_activity_from_before_session():
    state = State()
    backend = FakeBackend()
    backend.start(state.on_input)
    tools = ComputerTools(backend, state)
    for _ in range(7):
        backend.simulate_user_input("click", (4, 5))
    state.event("user", "front app: A -> B")
    result = tools.get_context()
    assert "USER input" not in result and "A -> B" not in result


def test_attribution_reports_user_other_agent_and_agent_once(desktop):
    tools, backend, _ = desktop
    backend.simulate_user_input("click", (40, 50))
    backend.clipboard_count += 1
    result = tools.get_context()
    assert "USER input: 1 clicks (last click at 40,50 pt)" in result
    assert "[user] clipboard changed" in result
    backend.simulate_user_input("key", who="other-agent")
    backend.front_window = ("Messages", "Chat")
    result = tools.get_context()
    assert "OTHER AGENT input: 1 events" in result
    assert "[other-agent] front app: TextEdit -> Messages" in result
    assert "[agent] key a in Messages" in tools.key("a")
    assert "Since last step: nothing changed" in tools.get_context()


def test_multi_display_coordinates_and_stale_layout(desktop):
    tools, backend, _ = desktop
    external = Display("external", -1600, -320, 1600, 900, 2)
    backend.display_list.append(external)
    backend.pointer_position = (-800, 180)
    screenshot, report = tools.screenshot("external")
    image = Image.open(io.BytesIO(screenshot.data))
    assert image.size == (1440, 810)
    assert "pointer at 720,450" in report
    assert "main (main) 1024x768 pt at 0,0 @1x" in report
    assert "external 1600x900 pt at -1600,-320 @2x" in report
    assert tools.click(720, 450).startswith("done")
    assert backend.events == [
        ("mouse", "move", -800, 180, "left", 1),
        ("mouse", "down", -800, 180, "left", 1),
        ("mouse", "up", -800, 180, "left", 1),
        ("mouse", "move", -800, 180, "left", 1),  # pointer handed back to where the user left it
    ]
    assert tools.move_mouse(1440, 450).startswith("INTERRUPTED")
    assert len(backend.events) == 4
    backend.display_list.remove(external)
    assert "display configuration changed" in tools.move_mouse(10, 10)
    assert tools.screenshot("external")[0].startswith("NOT DONE")
    assert "display main" in tools.screenshot()[1]


def test_user_click_during_screenshot_invalidates_frame(desktop, monkeypatch):
    tools, backend, _ = desktop
    original = backend.capture

    def capture(display_id):
        backend.simulate_user_input("click", (40, 50))
        return original(display_id)

    monkeypatch.setattr(backend, "capture", capture)
    tools.screenshot()
    assert "new screenshot" in tools.click(10, 10)
    assert backend.events == []


@pytest.mark.parametrize(("changes", "expected_count", "elapsed"), [
    (1, 3, 200),
    (20, 15, 1500),
])
def test_settle_requires_consecutive_matching_frames(desktop, monkeypatch, changes, expected_count, elapsed):
    tools, backend, _ = desktop
    captured = []

    def capture(display_id):
        captured.append(display_id)
        shade = min(len(captured) - 1, changes)
        return Image.new("RGB", (192, 108), (0, 200 if shade % 2 else 0, 0))  # a real change each step

    monkeypatch.setattr(backend, "capture", capture)
    result = tools.key("a")
    assert f"settle_ms={elapsed}" in result
    assert captured == ["main"] * expected_count


def test_settle_capture_failure_preserves_action_result(desktop, monkeypatch):
    tools, backend, _ = desktop

    def capture(display_id):
        raise BackendError("Screen recording unavailable")

    monkeypatch.setattr(backend, "capture", capture)
    assert "done: key a in TextEdit | settle_ms=0" in tools.key("a")
    assert len(backend.events) == 2


def test_pause_hotkey_and_corner_only_resume_on_user_input(desktop):
    tools, backend, clock = desktop
    backend.simulate_pause_hotkey()
    assert "PAUSED by user" in tools.status()
    backend.simulate_pause_hotkey(injected=True)
    backend.simulate_user_input("move", (1, 1), who="other-agent")
    clock.sleep(1)
    tools.state.poll_corner(backend.pointer)
    assert tools.state.paused
    backend.simulate_user_input("move", (-1, 1))
    clock.sleep(1)
    tools.state.poll_corner(backend.pointer)
    assert tools.state.paused
    backend.simulate_user_input("move", (1, 1))
    clock.sleep(1)
    tools.state.poll_corner(backend.pointer)
    assert not tools.state.paused
    clock.sleep(2)
    tools.state.poll_corner(backend.pointer)
    assert not tools.state.paused
    backend.simulate_pause_hotkey()
    backend.simulate_pause_hotkey()
    assert not tools.state.paused


def test_pause_then_resume_still_interrupts_an_in_progress_action(desktop):
    tools, backend, _ = desktop

    def pause_and_resume(event):
        if event == ("text", "a"):
            backend.simulate_pause_hotkey()
            backend.simulate_pause_hotkey()

    backend.on_event = pause_and_resume
    assert "the user paused you" in tools.type_text("abc")
    assert backend.events == [("text", "a")]


def test_status_reports_backend_capabilities_and_monitor_health(desktop):
    tools, backend, _ = desktop
    assert "backend: fake" in tools.status()
    assert '"multi_display": true' in tools.status()
    assert "input monitor: alive" in tools.status()
    backend.monitor_alive = False
    result = tools.status()
    assert '"observe_user_input": false' in result and "input monitor: down" in result
    assert "Since last step" in result


def test_key_aliases_and_literal_plus(desktop):
    tools, backend, _ = desktop
    assert tools.key("super+Shift+T").startswith("done")
    assert ("key", "t", True, frozenset({"cmd", "shift"})) in backend.events
    assert tools.key("ctrl++").startswith("done")
    assert ("key", "+", True, frozenset({"ctrl"})) in backend.events
    assert "Since last step" in tools.key("cmd+notakey")


@pytest.mark.parametrize(("platform", "module", "class_name"), [
    ("darwin", ".macos", "MacOSBackend"),
    ("win32", ".windows", "WindowsBackend"),
    ("linux", ".linux_x11", "LinuxX11Backend"),
])
def test_platform_selection_is_lazy(platform, module, class_name, monkeypatch):
    imported = []

    def import_backend(name, package):
        imported.append((name, package))
        return SimpleNamespace(**{class_name: FakeBackend})

    monkeypatch.setattr(cu.backends, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(cu.backends, "import_module", import_backend)
    monkeypatch.setenv("DISPLAY", ":10")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert isinstance(cu.backends.get_backend(), FakeBackend)
    assert imported == [(module, "cu.backends")]


def test_linux_wayland_and_missing_backend_have_clear_errors(monkeypatch):
    monkeypatch.setattr(cu.backends, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("DISPLAY", ":10")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    with pytest.raises(BackendError, match="Wayland session"):
        cu.backends.get_backend()
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY")
    with pytest.raises(BackendError, match="DISPLAY is not set.*MCP config"):
        cu.backends.get_backend()
    monkeypatch.setenv("DISPLAY", ":10")

    def unavailable(name, package):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(cu.backends, "import_module", unavailable)
    with pytest.raises(BackendError, match="linux_x11 backend is unavailable"):
        cu.backends.get_backend()


def test_root_entry_point_serves_mcp_tools_over_stdio():
    import asyncio
    import sys
    from pathlib import Path

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = Path(__file__).resolve().parents[1]
    # Exercise the real launcher with an in-memory desktop instead of opening the macOS tap.
    child = f"""
import runpy
import cu.server
from cu.backends.fake import FakeBackend
cu.server.get_backend = FakeBackend
runpy.run_path({str(root / "server.py")!r}, run_name="__main__")
"""

    async def smoke():
        params = StdioServerParameters(command=sys.executable, args=["-c", child], cwd=root)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                assert initialized.serverInfo.name == "mac-computer"
                listed = await session.list_tools()
                schemas = {tool.name: tool.inputSchema for tool in listed.tools}
                assert set(schemas) == {
                    "screenshot", "zoom", "click", "move_mouse", "drag", "scroll", "key", "type_text",
                    "open_app", "get_context", "wait_for_user", "wait", "status",
                    "see", "act",
                }
                assert "display" in schemas["screenshot"]["properties"]
                assert "display" not in schemas["screenshot"].get("required", [])
                status = await session.call_tool("status", {})
                assert not status.isError and "backend: fake" in status.content[0].text
                shot = await session.call_tool("screenshot", {})
                assert not shot.isError and [part.type for part in shot.content] == ["image", "text"]
                zoom = await session.call_tool("zoom", {"x": 2, "y": 2, "width": 16, "height": 16})
                assert not zoom.isError and [part.type for part in zoom.content] == ["image", "text"]
                see = await session.call_tool("see", {"mode": "tree"})
                assert not see.isError and "AX observation" in see.content[0].text
                act = await session.call_tool("act", {"steps": [{"do": "key", "keys": "right"}]})
                assert not act.isError and '"status":"delivered"' in act.content[0].text

    asyncio.run(smoke())


def test_settle_treats_a_blinking_caret_as_stable():
    from PIL import Image as P
    from cu.core.settle import _stable
    a = P.new("L", (96, 54), 255)
    b = a.copy()
    b.putpixel((10, 10), 0)               # caret blinked: 1 pixel
    assert _stable(a, b)
    c = a.copy()
    for x in range(40):                   # real change: a line of text appeared
        for y in range(5):
            c.putpixel((x, y), 0)
    assert not _stable(a, c)
    assert not _stable(None, a)
