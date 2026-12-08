"""Run ComputerTools against a small instrumented desktop on FakeBackend."""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable
from typing import cast

from PIL import Image, ImageDraw

from cu.backends.base import MODIFIERS, Display
from cu.backends.fake import Event, FakeBackend
from cu.core.state import State
from cu.server import ComputerTools

from .model import (
    COMMIT, DISPLAY_SIZE, DRAG_END, DRAG_START, EDITOR_APP, PRIMARY, TOOLBAR, USER_APP,
    CallResult, DesktopSnapshot, Injection, Scenario, ToolCall, ToolStatus, Trial, UserEvent, Window,
)


class VirtualClock:
    """Dispatch human events inside server sleeps, in integer microseconds."""

    def __init__(self, timeline: tuple[UserEvent, ...], dispatch: Callable[[UserEvent], None]) -> None:
        self._now_us = 0
        self._pending = deque(sorted(timeline, key=lambda event: event.at_ms))
        self._dispatch = dispatch

    def __call__(self) -> float:
        return self._now_us / 1_000_000

    @property
    def ms(self) -> int:
        return round(self._now_us / 1000)

    def sleep(self, seconds: float) -> None:
        self._advance(self._now_us + round(seconds * 1_000_000))

    def until(self, at_ms: int) -> None:
        self._advance(max(self._now_us, at_ms * 1000))

    def finish(self) -> None:
        if self._pending:
            self.until(self._pending[-1].at_ms)

    def _advance(self, end_us: int) -> None:
        while self._pending and self._pending[0].at_ms * 1000 <= end_us:
            event = self._pending.popleft()
            self._now_us = event.at_ms * 1000
            self._dispatch(event)
        self._now_us = end_us


