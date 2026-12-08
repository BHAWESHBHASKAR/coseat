"""MCP compatibility tools and server lifecycle."""
from __future__ import annotations

import io
import json
import os
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

from mcp.server.fastmcp import FastMCP, Image
from PIL import ImageDraw

from cu.backends import get_backend
from cu.backends.base import Backend, BackendError, Button, normalize_combo
from cu.core import guard
from cu.core.report import render_report, timeline_row
from cu.core.settle import settle
from cu.core.state import EventLog, Frame, Front, State

MAX_EDGE = 1440
ZOOM_MAX_EDGE = 1568
FRONT_CHECK_EVERY = 16
MODIFIER_ORDER = ("cmd", "ctrl", "alt", "shift", "fn")

INSTRUCTIONS = (
    "You share this desktop with the user in real time. Every result ends with 'Since last step', "
    "which lists what the USER did (clicks, typing, app switches), what other agents did, and "
    "what you did; read it before your next move and adapt instead of assuming the screen is as "
    "you left it. Take a fresh screenshot before coordinate actions. Pass expect_app (the exact "
    "app name shown in 'front:') for anything that closes, deletes, sends or submits. If a "
    "result says NOT DONE or INTERRUPTED, do not retry blindly: look again (screenshot or "
    "get_context), tell the user, or call wait_for_user. Never type passwords; the server "
    "refuses all input while a password field is focused."
)


