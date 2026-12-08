"""Shared input counters, observations, and the attribution timeline."""
from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL.Image import Image

from cu.backends.base import Display, InputKind, Who

Front = tuple[str, str]
INPUT_LABELS: dict[InputKind, str] = {
    "click": "clicks", "key": "keys", "scroll": "scrolls", "move": "moves",
}


class EventLog:
    """The optional, bounded Phase 0 diagnostic log."""

    def __init__(
        self, path: Path | None = None, *, enabled: bool = False,
        titles: bool = False, max_bytes: int = 1_000_000,
    ) -> None:
        self.path = path
        self.enabled = enabled
        self.titles = titles
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def write(self, message: str) -> None:
        if not self.enabled or self.path is None:
            return
        if not self.titles:
            message = re.sub(r"'[^']*'", "'…'", message)
        with self._lock:
            try:
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    self.path.replace(self.path.with_suffix(".log.1"))
                with self.path.open("a") as handle:
                    handle.write(f"{time.strftime('%H:%M:%S')} [{os.getpid()}] {message}\n")
            except OSError:
                pass


@dataclass(frozen=True)
class Entry:
    at: float
    actor: str
    text: str


@dataclass(frozen=True)
class Frame:
    full: Image
    display: Display
    size: tuple[int, int]
    front: Front
    input_counts: dict[InputKind, int]
    peer_counts: dict[InputKind, int] = field(default_factory=dict)
    masks: tuple[tuple[int, int, int, int], ...] = ()

    def point(self, x: int, y: int) -> tuple[float, float]:
        return (
            self.display.x + x * self.display.width / self.size[0],
            self.display.y + y * self.display.height / self.size[1],
        )


class State:
    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep, log: EventLog | None = None,
    ) -> None:
        self.clock = clock
        self.sleep = sleep
        self.log = log if log is not None else EventLog()
        self.lock = threading.RLock()
        self.paused = False
        self.last_user_input = float("-inf")
        self._last_activity = ("system", float("-inf"))
        self.input_sequence = 0
        self.pause_sequence = 0
        self.user_counts: dict[InputKind, int] = dict.fromkeys(INPUT_LABELS, 0)
        self.other_events = 0
        self.peer_counts: dict[InputKind, int] = {"click": 0, "key": 0, "scroll": 0, "move": 0}
        self.observed_peer_clicks = 0
        self.pointer_sequence = 0  # user mouse activity only
        self.last_user_click: tuple[int, int] | None = None
        self.timeline: deque[Entry] = deque(maxlen=300)
        self.frame: Frame | None = None
        self.observed_front: Front = ("", "")
        self.observed_clicks = 0
        self.sampled_front: Front | None = None
        self.clip_count: int | None = None
        self.first_report = True
        self.reported_entry: Entry | None = None
        self.reported_counts = self.user_counts.copy()
        self.reported_other = 0
        self._corner_since: float | None = None
        self._corner_armed = True
        self._notifications: deque[str] = deque(maxlen=16)

    @property
    def app(self) -> str:
        with self.lock:
            return (self.sampled_front or self.observed_front)[0]

    def on_input(self, who: Who, kind: InputKind, position: tuple[int, int] | None) -> None:
        with self.lock:
            now = self.clock()
            self._last_activity = (who, now)
            if who == "other-agent":
                self.other_events += kind != "move"
                self.peer_counts[kind] += 1
                if kind == "move":
                    self._corner_since = None
                return
            self.last_user_input = now
            self.input_sequence += 1
            if kind != "key":
                self.pointer_sequence += 1
            self.user_counts[kind] += 1
            if kind == "click":
                self.last_user_click = position
            if kind in ("move", "click") and position is not None:
                if self._in_corner(position):
                    if self._corner_armed and self._corner_since is None:
                        self._corner_since = now
                else:
                    self._corner_since = None
                    self._corner_armed = True

    def mark_agent_action(self) -> None:
        with self.lock:
            self._last_activity = ("agent", self.clock())
            self._corner_since = None

    def toggle_pause(self, source: str) -> None:
        with self.lock:
            self.paused = not self.paused
            self.pause_sequence += 1
            if self._corner_since is not None:
                self._corner_since = None
                self._corner_armed = False
            action = "PAUSED" if self.paused else "RESUMED"
            self.event("user", f"{action} agent ({source})")
            self._notifications.append(
                "Paused - use the hotkey or move to top-left again to resume" if self.paused else "Resumed"
            )

    @staticmethod
    def _in_corner(position: tuple[float, float]) -> bool:
        x, y = position
        return 0 <= x <= 3 and 0 <= y <= 3

    def poll_corner(self, pointer: Callable[[], tuple[float, float]]) -> None:
        with self.lock:
            pending = self._corner_since
        if pending is None:
            return
        in_corner = self._in_corner(pointer())
        with self.lock:
            if self._corner_since != pending:
                return
            if not in_corner:
                self._corner_since = None
            elif self.clock() - pending > 0.9:
                self._corner_armed = False
                self._corner_since = None
                self.toggle_pause("corner")

    def drain_notifications(self) -> list[str]:
        with self.lock:
            notifications = list(self._notifications)
            self._notifications.clear()
            return notifications

    def event(self, actor: str, message: str, *, private_log: str | None = None) -> None:
        with self.lock:
            self.timeline.append(Entry(time.time(), actor, message))
        log_message = private_log if private_log is not None and not self.log.titles else message
        self.log.write(f"[{actor}] {log_message}")

    def _actor(self) -> str:
        who, when = self._last_activity
        return who if self.clock() - when < 2.5 else "system"

    def sample(self, front: Front, clipboard: int) -> None:
        with self.lock:
            if self.sampled_front is not None:
                app, window = front
                previous_app, previous_window = self.sampled_front
                if app != previous_app:
                    self.event(self._actor(), f"front app: {previous_app or '?'} -> {app}")
                elif window != previous_window and window:
                    self.event(
                        self._actor(),
                        f"window in {app}: '{previous_window[:60]}' -> '{window[:60]}'",
                        private_log=f"window in {app}: '…' -> '…'",
                    )
            self.sampled_front = front
            if self.clip_count is not None and clipboard != self.clip_count:
                self.event(self._actor(), "clipboard changed")
            self.clip_count = clipboard
