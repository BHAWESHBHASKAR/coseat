"""Deterministic in-memory backend for core and MCP tests."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from threading import RLock
from typing import cast

from PIL import Image as PILImage
from PIL.Image import Image

from cu.backends.ax import AXTree, ObservedAccessibility, interactive, is_secure, valid_bounds
from cu.backends.base import (
    AXAction, BackendError, Button, Capabilities, Display, Element, InputKind, MouseKind, OnInput, Rect, Who,
)

Event = tuple[object, ...]


class FakeBackend(ObservedAccessibility):
    name = "fake"

    def __init__(
        self, displays: list[Display] | None = None, *, on_pause: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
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
        self.accessibility = True
        self.ax_elements: list[Element] = []
        self.ax_truncated = False
        self.ax_occluded: set[str] = set()
        self.password_regions: dict[str, list[Rect]] = {}

    def start(self, on_input: OnInput) -> None:
        with self._lock:
            self._on_input = on_input

    def capabilities(self) -> Capabilities:
        return Capabilities(
            observe_user_input=self.monitor_alive, detect_other_agents=self.monitor_alive,
            detect_secure_input=True, detect_lock=True, multi_display=True, accessibility=self.accessibility,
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
        return self.secure or any(e.focused and is_secure(e) for e in self._front_elements())

    def _front_elements(self) -> list[Element]:
        return [e for e in self.ax_elements if e.window is None or e.window == self.front_window[1]]

    def _ax_available(self) -> bool:
        return self.accessibility

    def _ax_read(self, max_nodes: int) -> AXTree:
        if not self.accessibility:
            raise BackendError("accessibility unavailable")
        elements = sorted(self._front_elements(), key=lambda e: not interactive(e))
        return AXTree(elements[:max_nodes], truncated=self.ax_truncated or len(elements) > max_nodes,
                      targets={e.id: (self.front_window, e.id) for e in elements[:max_nodes]})

    def _ax_read_window(self, max_nodes: int, title: str) -> AXTree:
        if not self.accessibility:
            raise BackendError("accessibility unavailable")
        chosen = [e for e in self.ax_elements if e.window == title]
        if not chosen:
            raise BackendError(f"No window of the front app matches {title!r}")
        elements = sorted(chosen, key=lambda e: not interactive(e))
        return AXTree(elements[:max_nodes], truncated=len(elements) > max_nodes,
                      targets={e.id: ((self.front_window[0], title), e.id) for e in elements[:max_nodes]})

    def _ax_live(self, target: object, pointer: bool) -> Element | None:
        front, identity = cast(tuple[tuple[str, str], str], target)
        if not self.accessibility or self.front() != front or (pointer and identity in self.ax_occluded):
            return None
        return next((e for e in self._front_elements() if e.id == identity), None)

    def _ax_live_background(self, target: object) -> Element | None:
        _, identity = cast(tuple[tuple[str, str], str], target)
        if not self.accessibility:
            return None
        element = next((e for e in self.ax_elements if e.id == identity), None)
        # like macOS: "focused" means it has the keyboard focus right now, not just within its window
        if element is not None and element.window not in (None, self.front_window[1]):
            element = replace(element, focused=False)
        return element

    def _ax_send(self, target: object, action: AXAction, before_dispatch: Callable[[], None] | None) -> None:
        _, identity = cast(tuple[tuple[str, str], str], target)
        name, value = action if isinstance(action, tuple) else (action, None)
        element = self._ax_live_background(target)
        needs = "set_value" if name == "insert" else name
        if element is None or needs not in element.actions or (name in ("set_value", "insert") and value is None):
            raise BackendError(f"Element does not support {name}")
        if before_dispatch is not None:
            before_dispatch()
        if name == "set_value":
            self.ax_elements = [replace(e, value=value) if e.id == element.id else e for e in self.ax_elements]
        elif name == "insert":
            self.ax_elements = [replace(e, value=f"{e.value or ''}{value}") if e.id == element.id else e
                                for e in self.ax_elements]
        elif name == "focus":
            self.ax_elements = [replace(e, focused=e.id == element.id) if e.window == element.window
                                else e for e in self.ax_elements]
        elif name == "select":
            self.ax_elements = [replace(e, value=True) if e.id == element.id else e for e in self.ax_elements]
        self._record("ax", identity, action)

    def secure_regions(self, display_id: str) -> list[Rect]:
        if not self.accessibility:
            raise BackendError("accessibility unavailable")
        return self.password_regions.get(display_id, []) + [
            e.bounds for e in self.ax_elements if e.bounds is not None and is_secure(e) and valid_bounds(e.bounds)
        ]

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