class ComputerTools:
    def __init__(self, backend: Backend, state: State | None = None) -> None:
        self.backend = backend
        self.state = state if state is not None else State()
        self._tool_lock = threading.RLock()
        self._sample_lock = threading.Lock()
        self._stop = threading.Event()

    def start(self) -> None:
        self.backend.start(self.state.on_input)
        threading.Thread(target=self._poll, daemon=True, name="poller").start()

    def stop(self) -> None:
        self._stop.set()

    def _sample(self) -> Front:
        with self._sample_lock:
            front = self.backend.front()
            self.state.sample(front, self.backend.clipboard_change_count())
            return front

    def _poll(self) -> None:
        while not self._stop.is_set():
            try:
                self._sample()
                if self.backend.input_monitor_alive():
                    self.state.poll_corner(self.backend.pointer)
                for message in self.state.drain_notifications():
                    self.backend.notify(message)
            except Exception as exc:
                self.state.log.write(f"poller error: {type(exc).__name__}")
            self._stop.wait(0.25)

    def _report(self) -> str:
        with self._tool_lock:
            with self.state.lock:
                observed_clicks = self.state.user_counts["click"]
            front = self._sample()
            try:
                displays = self.backend.displays()
            except BackendError:
                displays = []
            return render_report(self.state, front, observed_clicks, self.backend.input_monitor_alive(), displays)

    def _permit(self, action: guard.Action, *, verify_front: bool = False) -> None:
        guard.check(self.backend, self.state, action, verify_front=verify_front)
        self.state.mark_agent_action()

    def _act(
        self, description: str, expect_app: str | None, kind: guard.ActionKind,
        run: Callable[[guard.Action], str | None],
    ) -> str:
        with self._tool_lock:
            try:
                action = guard.preflight(self.backend, self.state, expect_app, kind)
            except BackendError as exc:
                action = str(exc)
            if isinstance(action, str):
                return f"NOT DONE: {action}\n{self._report()}"
            try:
                self._permit(action, verify_front=True)
                note = run(action)
            except (guard.Interrupted, BackendError) as exc:
                self.state.event("agent", f"{description} INTERRUPTED: {exc}")
                progress = exc.progress if isinstance(exc, guard.Interrupted) else ""
                return f"INTERRUPTED: {description} stopped because {exc}. {progress}\n{self._report()}"
            self.state.event("agent", description)
            frame = self.state.frame
            settle_ms = settle(self.backend, self.state, frame.display.id if frame else None)
            suffix = f" {note}" if note else ""
            return f"done: {description}{suffix} | settle_ms={settle_ms}\n{self._report()}"

    def _restore_pointer(self, action: guard.Action, before: tuple[float, float]) -> None:
        """Put the user's pointer back where it was, unless the user has moved since we started."""
        with self.state.lock:
            # stop means stop: after a pause nothing but a button release may be sent
            untouched = (self.state.pointer_sequence == action.pointer_sequence
                         and not self.state.paused and self.state.pause_sequence == action.pause_sequence)
        if untouched:
            self.backend.mouse("move", *before)

    def _point(self, x: int, y: int) -> tuple[float, float]:
        frame = self.state.frame
        assert frame is not None  # checked by preflight
        if not (0 <= x < frame.size[0] and 0 <= y < frame.size[1]):
            raise BackendError("coordinates are outside your last screenshot")
        return frame.point(x, y)

    def screenshot(self, display: str | None = None) -> list[Image | str]:
        """Capture one display (default main). Coordinates in this image apply to pointer tools.
        Use an ID from the display list to select another display. The red ring marks the pointer.
        """
        with self._tool_lock:
            try:
                image, info = self._screenshot(display)
            except BackendError as exc:
                return [f"NOT DONE: {exc}\n{self._report()}"]
            return [image, f"{info}\n{self._report()}"]

    def _screenshot(self, display: str | None) -> tuple[Image, str]:
        displays = self.backend.displays()
        selected = next((d for d in displays if d.id == display or (display is None and d.main)), None)
        if selected is None:
            raise BackendError(f"Display {display!r} is not available")
        with self.state.lock:
            counts = self.state.user_counts.copy()
            peers = self.state.peer_counts.copy()
        front = self.backend.front()
        full = self.backend.capture(selected.id)
        if front != self.backend.front() or selected not in self.backend.displays():
            raise BackendError("The front window or display changed during capture. Take a new screenshot.")
        width, height = selected.width, selected.height
        img = full.resize((width, height)) if full.size != (width, height) else full.copy()
        mx, my = self.backend.pointer()
        mx, my = mx - selected.x, my - selected.y
        if 0 <= mx < width and 0 <= my < height:
            ImageDraw.Draw(img).ellipse((mx - 12, my - 12, mx + 12, my + 12), outline=(255, 0, 0), width=3)
        img.thumbnail((MAX_EDGE, MAX_EDGE))
        frame = Frame(full, selected, img.size, front, counts, peers)
        data = io.BytesIO()
        img.save(data, format="JPEG", quality=80)
        self.state.frame = frame
        info = (f"image {img.width}x{img.height}; pointer at {mx * img.width / width:.0f},"
                f"{my * img.height / height:.0f}; display {selected.id}")
        if self.backend.secure_input():
            info += "; secure input ON (password field?) — all input is refused"
        if not self.backend.input_monitor_alive():
            info += "; WARNING input monitor down, cannot see user actions, input refused"
        return Image(data=data.getvalue(), format="jpeg"), info

    def zoom(self, x: int, y: int, width: int, height: int) -> list[Image | str]:
        """Full-resolution crop of YOUR LAST SCREENSHOT, in that screenshot's coordinates."""
        with self._tool_lock:
            if self.state.frame is None:
                try:
                    self._screenshot(None)
                except BackendError as exc:
                    return [f"NOT DONE: {exc}\n{self._report()}"]
            frame = self.state.frame
            assert frame is not None
            kx, ky = frame.full.width / frame.size[0], frame.full.height / frame.size[1]
            box = (max(0, int(x * kx)), max(0, int(y * ky)),
                   min(frame.full.width, int((x + width) * kx)), min(frame.full.height, int((y + height) * ky)))
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError(f"zoom region is empty or outside the screenshot\n{self._report()}")
            crop = frame.full.crop(box)
            crop.thumbnail((ZOOM_MAX_EDGE, ZOOM_MAX_EDGE))
            data = io.BytesIO()
            crop.save(data, format="PNG")
            return [Image(data=data.getvalue(), format="png"), self._report()]

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, expect_app: str | None = None) -> str:
        """Click at (x, y). button left|right; clicks 1-3. expect_app is the exact front app name.
        Refuses if the user acted since your last screenshot.
        """
        btn: Button = "right" if button == "right" else "left"
        count = max(1, min(clicks, 3))

        def run(action: guard.Action) -> None:
            px, py = self._point(x, y)
            before = self.backend.pointer()
            self.backend.mouse("move", px, py)
            self.state.sleep(0.05)
            try:
                for index in range(1, count + 1):
                    self._permit(action)
                    self.backend.mouse("down", px, py, btn, index)
                    self.backend.mouse("up", px, py, btn, index)
                    self.state.sleep(0.06)
            finally:
                self._restore_pointer(action, before)

        return self._act(f"{button} click x{count} at {x},{y} in {self.state.app}", expect_app, "coords", run)

    def move_mouse(self, x: int, y: int) -> str:
        """Move the pointer to (x, y) (hover)."""
        def run(action: guard.Action) -> None:
            self.backend.mouse("move", *self._point(x, y))

        return self._act(f"move to {x},{y}", None, "coords", run)

    def drag(self, from_x: int, from_y: int, to_x: int, to_y: int, expect_app: str | None = None) -> str:
        """Press at from, drag smoothly to to, release. Releases the button if interrupted."""
        def run(action: guard.Action) -> None:
            x, y = start_x, start_y = self._point(from_x, from_y)
            end_x, end_y = self._point(to_x, to_y)
            before = self.backend.pointer()
            self.backend.mouse("move", x, y)
            self._permit(action)
            self.backend.mouse("down", x, y)
            completed = False
            try:
                for index in range(1, 21):
                    self._permit(action)
                    x = start_x + (end_x - start_x) * index / 20
                    y = start_y + (end_y - start_y) * index / 20
                    self.backend.mouse("drag", x, y)
                    self.state.sleep(0.015)
                completed = True
            finally:
                if completed:
                    self.backend.mouse("up", x, y)
                else:
                    # interrupted: release where the user's pointer is now, never yank it back
                    self.backend.mouse("up", *self.backend.pointer())
                self._restore_pointer(action, before)

        return self._act(f"drag {from_x},{from_y} -> {to_x},{to_y}", expect_app, "coords", run)

    def scroll(self, x: int, y: int, direction: str = "down", amount: int = 5,
               expect_app: str | None = None) -> str:
        """Scroll at (x, y). direction up|down|left|right, amount in wheel lines."""
        dy = {"up": amount, "down": -amount}.get(direction, 0)
        dx = {"left": amount, "right": -amount}.get(direction, 0)

        def run(action: guard.Action) -> None:
            px, py = self._point(x, y)
            before = self.backend.pointer()
            self.backend.mouse("move", px, py)
            try:
                self._permit(action)
                self.backend.scroll(px, py, dx, dy)
            finally:
                self._restore_pointer(action, before)

        return self._act(f"scroll {direction} {amount} at {x},{y}", expect_app, "coords", run)

    def key(self, combo: str, expect_app: str | None = None) -> str:
        """Press a key or shortcut, e.g. "return", "esc", "cmd+c", "cmd+shift+t", "ctrl+tab".
        Use expect_app for destructive shortcuts so they go to the right app.
        """
        try:
            trimmed = combo.strip()
            if trimmed == "+" or trimmed.endswith("++"):
                mods, _ = normalize_combo(trimmed[:-1] + "space")
                name = "+"
            else:
                mods, name = normalize_combo(combo)
            if len(name) == 1 and not name.isprintable():
                raise KeyError(name)
        except KeyError as exc:
            return f"NOT DONE: unknown key {exc}\n{self._report()}"

        def run(action: guard.Action) -> None:
            pressed: set[str] = set()

            def release(mod: str) -> None:
                pressed.remove(mod)
                self.backend.key(mod, False, frozenset(pressed))

            with ExitStack() as releases:
                for mod in MODIFIER_ORDER:
                    if mod in mods:
                        pressed.add(mod)
                        self.backend.key(mod, True, frozenset(pressed))
                        releases.callback(release, mod)
                        self._permit(action)
                self.backend.key(name, True, mods)
                self.backend.key(name, False, mods)

        return self._act(f"key {combo} in {self.state.app}", expect_app, "keys", run)

    def type_text(self, text: str, expect_app: str | None = None) -> str:
        """Type Unicode text in the focused field. Newlines press Return. Reports progress if interrupted."""
        def run(action: guard.Action) -> str:
            typed = 0
            try:
                for index, char in enumerate(text):
                    self._permit(action, verify_front=index % FRONT_CHECK_EVERY == 0)
                    self.backend.type_char(char)
                    typed += 1
                    self.state.sleep(0.008)
            except guard.Interrupted as exc:
                exc.progress = f"Typed {typed} of {len(text)} characters; nothing after that was sent."
                raise
            return f"({typed} chars)"

        return self._act(f"typed {len(text)} chars in {self.state.app}", expect_app, "keys", run)

    def open_app(self, name: str) -> str:
        """Open / bring to front an app by name, e.g. "Safari", "Finder", "TextEdit"."""
        def run(action: guard.Action) -> None:
            self.backend.open_app(name)
            self.state.sleep(1.2)

        return self._act(f"open_app {name}", None, "app", run)

    def get_context(self, seconds: int = 0) -> str:
        """Report what is on screen and what the user/apps did. Counts as looking.
        seconds>0 includes the timeline for that interval.
        """
        with self._tool_lock:
            report = self._report()
            if not seconds:
                return report
            cutoff = time.time() - seconds
            with self.state.lock:
                rows = [timeline_row(entry) for entry in self.state.timeline if entry.at >= cutoff]
            return report + f"\nTimeline (last {seconds}s):\n" + ("\n".join(rows) or "  (empty)")

    def wait_for_user(self, idle_seconds: float = 3, timeout: float = 60) -> str:
        """Wait until the user has stopped using mouse/keyboard for idle_seconds (max timeout)."""
        end = self.state.clock() + min(timeout, 300)
        while self.state.clock() < end:
            with self.state.lock:
                idle = self.state.clock() - self.state.last_user_input >= idle_seconds and not self.state.paused
            if idle:
                return f"user idle {idle_seconds}s+\n{self._report()}"
            self.state.sleep(0.25)
        return f"timeout: user still active or paused\n{self._report()}"

    def wait(self, seconds: float = 1.0) -> str:
        """Pause (e.g. for a page to load), then report what changed."""
        self.state.sleep(max(0, min(seconds, 15)))
        return self._report()

    def status(self) -> str:
        """Report the backend, its capabilities, and input-monitor health."""
        capabilities = json.dumps(asdict(self.backend.capabilities()), sort_keys=True)
        monitor = "alive" if self.backend.input_monitor_alive() else "down"
        return f"backend: {self.backend.name}\ncapabilities: {capabilities}\ninput monitor: {monitor}\n{self._report()}"


def create_mcp(tools: ComputerTools) -> FastMCP:
    mcp = FastMCP("mac-computer", instructions=INSTRUCTIONS)
    for tool in (tools.screenshot, tools.zoom):
        mcp.add_tool(tool, structured_output=False)
    for tool in (
        tools.click, tools.move_mouse, tools.drag, tools.scroll, tools.key,
        tools.type_text, tools.open_app, tools.get_context, tools.wait_for_user, tools.wait, tools.status,
    ):
        mcp.add_tool(tool)
    return mcp


def main() -> None:
    state = State(log=EventLog(
        Path.home() / "Library/Logs/mac-computer.log",
        enabled=os.environ.get("MAC_COMPUTER_LOG") == "1",
        titles=os.environ.get("MAC_COMPUTER_LOG_TITLES") == "1",
    ))
    backend = get_backend(on_pause=state.toggle_pause)
    tools = ComputerTools(backend, state)
    mcp = create_mcp(tools)
    state.log.write("server started")
    tools.start()
    server = threading.Thread(target=mcp.run, daemon=True, name="mcp")
    server.start()
    try:
        backend.run_main_loop(server.is_alive)
    finally:
        tools.stop()
        state.log.write("server stopped")
