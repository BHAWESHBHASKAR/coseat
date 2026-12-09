"""macOS front-window accessibility and password-region discovery."""
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import Quartz as q
from CoreFoundation import CFEqual, CFHash
from Foundation import NSArray, NSNull

from cu.backends.ax import AXTree, MAX_AX_NODES, interactive, valid_bounds
from cu.backends.base import AXAction, AXActionName, BackendError, Display, Element, Rect

try:
    import ApplicationServices as ax
except ImportError:
    ax = None

TIMEOUT = 0.25
BUDGET = 0.30
_GEOMETRY = ("AXPosition", "AXSize")
_IDENTITY = ("AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXHelp", *_GEOMETRY)
_TREE_ATTRS = (*_IDENTITY, "AXValue", "AXEnabled", "AXFocused", "AXChildren", "AXHidden")
_REDACTION_ATTRS = ("AXRole", "AXSubrole", *_GEOMETRY, "AXChildren", "AXHidden")
_REQUIRED = frozenset({"AXRole", "AXSubrole", "AXChildren"})  # must not be silently dropped
_NO_VALUE = {-25205, -25206, -25212}  # attribute unsupported, action unsupported, no value
_ACTIONS: dict[str, AXActionName] = {"AXPress": "press", "AXShowMenu": "show_menu"}
_SET_ATTRIBUTES = {"focus": "AXFocused", "select": "AXSelected", "set_value": "AXValue",
                   "insert": "AXSelectedText"}  # replaces the (empty) selection: types at the caret


class _AXReadError(BackendError):
    pass


class _Deadline(_AXReadError):
    pass


def _request(deadline: float, element: object, fn: Callable[..., tuple[int, Any]], *args: object) -> Any:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _Deadline("accessibility time budget exhausted")
    status = ax.AXUIElementSetMessagingTimeout(element, min(TIMEOUT, remaining))
    if status:
        raise _AXReadError(f"Accessibility timeout setup failed ({status})")
    status, value = fn(element, *args, None)
    if status in _NO_VALUE:
        return None
    if status:
        raise _AXReadError(f"Accessibility read failed ({status})")
    if time.monotonic() >= deadline:
        raise _Deadline("accessibility time budget exhausted")
    return value


def _attribute(deadline: float, element: object, key: str) -> object:
    return _request(deadline, element, ax.AXUIElementCopyAttributeValue, key)


def _attributes(deadline: float, element: object, keys: tuple[str, ...]) -> dict[str, Any]:
    values = _request(deadline, element, ax.AXUIElementCopyMultipleAttributeValues, keys, 0)
    if values is None or len(values) != len(keys):
        raise _AXReadError("Accessibility returned incomplete attributes")
    attrs = {}
    for key, value in zip(keys, values):
        if value is None or isinstance(value, NSNull):
            continue
        if isinstance(value, ax.AXValueRef) and ax.AXValueGetType(value) == ax.kAXValueAXErrorType:
            ok, status = ax.AXValueGetValue(value, ax.kAXValueAXErrorType, None)
            if key in _REQUIRED and (not ok or status not in _NO_VALUE):
                raise _AXReadError(f"Accessibility attribute {key} failed ({status})")
            continue  # an optional attribute some apps fail to serve (e.g. AXDescription -25200)
        attrs[key] = value
    return attrs


def _elements(value: object) -> list[Any]:
    if not isinstance(value, (list, tuple, NSArray)):
        return []
    return [item for item in value[:MAX_AX_NODES + 1] if isinstance(item, ax.AXUIElementRef)]


def _pair(value: object, kind: int) -> tuple[float, float] | None:
    if not isinstance(value, ax.AXValueRef) or ax.AXValueGetType(value) != kind:
        return None
    ok, pair = ax.AXValueGetValue(value, kind, None)
    return tuple(map(float, pair)) if ok else None


