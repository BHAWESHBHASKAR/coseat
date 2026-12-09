"""Observation-scoped accessibility references shared by AX backends."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import replace

from cu.backends.base import AXAction, BackendError, Element, Rect, StaleRefError

MAX_AX_NODES = 300
_INTERACTIVE = frozenset({
    "button", "checkbox", "combobox", "disclosuretriangle", "link", "listbox", "menuitem",
    "menubutton", "popupbutton", "radiobutton", "row", "searchfield",
    "slider", "stepper", "switch", "tab", "tabgroup", "textarea", "textfield", "toggle",
})


def role_name(role: str) -> str:
    return role.casefold().removeprefix("ax").replace(" ", "")


def is_secure(element: Element) -> bool:
    return element.secure or role_name(element.role) in {"securetextfield", "password", "passwordfield"}


def private_element(element: Element) -> Element:
    if is_secure(element):
        return replace(element, name="", value=None, actions=frozenset(), secure=True)
    return element


def interactive(element: Element) -> bool:
    return element.enabled and not is_secure(element) and (
        bool(element.actions) or role_name(element.role) in _INTERACTIVE
    )


def valid_bounds(rect: Rect | None) -> bool:
    return rect is not None and rect[2] > 0 and rect[3] > 0 and all(map(math.isfinite, rect))


def matches(element: Element, query: str, role: str | None = None) -> bool:
    if role is not None and role_name(role) != role_name(element.role):
        return False
    return query.casefold() in f"{element.name} {element.value if element.value is not None else ''}".casefold()


class AXTree(list[Element]):
    def __init__(
        self, nodes: Iterable[Element] = (), *, truncated: bool = False,
        targets: dict[str, object] | None = None, observation_id: int | None = None,
    ) -> None:
        super().__init__(nodes)
        self.truncated = truncated
        self.targets = {} if targets is None else targets
        self.observation_id = observation_id


class ObservedAccessibility:
    def __init__(self) -> None:
        self._ax_observation = 0
        self._ax_next_ref = 0
        self._ax_refs: dict[str, tuple[Element, object]] = {}

    def ax_forget(self) -> None:
        self._ax_refs.clear()

    def ax_snapshot(self, max_nodes: int = MAX_AX_NODES, *, window: str | None = None) -> AXTree:
        """Read current state without replacing the agent's observation or its refs.
        window: read that window of the front app instead of the front window (for background writes)."""
        limit = max(1, min(max_nodes, MAX_AX_NODES))
        tree = self._ax_read(limit) if window is None else self._ax_read_window(limit, window)
        return AXTree(sorted(map(private_element, tree), key=lambda e: not interactive(e)),
                      truncated=tree.truncated, targets=tree.targets)

    def ax_tree(self, window: str | None = None, max_nodes: int = MAX_AX_NODES) -> AXTree:
        """The front window, or the front app's window titled window (it need not be in front)."""
        self.ax_forget()
        tree = self.ax_snapshot(max_nodes, window=window)
        self._ax_observation += 1
        nodes = []
        for element in tree:
            self._ax_next_ref += 1
            ref = f"e{self._ax_next_ref}"
            self._ax_refs[ref] = (element, tree.targets[element.id])
            nodes.append(replace(element, id=ref))
        return AXTree(nodes, truncated=tree.truncated, observation_id=self._ax_observation)

    def ax_find(self, query: str, role: str | None = None, limit: int = 20) -> list[Element]:
        return [node for node in self.ax_tree() if matches(node, query, role)][:max(0, limit)]

    def ax_source_id(self, element_id: str) -> str:
        return self._reference(element_id)[0].id

    def ax_resolve(self, element_id: str, *, pointer: bool = False, background: bool = False) -> Element:
        element, _ = self._resolve(element_id, pointer=pointer, background=background)
        return element

    def ax_perform(
        self, element_id: str, action: AXAction, *, before_dispatch: Callable[[], None] | None = None,
        background: bool = False,
    ) -> None:
        """background=True: the element may be in a window that is no longer in front; it must still
        exist in the same window, unchanged, and not be covered by a sheet."""
        if not self._ax_available():
            raise BackendError("accessibility unavailable")
        element, target = self._resolve(element_id, background=background)
        if not element.enabled or is_secure(element):
            raise BackendError("Element is disabled or secure")
        self._ax_send(target, action, before_dispatch)

    def _reference(self, element_id: str) -> tuple[Element, object]:
        try:
            return self._ax_refs[element_id]
        except KeyError:
            raise StaleRefError(element_id) from None

    def _resolve(self, ref: str, *, pointer: bool = False, background: bool = False) -> tuple[Element, object]:
        original, target = self._reference(ref)
        live = self._ax_live_background(target) if background else self._ax_live(target, pointer)
        if live is not None:
            live = private_element(live)
            same = (live.role, live.name, live.window, live.secure) == (
                original.role, original.name, original.window, original.secure)
            # a background window may have been moved, so its bounds are not part of its identity
            if same and (background or live.bounds == original.bounds):
                return live, target
        raise StaleRefError(ref)

    def _ax_read(self, max_nodes: int) -> AXTree:
        raise BackendError("accessibility unavailable")

    def _ax_read_window(self, max_nodes: int, title: str) -> AXTree:
        raise BackendError("reading a background window is not supported here")

    def _ax_available(self) -> bool:
        return False

    def _ax_live(self, target: object, pointer: bool) -> Element | None:
        raise BackendError("accessibility unavailable")

    def _ax_live_background(self, target: object) -> Element | None:
        raise BackendError("background delivery unavailable")

    def _ax_send(self, target: object, action: AXAction, before_dispatch: Callable[[], None] | None) -> None:
        raise BackendError("accessibility unavailable")
