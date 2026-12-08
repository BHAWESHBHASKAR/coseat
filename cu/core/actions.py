"""Shared guarded pointer and keyboard dispatch."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack

from cu.backends.base import Backend, Button, normalize_combo
from cu.core.guard import Interrupted
from cu.core.state import State

MODIFIER_ORDER = ("cmd", "ctrl", "alt", "shift", "fn")
FRONT_CHECK_EVERY = 16
Permit = Callable[[bool], None]


def click_at(
    backend: Backend, state: State, point: tuple[float, float], button: Button, count: int,
    permit: Permit, recheck_target: Callable[[], None] | None = None,
) -> None:
    permit(False)
    backend.mouse("move", *point)
    state.sleep(0.05)
    for index in range(1, count + 1):
        if recheck_target is not None:
            recheck_target()
        permit(False)
        backend.mouse("down", *point, button, index)
        try:
            permit(False)
        finally:
            # Release a button we already pressed even when the check interrupts the action.
            backend.mouse("up", *point, button, index)
        state.sleep(0.06)


def scroll_at(
    backend: Backend, point: tuple[float, float], direction: str, amount: int, permit: Permit,
    recheck_target: Callable[[], None] | None = None,
) -> None:
    dy = {"up": amount, "down": -amount}.get(direction, 0)
    dx = {"left": amount, "right": -amount}.get(direction, 0)
    permit(False)
    backend.mouse("move", *point)
    if recheck_target is not None:
        recheck_target()
    permit(False)
    backend.scroll(*point, dx, dy)


def key_combo(combo: str) -> tuple[frozenset[str], str]:
    trimmed = combo.strip()
    if trimmed == "+" or trimmed.endswith("++"):
        mods, _ = normalize_combo(trimmed[:-1] + "space")
        return mods, "+"
    mods, name = normalize_combo(combo)
    if len(name) == 1 and not name.isprintable():
        raise KeyError(name)
    return mods, name


def press_key(backend: Backend, mods: frozenset[str], name: str, permit: Permit) -> None:
    pressed: set[str] = set()

    def release(mod: str) -> None:
        pressed.remove(mod)
        try:
            permit(False)
        finally:
            backend.key(mod, False, frozenset(pressed))

    with ExitStack() as releases:
        for mod in MODIFIER_ORDER:
            if mod in mods:
                permit(False)
                pressed.add(mod)
                backend.key(mod, True, frozenset(pressed))
                releases.callback(release, mod)
        permit(False)
        backend.key(name, True, mods)
        try:
            permit(False)
        finally:
            backend.key(name, False, mods)


def type_text(backend: Backend, state: State, text: str, permit: Permit) -> None:
    typed = 0
    try:
        for index, char in enumerate(text):
            permit(index % FRONT_CHECK_EVERY == 0)
            backend.type_char(char)
            typed += 1
            state.sleep(0.008)
    except Interrupted as exc:
        exc.progress = f"Typed {typed} of {len(text)} characters"
        raise