def _bounds(attrs: dict[str, Any]) -> Rect | None:
    origin = _pair(attrs.get("AXPosition"), ax.kAXValueCGPointType)
    size = _pair(attrs.get("AXSize"), ax.kAXValueCGSizeType)
    rect = (*origin, *size) if origin and size else None
    return rect if valid_bounds(rect) else None


def _secure(attrs: dict[str, Any]) -> bool:
    return attrs.get("AXSubrole") == "AXSecureTextField" or attrs.get("AXRole") == "AXSecureTextField"


def _element(identity: str, attrs: dict[str, Any], window: str | None) -> Element:
    secure = _secure(attrs)
    names = (attrs.get(key) for key in ("AXTitle", "AXDescription", "AXHelp"))
    name = "" if secure else next((str(v) for v in names if isinstance(v, str) and v.strip()), "")
    value = attrs.get("AXValue")
    if secure or not isinstance(value, (str, int, float, bool)):
        value = None
    role = attrs.get("AXRole")
    return Element(identity, str(role) if isinstance(role, str) else "AXUnknown", name, value,
                   _bounds(attrs), bool(attrs.get("AXEnabled", True)), bool(attrs.get("AXFocused", False)),
                   window, secure=secure)


def _overlaps(a: Rect, b: Rect) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


@dataclass(frozen=True)
class NativeTarget:
    pid: int
    window: object
    element: object


