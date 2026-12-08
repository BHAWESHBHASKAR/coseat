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
_NO_VALUE = {-25205, -25206, -25212}  # attribute unsupported, action unsupported, no value
_ACTIONS: dict[str, AXActionName] = {"AXPress": "press", "AXShowMenu": "show_menu"}
_SET_ATTRIBUTES = {"focus": "AXFocused", "select": "AXSelected", "set_value": "AXValue"}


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
            if not ok or status not in _NO_VALUE:
                raise _AXReadError(f"Accessibility attribute {key} failed ({status})")
            continue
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

    def tree(self, max_nodes: int) -> AXTree:
        self._require()
        deadline = time.monotonic() + BUDGET
        pid = self._front_pid()
        if pid is None:
            return AXTree()
        try:
            window = self._front(deadline, pid)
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
        if action == "set_value":
            raise BackendError("set_value requires a text value")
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

    def _window_regions(self, deadline: float, root: object) -> list[Rect]:
        pending = deque([root])
        seen: set[int] = set()
        regions = []
        while pending:
            handle = pending.popleft()
            identity = CFHash(handle)
            if identity in seen or len(seen) >= MAX_AX_NODES:
                # A duplicate may be a cycle or a hash collision. Cover the owning window.
                raise _AXReadError("Password-region scan was incomplete")
            seen.add(identity)
            attrs = _attributes(deadline, handle, _REDACTION_ATTRS)
            if not isinstance(attrs.get("AXRole"), str):
                raise _AXReadError("Accessibility role unavailable")
            if attrs.get("AXHidden"):
                continue
            if _secure(attrs):
                bounds = _bounds(attrs)
                if bounds is None:
                    raise _AXReadError("Password field bounds unavailable")
                regions.append(bounds)
            children = _elements(attrs.get("AXChildren"))
            if len(children) + len(pending) + len(seen) > MAX_AX_NODES:
                raise _AXReadError("Password-region scan exceeded its node budget")
            pending.extend(children)
        return regions

    def secure_regions(self, display: Display) -> list[Rect]:
        self._require()
        deadline = time.monotonic() + BUDGET
        area = (display.x, display.y, display.width, display.height)
        windows = q.CGWindowListCopyWindowInfo(
            q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID,
        )
        if windows is None:
            return [area]
        visible: dict[int, list[Rect]] = {}
        front_pid = self._front_pid()
        for info in windows:
            pid = int(info["kCGWindowOwnerPID"])
            if info["kCGWindowLayer"] < 0 and pid != front_pid:
                continue
            bounds = info["kCGWindowBounds"]
            rect = tuple(float(bounds[key]) for key in ("X", "Y", "Width", "Height"))
            if info.get("kCGWindowAlpha", 1) > 0 and valid_bounds(rect) and _overlaps(area, rect):
                visible.setdefault(pid, []).append(rect)
        regions: list[Rect] = []
        for pid, rectangles in visible.items():
            remaining = rectangles.copy()
            try:
                app = ax.AXUIElementCreateApplication(pid)
                roots = _elements(_attribute(deadline, app, "AXWindows"))
                for root in roots:
                    rect = _bounds(_attributes(deadline, root, _GEOMETRY))
                    if rect not in remaining:
                        continue
                    regions.extend(self._window_regions(deadline, root))
                    if rectangles.count(rect) == 1:
                        remaining.remove(rect)
            except _AXReadError:
                pass
            regions.extend(remaining)
        return regions
