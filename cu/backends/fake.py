"""Deterministic in-memory backend for core and MCP tests."""
from __future__ import annotations

import time
from collections.abc import Callable
from threading import RLock

from PIL import Image as PILImage
from PIL.Image import Image

from cu.backends.base import BackendError, Button, Capabilities, Display, InputKind, MouseKind, OnInput, Who

Event = tuple[object, ...]


class FakeBackend:
    name = "fake"

    def __init__(
        self, displays: list[Display] | None = None, *, on_pause: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = RLock()
        self.display_list = displays if displays is not None else [Display("main", 0, 0, 1024, 768, 1.0, True)]
        self.images: dict[str, Image] = {}
        self.captures: list[str] = []
        self.events: list[Event] = []
        self.notifications: list[str] = []
        self.on_event: Callable[[Event], None] | None = None
        self._on_input: OnInput | None = None
        self._on_pause = on_pause
        self.front_window = ("TextEdit", "Untitled")
        self.secure = False
        self.screen_locked = False
        self.monitor_alive = True
        self.held_modifiers = False
        self.clipboard_count = 0
        self.pointer_position = (100.0, 100.0)

    def start(self, on_input: OnInput) -> None:
        with self._lock:
            self._on_input = on_input

    def capabilities(self) -> Capabilities:
        return Capabilities(
            observe_user_input=self.monitor_alive, detect_other_agents=self.monitor_alive,
            detect_secure_input=True, detect_lock=True, multi_display=True,
        )

    def input_monitor_alive(self) -> bool:
        return self.monitor_alive

    def run_main_loop(self, keep_running: Callable[[], bool]) -> None:
        while keep_running():
            time.sleep(0.01)

    def displays(self) -> list[Display]:
        return self.display_list.copy()

    def capture(self, display_id: str | None = None) -> Image:
        with self._lock:
            for display in self.display_list:
                if display.id == display_id or (display_id is None and display.main):
                    self.captures.append(display.id)
                    if display.id in self.images:
                        return self.images[display.id].copy()
                    size = round(display.width * display.scale), round(display.height * display.scale)
                    return PILImage.new("RGB", size)
        raise BackendError(f"Display {display_id!r} is not available")

    def pointer(self) -> tuple[float, float]:
        return self.pointer_position

    def front(self) -> tuple[str, str]:
        return self.front_window

    def front_verified(self) -> str:
        return self.front()[0]

    def clipboard_change_count(self) -> int:
        return self.clipboard_count

    def secure_input(self) -> bool:
        return self.secure

    def locked(self) -> bool:
        return self.screen_locked

    def modifiers_held(self) -> bool:
        return self.held_modifiers

    def _record(self, *event: object) -> None:
        with self._lock:
            self.events.append(event)
        if self.on_event is not None:
            self.on_event(event)

    def mouse(self, kind: MouseKind, x: float, y: float, button: Button = "left", clicks: int = 1) -> None:
        self.pointer_position = (x, y)
        self._record("mouse", kind, x, y, button, clicks)

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        self.pointer_position = (x, y)
        self._record("scroll", x, y, dx, dy)

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        self._record("key", name, down, mods)

    def type_char(self, ch: str) -> None:
        self._record("text", ch)

    def open_app(self, name: str) -> None:
        if name != self.front_window[0]:
            self.front_window = (name, "(no window)")
        self._record("open_app", name)

    def notify(self, text: str) -> None:
        self.notifications.append(text)

    def simulate_user_input(
        self, kind: InputKind, position: tuple[int, int] | None = None, *, who: Who = "user",
    ) -> None:
        with self._lock:
            if position is not None:
                self.pointer_position = position
            callback = self._on_input if self.monitor_alive else None
        if callback is not None:
            callback(who, kind, position)

    def simulate_pause_hotkey(self, *, injected: bool = False) -> None:
        if not injected and self.monitor_alive:
            self.simulate_user_input("key")
            if self._on_pause is not None:
                self._on_pause("hotkey")