class MacAccessibility:
    def __init__(self, front_pid: Callable[[], int | None]) -> None:
        self._front_pid = front_pid

    def available(self) -> bool:
        return ax is not None and bool(ax.AXIsProcessTrusted())

    def _require(self) -> None:
        if not self.available():
            raise BackendError("accessibility unavailable")

    def _front(self, deadline: float, pid: int) -> object:
        app = ax.AXUIElementCreateApplication(pid)
        window = _attribute(deadline, app, "AXFocusedWindow")
        if window is None:
            window = _attribute(deadline, app, "AXMainWindow")
        return window

    def focused_secure(self) -> bool:
        if not self.available() or (pid := self._front_pid()) is None:
            return False
        deadline = time.monotonic() + 0.05
        try:
            focused = _attribute(deadline, ax.AXUIElementCreateApplication(pid), "AXFocusedUIElement")
            return focused is not None and _secure(_attributes(deadline, focused, ("AXRole", "AXSubrole")))
        except _AXReadError:
            return True

    def _window_titled(self, deadline: float, pid: int, title: str) -> object:
        windows = _elements(_attribute(deadline, ax.AXUIElementCreateApplication(pid), "AXWindows"))
        named = [(w, _attribute(deadline, w, "AXTitle")) for w in windows]
        found = [w for w, t in named if t == title] or [
            w for w, t in named if isinstance(t, str) and title.casefold() in t.casefold()]
        if len(found) != 1:
            titles = [t for _, t in named if isinstance(t, str) and t]
            raise BackendError(f"{'No' if not found else 'More than one'} window of the front app matches "
                               f"{title!r}. Its windows: {titles[:10]}")
        return found[0]

    def tree(self, max_nodes: int, window_title: str | None = None) -> AXTree:
        """The front window, or the front app's window titled window_title (in front or not)."""
        self._require()
        deadline = time.monotonic() + BUDGET
        pid = self._front_pid()
        if pid is None:
            return AXTree()
        try:
            window = self._window_titled(deadline, pid, window_title) if window_title else self._front(deadline, pid)
        except _AXReadError:
            return AXTree(truncated=True)
        if window is None:
            return AXTree()

        pending = deque([window])
        seen: dict[str, object] = {}
        targets: dict[str, object] = {}
        nodes: list[Element] = []
        title = None
        truncated = False
        while pending and len(seen) < MAX_AX_NODES:
            handle = pending.popleft()
            identity = f"{pid}:{CFHash(handle)}"
            if identity in seen:
                if CFEqual(seen[identity], handle):
                    continue
                # A hash collision must not be used as a target or as evidence in a diff.
                truncated = True
                targets.pop(identity, None)
                continue
            seen[identity] = handle
            try:
                attrs = _attributes(deadline, handle, _TREE_ATTRS)
            except _Deadline:
                truncated = True
                break
            except _AXReadError:
                truncated = True
                if len(seen) == 1:
                    break
                continue
            if len(seen) == 1 and isinstance(attrs.get("AXTitle"), str):
                title = str(attrs["AXTitle"])
            if attrs.get("AXHidden"):
                continue
            element = _element(identity, attrs, title)
            nodes.append(element)
            targets[identity] = NativeTarget(pid, window, handle)
            children = _elements(attrs.get("AXChildren"))
            room = MAX_AX_NODES - len(seen) - len(pending)
            truncated |= len(children) > room
            if interactive(element):
                pending.extendleft(reversed(children[:room]))
            else:
                pending.extend(children[:room])
        if self._front_pid() != pid:
            return AXTree(truncated=True)
        ordered = sorted((node for node in nodes if node.id in targets), key=lambda e: not interactive(e))
        return AXTree(ordered[:max_nodes], truncated=truncated or bool(pending) or len(ordered) > max_nodes,
                      targets={node.id: targets[node.id] for node in ordered[:max_nodes]})

    def _at_center(self, deadline: float, handle: object, bounds: Rect | None) -> bool:
        if bounds is None:
            return False
        x, y, width, height = bounds
        hit = _request(deadline, ax.AXUIElementCreateSystemWide(), ax.AXUIElementCopyElementAtPosition,
                       x + width / 2, y + height / 2)
        for _ in range(8):
            if hit is None:
                return False
            if CFEqual(hit, handle):
                return True
            hit = _attribute(deadline, hit, "AXParent")
        return False

    def resolve(self, target: NativeTarget, pointer: bool) -> Element | None:
        if not self.available() or self._front_pid() != target.pid:
            return None
        deadline = time.monotonic() + BUDGET
        try:
            front = self._front(deadline, target.pid)
            if front is None or not CFEqual(front, target.window):
                return None
            window_attrs = _attributes(deadline, front, ("AXTitle", "AXSheets"))
            attrs = _attributes(deadline, target.element,
                                (*_IDENTITY, "AXEnabled", "AXFocused", "AXWindow", "AXHidden"))
            if attrs.get("AXHidden"):
                return None
            if not CFEqual(front, target.element):
                owner = attrs.get("AXWindow")
                if owner is None:
                    if not self._descends_from(deadline, target.element, [front]):
                        return None
                elif not isinstance(owner, ax.AXUIElementRef) or not CFEqual(owner, front):
                    return None
            sheets = _elements(window_attrs.get("AXSheets"))
            if sheets and not self._descends_from(deadline, target.element, sheets):
                return None
            title = window_attrs.get("AXTitle")
            element = _element("", attrs, str(title) if isinstance(title, str) else None)
            if pointer and not self._at_center(deadline, target.element, element.bounds):
                return None
            actions = () if pointer else (
                _request(deadline, target.element, ax.AXUIElementCopyActionNames) or ()
            )
            return replace(element, actions=frozenset(_ACTIONS[a] for a in actions if a in _ACTIONS))
        except _AXReadError:
            return None

    def resolve_background(self, target: NativeTarget) -> Element | None:
        """Live element in a window that need not be in front: same app, same window, not hidden,
        not under a sheet. Used only for accessibility text writes, which need no focus."""
        if not self.available():
            return None
        deadline = time.monotonic() + BUDGET
        try:
            app = ax.AXUIElementCreateApplication(target.pid)
            windows = _elements(_attribute(deadline, app, "AXWindows"))
            if not any(CFEqual(window, target.window) for window in windows):
                return None
            window_attrs = _attributes(deadline, target.window, ("AXTitle", "AXSheets"))
            attrs = _attributes(deadline, target.element,
                                (*_IDENTITY, "AXEnabled", "AXFocused", "AXWindow", "AXHidden", "AXValue"))
            if attrs.get("AXHidden"):
                return None
            owner = attrs.get("AXWindow")
            if owner is None:
                if not self._descends_from(deadline, target.element, [target.window]):
                    return None
            elif not isinstance(owner, ax.AXUIElementRef) or not CFEqual(owner, target.window):
                return None
            sheets = _elements(window_attrs.get("AXSheets"))
            if sheets and not self._descends_from(deadline, target.element, sheets):
                return None
            title = window_attrs.get("AXTitle")
            element = _element("", attrs, str(title) if isinstance(title, str) else None)
            # AXFocused is per window; what matters is whether keystrokes go here right now
            focused = self._front_pid() == target.pid and CFEqual(
                _attribute(deadline, app, "AXFocusedUIElement"), target.element)
            return replace(element, focused=bool(focused))
        except _AXReadError:
            return None

    def _descends_from(self, deadline: float, handle: object, roots: list) -> bool:
        for _ in range(16):
            if handle is None:
                break
            if any(CFEqual(handle, root) for root in roots):
                return True
            handle = _attribute(deadline, handle, "AXParent")
        return False

    def perform(
        self, target: NativeTarget, action: AXAction, before_dispatch: Callable[[], None] | None,
    ) -> None:
        name, value = action if isinstance(action, tuple) else (action, True)
        if action in ("set_value", "insert"):
            raise BackendError(f"{action} requires a text value")
        handle = target.element
        status = ax.AXUIElementSetMessagingTimeout(handle, TIMEOUT)
        if not status:
            if before_dispatch is not None:
                before_dispatch()
            if name in _SET_ATTRIBUTES:
                status = ax.AXUIElementSetAttributeValue(handle, _SET_ATTRIBUTES[name], value)
            else:
                native = next((key for key, mapped in _ACTIONS.items() if mapped == name), None)
                if native is None:
                    raise BackendError(f"Unknown AX action {name!r}")
                status = ax.AXUIElementPerformAction(handle, native)
        if status:
            raise BackendError(f"Accessibility action {name} did not confirm delivery ({status})")

    def _window_regions(self, deadline: float, root: object, regions: list[Rect]) -> None:
        """Append password-field bounds under root. Stops quietly at the node or time budget."""
        pending = deque([root])
        seen: set[int] = set()
        while pending and len(seen) < MAX_AX_NODES:
            handle = pending.popleft()
            identity = CFHash(handle)
            if identity in seen:
                continue
            seen.add(identity)
            try:
                attrs = _attributes(deadline, handle, _REDACTION_ATTRS)
            except _AXReadError:
                return
            if attrs.get("AXHidden"):
                continue
            if _secure(attrs):
                bounds = _bounds(attrs)
                if bounds is not None:
                    regions.append(bounds)
                continue
            pending.extend(_elements(attrs.get("AXChildren")))

    def secure_regions(self, display: Display) -> list[Rect]:
        """Bounds of password fields in the front app's windows on this display.

        Only the front app is scanned: it is where a password can be typed or revealed, and
        scanning every app costs hundreds of ms. Windows AX cannot read are NOT masked (that
        blacked out the Dock's full-screen window and every browser); typing protection comes
        from secure_input(), which refuses all input while a password field has focus.
        """
        self._require()
        deadline = time.monotonic() + BUDGET
        area = (display.x, display.y, display.width, display.height)
        regions: list[Rect] = []
        pid = self._front_pid()
        if pid is None:
            return regions
        try:
            app = ax.AXUIElementCreateApplication(pid)
            roots = _elements(_attribute(deadline, app, "AXWindows"))
        except _AXReadError:
            return regions
        for root in roots:
            try:
                rect = _bounds(_attributes(deadline, root, _GEOMETRY))
            except _AXReadError:
                continue
            if rect is not None and _overlaps(area, rect):
                self._window_regions(deadline, root, regions)
        return regions