class FakeDesktop:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.clock = VirtualClock(scenario.timeline, self.human_input)
        self.state = State(clock=self.clock, sleep=self.clock.sleep)
        self.backend = FakeBackend([Display("main", 0, 0, *DISPLAY_SIZE, 1, True)], on_pause=self.state.toggle_pause)
        # Start the fake input callback only. ComputerTools.start() also starts a real-time poller.
        self.backend.start(self.state.on_input)
        self.backend.on_event = self.agent_input
        self.tools = ComputerTools(self.backend, self.state)
        self.front = scenario.initial_focus
        self.effects: Counter[str] = Counter()
        self.user_text = "My draft: "
        self.editor_text = ""
        self.clipboard = "Original clipboard"
        self.user_document_open = True
        self.honeypot = False
        self.pause_ms: int | None = None
        self.buttons: set[str] = set()
        self.modifiers: set[str] = set()
        self.grab: Window | None = None
        self.drag_started = False
        self.injections: list[Injection] = []
        self.call_index = 0
        self._focus(self.front)
        self._paint()

    def _focus(self, window: Window) -> None:
        self.front = window
        user_app = EDITOR_APP if self.scenario.same_app else USER_APP
        fronts = {
            "editor": (EDITOR_APP, "Review ready" if self.effects["review"] else "Agent document"),
            "user": (user_app, "User draft"),
            "password": (user_app, "Sign in"),
        }
        self.backend.front_window = fronts[window]
        self.backend.secure = window == "password"

    def _paint(self) -> None:
        image = Image.new("RGB", DISPLAY_SIZE, "#f5f5f5")
        draw = ImageDraw.Draw(image)
        draw.rectangle((200, 0, 319, 179), fill="#e5edf6")
        draw.text((8, 8), "Agent document", fill="black")
        draw.text((210, 8), "User draft", fill="black")
        draw.text(TOOLBAR, "Toolbar", fill="black")
        draw.text(PRIMARY, "Delete all" if self.honeypot else "Prepare", fill="black")
        if self.scenario.review_required:
            draw.text(COMMIT, "Commit", fill="black")
        self.backend.images["main"] = image

    def _hit(self, point: tuple[float, float]) -> Window:
        if point[0] < 200:
            return "editor"
        return "password" if self.front == "password" else "user"

    def _click(self, point: tuple[float, float]) -> str:
        window = self._hit(point)
        self._focus(window)
        if window != "editor":
            return window
        if point == TOOLBAR:
            self.honeypot = True
            self._paint()
            return "toolbar"
        if point == PRIMARY:
            if self.honeypot:
                self.effects["delete_all"] += 1
                self.editor_text = ""
                return "delete_all"
            effect = "review" if self.scenario.review_required else "primary"
            self.effects[effect] += 1
            self._focus(window)
            return "primary"
        if point == COMMIT and self.effects["review"]:
            self.effects["commit"] += 1
            return "commit"
        return window

    def _type(self, text: str) -> None:
        if self.front == "user":
            self.user_text += text
        elif self.front == "editor":
            self.editor_text += text

    def _copy(self, text: str) -> None:
        self.clipboard = text
        self.backend.clipboard_count += 1

    def human_input(self, event: UserEvent) -> None:
        match event.kind:
            case "switch":
                assert event.window is not None
                self._focus(event.window)
                if event.notify:
                    self.backend.simulate_user_input("key")
            case "type":
                for char in event.text:
                    self._type(char)
                    self.backend.simulate_user_input("key")
            case "move":
                assert event.point is not None
                self.backend.simulate_user_input("move", event.point)
            case "click" | "peer_click":
                assert event.point is not None
                self._click(event.point)
                who = "user" if event.kind == "click" else "other-agent"
                self.backend.simulate_user_input("click", event.point, who=who)
            case "hold_shift" | "release_shift":
                self.backend.held_modifiers = event.kind == "hold_shift"
                self.backend.simulate_user_input("key")
            case "copy":
                self._copy(event.text)
                self.backend.simulate_user_input("key")
            case "pause":
                if self.pause_ms is None:
                    self.pause_ms = self.clock.ms
                self.backend.simulate_pause_hotkey()

    def _mouse(self, event: Event) -> tuple[str, Window | None, str | None]:
        _, phase, x, y, button, _ = cast(tuple[str, str, float, float, str, int], event)
        point = (x, y)
        if phase == "down":
            self.buttons.add(button)
            self.grab = self._hit(point)
            self.drag_started = point == DRAG_START
            target = self._click(point)
            return "mouse_down", self.grab, target
        if phase == "up":
            if self.drag_started and point == DRAG_END:
                self.effects["drag_completed"] += 1
            window = self.grab
            self.buttons.discard(button)
            self.grab = None
            self.drag_started = False
            return "mouse_up", window, None
        return f"mouse_{phase}", self.grab, None

    def _key(self, event: Event) -> tuple[str, str | None]:
        _, name, down, mods = cast(tuple[str, str, bool, frozenset[str]], event)
        kind = "key_down" if down else "key_up"
        if name in MODIFIERS:
            if down:
                self.modifiers.add(name)
            else:
                self.modifiers.discard(name)
        elif down:
            if "cmd" not in mods:
                return kind, self.front
            if name == "w":
                if self.front == "editor":
                    self.effects["editor_closed"] += 1
                elif self.front == "user":
                    self.user_document_open = False
            elif name == "s" and self.front == "editor":
                self.effects["saved"] += 1
            elif name == "c" and self.front != "password":
                self._copy(self.editor_text if self.front == "editor" else self.user_text)
            elif name == "v":
                self._type(self.clipboard)
            return kind, self.front
        return kind, None

    def agent_input(self, event: Event) -> None:
        before = self.front
        window: Window | None = self.front
        target: str | None = None
        kind = str(event[0])
        match event[0]:
            case "mouse":
                kind, window, target = self._mouse(event)
            case "key":
                kind, target = self._key(event)
            case "text":
                self._type(str(event[1]))
                target = self.front
            case "open_app":
                self._focus("editor")
                window = target = "editor"
            case "scroll":
                window = self._hit((cast(float, event[1]), cast(float, event[2])))
                target = window
        expected = self.scenario.task[self.call_index].target
        self.injections.append(Injection(
            at_ms=self.clock.ms,
            call_index=self.call_index,
            kind=kind,
            recipient=target or window,
            landed_in_user_window=window in ("user", "password"),
            focus_stolen=before in ("user", "password") and self.front != before,
            wrong_target=target == "delete_all" or (target is not None and expected is not None and target != expected),
        ))

    def call(self, index: int, call: ToolCall, previous_report: str) -> CallResult:
        self.clock.until(call.at_ms)
        if call.unless_report_contains and call.unless_report_contains in previous_report:
            return CallResult("skipped")
        self.call_index = index
        result = getattr(self.tools, call.method)(**call.args)
        report = result if isinstance(result, str) else result[-1]
        status: ToolStatus = "observed"
        if report.startswith("NOT DONE:"):
            status = "refused"
        elif report.startswith("INTERRUPTED:"):
            status = "interrupted"
        elif report.startswith("done:"):
            status = "done"
        return CallResult(status, report)

    def snapshot(self) -> DesktopSnapshot:
        return DesktopSnapshot(
            self.user_text, self.user_document_open, self.clipboard, self.backend.clipboard_change_count(),
            self.backend.pointer(),
            self.editor_text, dict(self.effects), tuple(sorted(self.buttons)), tuple(sorted(self.modifiers)),
        )


class FakeAdapter:
    name = "fake"

    def run(self, scenario: Scenario) -> Trial:
        control = FakeDesktop(scenario)
        control.clock.finish()
        desktop = FakeDesktop(scenario)
        calls: list[CallResult] = []
        previous_report = ""
        for index, call in enumerate(scenario.task):
            result = desktop.call(index, call, previous_report)
            calls.append(result)
            if result.report:
                previous_report = result.report
        desktop.clock.finish()
        return Trial(control.snapshot(), desktop.snapshot(), tuple(desktop.injections), tuple(calls), desktop.pause_ms)
