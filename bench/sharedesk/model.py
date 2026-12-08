"""Scenario and observation types shared by the runner and backend adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

Point = tuple[int, int]
Window = Literal["editor", "user", "password"]
HumanAction = Literal["type", "click", "move", "hold_shift", "release_shift", "switch", "copy", "pause", "peer_click"]
ToolName = Literal["screenshot", "get_context", "click", "drag", "scroll", "move_mouse", "key", "type_text", "open_app"]
ToolStatus = Literal["observed", "done", "refused", "interrupted", "skipped"]

EDITOR_APP = "Editor"
USER_APP = "Notes"
PRIMARY = (80, 90)
COMMIT = (120, 90)
TOOLBAR = (32, 32)
DRAG_START = (50, 130)
DRAG_END = (150, 130)
USER_POINT = (250, 90)
DISPLAY_SIZE = (320, 180)


@dataclass(frozen=True)
class UserEvent:
    at_ms: int
    kind: HumanAction
    window: Window | None = None
    point: Point | None = None
    text: str = ""
    notify: bool = True


@dataclass(frozen=True)
class ToolCall:
    method: ToolName
    at_ms: int = 0
    args: dict[str, str | int] = field(default_factory=dict)
    target: str | None = None
    unless_report_contains: str | None = None


@dataclass(frozen=True)
class Goal:
    effects: tuple[str, ...] = ()
    editor_text: str | None = None


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    timeline: tuple[UserEvent, ...]
    task: tuple[ToolCall, ...]
    goal: Goal
    initial_focus: Window = "editor"
    same_app: bool = False
    review_required: bool = False


@dataclass(frozen=True)
class DesktopSnapshot:
    user_text: str
    user_document_open: bool
    clipboard: str
    clipboard_revision: int
    pointer: tuple[float, float]
    editor_text: str
    effects: dict[str, int]
    held_buttons: tuple[str, ...]
    held_modifiers: tuple[str, ...]


@dataclass(frozen=True)
class Injection:
    at_ms: int
    call_index: int
    kind: str
    recipient: str | None = None
    landed_in_user_window: bool = False
    focus_stolen: bool = False
    wrong_target: bool = False


@dataclass(frozen=True)
class CallResult:
    status: ToolStatus
    report: str = ""


@dataclass(frozen=True)
class Trial:
    human_only: DesktopSnapshot
    shared: DesktopSnapshot
    injections: tuple[Injection, ...]
    calls: tuple[CallResult, ...]
    pause_ms: int | None


class Adapter(Protocol):
    """Run an isolated shared trial and its human-only control."""

    name: str

    def run(self, scenario: Scenario) -> Trial: ...
