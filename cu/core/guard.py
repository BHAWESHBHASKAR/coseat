"""Preflight, staleness checks, and interruption for desktop actions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from cu.backends.base import Backend
from cu.core.state import INPUT_LABELS, Front, State

ActionKind = Literal["coords", "keys", "app"]
USER_GRACE = 1.5
WAIT_FOR_QUIET = 6.0


class Interrupted(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.progress = ""


@dataclass(frozen=True)
class Action:
    app: str
    input_sequence: int
    pause_sequence: int
    front: Front = ("", "")
    other_events: int = 0
    fast_app: str = ""   # backend.front() name at preflight; compared cheaply before every event
    pointer_sequence: int = -1  # user mouse activity counter at preflight (pointer hand-back)


def _safety_refusal(backend: Backend, state: State) -> str | None:
    if backend.locked():
        return "Screen is locked. Ask the user to unlock."
    if state.paused:
        return "User paused you. Ask them to resume (use the hotkey or park mouse top-left again)."
    if not backend.input_monitor_alive():
        return ("Input monitor is down, so the user's actions cannot be seen; refusing to act. "
                "Check input monitoring permission for the app running the agent.")
    if backend.secure_input():
        return ("Secure input is on (a password field is focused, or the state is unknown); the user "
                "may be typing a password. Refusing all input. Ask the user to finish or click away.")
    return None


def _stale_reason(backend: Backend, state: State, kind: ActionKind, front: Front) -> str | None:
    app, window = front
    if kind == "coords":
        frame = state.frame
        reasons = []
        if frame is None:
            reasons.append("no screenshot taken yet")
        else:
            changes = [f"{state.user_counts[kind] - frame.input_counts[kind]} {INPUT_LABELS[kind]}"
                       for kind in ("click", "key", "scroll")
                       if state.user_counts[kind] > frame.input_counts[kind]]
            if changes:
                reasons.append("user did " + ", ".join(changes))
            peer = [f"{state.peer_counts[kind] - frame.peer_counts.get(kind, 0)} {INPUT_LABELS[kind]}"
                    for kind in ("click", "key", "scroll")
                    if state.peer_counts[kind] > frame.peer_counts.get(kind, 0)]
            if peer:
                reasons.append("another agent did " + ", ".join(peer))
            if front != frame.front:
                reasons.append(f"front window changed to {app} — {window[:50]!r}")
            if frame.display not in backend.displays():
                reasons.append("the screenshot's display configuration changed")
        if reasons:
            return "Screen may differ from your last screenshot (" + "; ".join(reasons) + "). Take a new screenshot."
    elif kind == "keys":
        reasons = []
        if front != state.observed_front or not app:
            old_app, old_window = state.observed_front
            reasons.append(f"front window is now {app} — {window[:50]!r}, "
                           f"you last saw {old_app} — {old_window[:50]!r}")
        clicks = state.user_counts["click"] - state.observed_clicks
        if clicks:
            reasons.append(f"user clicked {clicks}x since your last step (focus may have moved)")
        peer_clicks = state.peer_counts["click"] - state.observed_peer_clicks
        if peer_clicks:
            reasons.append(f"another agent clicked {peer_clicks}x since your last step")
        if reasons:
            return ("Keys would go somewhere you have not seen (" + "; ".join(reasons) +
                    "). Call get_context or screenshot first.")
    return None


def preflight(backend: Backend, state: State, expect_app: str | None, kind: ActionKind) -> Action | str:
    deadline = state.clock() + WAIT_FOR_QUIET
    while True:
        refusal = _safety_refusal(backend, state)
        if refusal:
            return refusal
        with state.lock:
            action = Action("", state.input_sequence, state.pause_sequence, other_events=state.other_events)
            quiet = state.clock() - state.last_user_input >= USER_GRACE
        if quiet and not backend.modifiers_held():
            break
        if state.clock() >= deadline:
            return ("User is actively using the mouse/keyboard right now — did not act. "
                    "Ask them or call wait_for_user.")
        state.sleep(0.2)

    live_app, live_window = backend.front()
    fast_app = live_app
    verified = backend.front_verified()
    if verified != live_app:
        live_app, live_window = verified, "(unknown window)"
    if expect_app and expect_app.strip().casefold() != live_app.strip().casefold():
        return f"Expected '{expect_app}' in front but it is '{live_app}'. Take a screenshot / open_app first."
    refusal = _stale_reason(backend, state, kind, (live_app, live_window))
    if refusal:
        return refusal
    with state.lock:
        pointer_sequence = state.pointer_sequence
    return Action(live_app, action.input_sequence, action.pause_sequence, front=(live_app, live_window),
                  other_events=action.other_events, fast_app=fast_app, pointer_sequence=pointer_sequence)


def background_preflight(backend: Backend, state: State, expect_app: str | None, observed: Front) -> Action | str:
    """Preflight for accessibility text writes into an element the agent observed.

    They use no pointer, keyboard events or focus, so the user being busy elsewhere, or a different
    window being in front, does not block them. Everything else still does: lock, pause, a blind
    input monitor, and secure input (a password may be being typed somewhere).
    """
    refusal = _safety_refusal(backend, state)
    if refusal:
        return refusal
    app, _ = observed
    if expect_app and expect_app.strip().casefold() != app.strip().casefold():
        return f"Expected '{expect_app}' but your refs belong to '{app}'. Call see on the right window first."
    with state.lock:
        return Action(app, state.input_sequence, state.pause_sequence, front=observed,
                      other_events=state.other_events)


def check_background(backend: Backend, state: State, action: Action) -> None:
    """Checked right before each background write. Ignores user input and front changes on purpose."""
    reason = None
    if not backend.input_monitor_alive():
        reason = "the input monitor went down"
    elif backend.locked():
        reason = "the screen locked"
    elif backend.secure_input():
        reason = "a password field got focus"
    with state.lock:
        if state.pause_sequence != action.pause_sequence or state.paused:
            reason = "the user paused you"
    if reason:
        raise Interrupted(reason)


def user_typing_in(state: State, has_keyboard_focus: bool) -> bool:
    """True if the user is probably typing into this very element: it has the keyboard focus
    and the user just typed."""
    with state.lock:
        recent = state.clock() - state.last_user_input < USER_GRACE
    return has_keyboard_focus and recent


def check_observation(backend: Backend, state: State, action: Action, kind: ActionKind) -> None:
    reason = _stale_reason(backend, state, kind, action.front)
    if reason:
        raise Interrupted(reason)


def check(
    backend: Backend, state: State, action: Action, *, verify_front: bool = False, batch: bool = False,
    dispatching: bool = True,
) -> None:
    if verify_front:
        current = backend.front_verified()
        if current != action.app:
            raise Interrupted(f"the front app changed to '{current}'")
    if batch and dispatching and backend.front() != action.front:
        raise Interrupted("the front window changed")
    reason = None
    if action.fast_app:
        current = backend.front()[0]  # in-process and cheap: checked before every single event
        if current != action.fast_app:
            raise Interrupted(f"the front app changed to '{current}'")
    if not backend.input_monitor_alive():
        reason = "the input monitor went down"
    elif backend.locked():
        reason = "the screen locked"
    elif backend.secure_input():
        reason = "a password field got focus"
    with state.lock:
        if state.pause_sequence != action.pause_sequence or state.paused:
            reason = "the user paused you"
        elif state.input_sequence != action.input_sequence:
            reason = "the user used the mouse/keyboard"
        elif batch and state.other_events != action.other_events:
            reason = "another agent used the mouse/keyboard"
    if reason:
        raise Interrupted(reason)
