"""The contract every OS backend implements.

The co-presence logic (who did what, refusing stale or blind actions, interrupting mid-action,
the "since last step" report) lives in `cu.core` and is OS-agnostic. A backend only answers
questions about the machine and injects input. It never decides whether an action is allowed.

Rules for implementers:
  * Fail closed. If a backend cannot tell, `secure_input()` returns True, `locked()` returns
    True only if it is really locked, `input_monitor_alive()` returns False.
  * Every event the backend injects must be recognisable by its own input monitor as "self"
    and must NOT be reported through `on_input`. Events injected by *other* instances of this
    tool are reported as who="other-agent" when the OS makes that possible.
  * Coordinates are in *points* (logical pixels) of the virtual desktop, origin top-left of the
    main display. `capture()` returns physical pixels; `Display.scale` converts.
  * Injected mouse events never carry the user's held modifiers.
  * Methods must be thread-safe enough to be called from the MCP worker thread while the input
    monitor runs on its own thread.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal, Protocol, runtime_checkable

from PIL.Image import Image

Who = Literal["user", "other-agent"]
InputKind = Literal["click", "key", "scroll", "move"]
OnInput = Callable[[Who, InputKind, "tuple[int, int] | None"], None]
MouseKind = Literal["move", "down", "up", "drag"]
Button = Literal["left", "right", "middle"]

# Portable key names. Backends map these to native codes. Single printable characters
# ("a", "1", "/", ...) are also valid and mean "the key that produces this character on the
# user's current layout" (backends should use the active layout, not assume US ANSI).
KEY_NAMES = frozenset({
    "return", "enter", "tab", "space", "backspace", "delete", "fwd-delete", "esc", "escape",
    "home", "end", "pageup", "pagedown", "left", "right", "up", "down",
    *(f"f{i}" for i in range(1, 21)),
})
MODIFIERS = frozenset({"cmd", "ctrl", "alt", "shift", "fn"})  # "cmd" = Command / Windows / Super
MOD_ALIASES = {"command": "cmd", "win": "cmd", "super": "cmd", "meta": "cmd",
               "control": "ctrl", "option": "alt", "opt": "alt"}


@dataclass(frozen=True)
class Display:
    id: str
    x: int            # points, virtual-desktop origin = top-left of the main display
    y: int
    width: int        # points
    height: int
    scale: float      # physical pixels per point
    main: bool = False


@dataclass
class Capabilities:
    """What this backend can really do on this machine right now. Reported to the agent."""
    observe_user_input: bool = False     # can tell the user's input apart from ours
    detect_other_agents: bool = False
    detect_secure_input: bool = False
    detect_lock: bool = False
    multi_display: bool = False
    accessibility: bool = False          # element tree / element actions available
    notes: list[str] = field(default_factory=list)


class BackendError(RuntimeError):
    """An action could not be performed (permission missing, app not found, ...)."""


@runtime_checkable
class Backend(Protocol):
    name: str  # "macos", "windows", "linux-x11", "linux-wayland", "fake"

    # ---- lifecycle
    def start(self, on_input: OnInput) -> None:
        """Start the input monitor (on its own thread). Call on_input for every input event
        that is not ours. Must return promptly."""

    def capabilities(self) -> Capabilities: ...

    def input_monitor_alive(self) -> bool: ...

    def run_main_loop(self, keep_running: Callable[[], bool]) -> None:
        """Block on the main thread while keep_running() is true, servicing whatever the OS
        needs on the main thread (macOS: the AppKit run loop). Others may just sleep."""

    # ---- screen
    def displays(self) -> list[Display]: ...

    def capture(self, display_id: str | None = None) -> Image:
        """RGB image of one display (main if None) at physical resolution."""

    def pointer(self) -> tuple[float, float]:
        """Pointer position in points."""

    # ---- state
    def front(self) -> tuple[str, str]:
        """(front app name, front window title). Fast, no subprocess; may be slightly stale."""

    def front_verified(self) -> str:
        """Front app name from the most authoritative source. Called right before acting."""

    def clipboard_change_count(self) -> int: ...

    def secure_input(self) -> bool:
        """True if a password field / secure desktop has input. Unknown -> True."""

    def locked(self) -> bool: ...

    def modifiers_held(self) -> bool:
        """True if the user is physically holding cmd/ctrl/alt/shift."""

    # ---- input injection (tagged as ours)
    def mouse(self, kind: MouseKind, x: float, y: float, button: Button = "left", clicks: int = 1) -> None: ...

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        """Wheel lines; dy > 0 scrolls up, dx > 0 scrolls left."""

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        """One key transition. name is in KEY_NAMES, a single character, or a modifier."""

    def type_char(self, ch: str) -> None:
        """Type one Unicode character (any plane) into the focused element; '\\n' = Return."""

    # ---- apps and notifications
    def open_app(self, name: str) -> None:
        """Launch or activate an app by name. Raise BackendError on failure."""

    def notify(self, text: str) -> None:
        """Show a user-visible notification. Text is data: never interpolate it into code."""


def normalize_combo(combo: str) -> tuple[frozenset[str], str]:
    """"cmd+Shift+T" -> ({"cmd","shift"}, "t"). Raises KeyError for unknown names."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise KeyError(combo)
    mods = set()
    for p in parts[:-1]:
        p = MOD_ALIASES.get(p, p)
        if p not in MODIFIERS:
            raise KeyError(p)
        mods.add(p)
    k = parts[-1]
    if k not in KEY_NAMES and len(k) != 1:
        raise KeyError(k)
    return frozenset(mods), k
