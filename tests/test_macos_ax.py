"""Exercise the macOS AX adapter through synthetic ApplicationServices objects."""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

ax = pytest.importorskip("cu.backends.macos_ax")
from cu.backends.base import Display


class Node:
    def __init__(self, **attrs: object) -> None:
        self.attrs = attrs

    def add(self, *children: Node) -> None:
        self.attrs["AXChildren"] = list(children)
        for child in children:
            child.attrs["AXParent"] = self


@dataclass
class Value:
    kind: int
    value: object


class ApplicationServices:
    AXUIElementRef = Node
    AXValueRef = Value
    kAXValueCGPointType = 1
    kAXValueCGSizeType = 2
    kAXValueAXErrorType = 5

    def __init__(self) -> None:
        self.apps = {}
        self.requested_pids = []
        self.timeouts = []
        self.mutations = []
        self.clock = 10.0
        self.delay = 0.0
        self.at_point = None

    def AXIsProcessTrusted(self):
        return True

    def AXUIElementCreateApplication(self, pid):
        self.requested_pids.append(pid)
        return self.apps[pid]

    def AXUIElementCreateSystemWide(self):
        return Node()

    def AXUIElementSetMessagingTimeout(self, element, seconds):
        assert isinstance(element, Node)
        self.timeouts.append(seconds)
        return 0

    def AXUIElementCopyMultipleAttributeValues(self, element, keys, options, out):
        assert options == 0 and out is None
        self.clock += self.delay
        return 0, [element.attrs.get(key) for key in keys]

    def AXUIElementCopyAttributeValue(self, element, key, out):
        assert key != "AXFocusedApplication" and out is None
        self.clock += self.delay
        return 0, element.attrs.get(key)

    def AXUIElementCopyActionNames(self, element, out):
        return 0, element.attrs.get("actions", [])

    def AXUIElementCopyElementAtPosition(self, element, x, y, out):
        return 0, self.at_point

    def AXUIElementPerformAction(self, element, action):
        self.mutations.append((element, action))
        return 0

    def AXValueGetType(self, value):
        return value.kind

    def AXValueGetValue(self, value, kind, out):
        return value.kind == kind, value.value


def positioned(role: str, title: str, box: tuple[int, int, int, int], **attrs: object) -> Node:
    return Node(AXRole=role, AXTitle=title, AXPosition=Value(1, box[:2]), AXSize=Value(2, box[2:]), **attrs)


@pytest.fixture
def native(monkeypatch):
    api = ApplicationServices()
    monkeypatch.setattr(ax, "ax", api)
    monkeypatch.setattr(ax, "CFHash", id)
    monkeypatch.setattr(ax, "CFEqual", lambda left, right: left is right)
    monkeypatch.setattr(ax, "time", SimpleNamespace(monotonic=lambda: api.clock))
    return api, ax.MacAccessibility(lambda: 10)


def test_front_pid_walk_prioritizes_controls_and_hides_password_value(native):
    api, adapter = native
    front = positioned("AXWindow", "Front", (0, 0, 200, 100))
    back = positioned("AXWindow", "Back", (200, 0, 200, 100))
    field = positioned("AXTextField", "Sensitive", (5, 5, 30, 20),
                       AXSubrole="AXSecureTextField", AXValue="raw password", AXWindow=front)
    button = positioned("AXButton", "Save", (50, 5, 30, 20), AXWindow=front, actions=["AXPress"])
    front.add(Node(AXRole="AXStaticText", AXTitle="Label"), field, button)
    api.apps[10] = Node(AXFocusedWindow=front, AXWindows=[back, front])
    tree = adapter.tree(1)
    assert tree.truncated and [node.name for node in tree] == ["Save"]
    assert api.requested_pids == [10]
    assert 0 < min(api.timeouts) <= max(api.timeouts) <= 0.25
    field_row = next(node for node in adapter.tree(20) if node.secure)
    assert field_row.name == "" and field_row.value is None
    assert all(node.window == "Front" for node in adapter.tree(20))


def test_total_budget_truncates_slow_tree(native):
    api, adapter = native
    front = positioned("AXWindow", "Front", (0, 0, 200, 100))
    front.add(*(Node(AXRole="AXStaticText", AXTitle=str(n)) for n in range(10)))
    api.apps[10] = Node(AXFocusedWindow=front)
    api.delay = 0.11
    tree = adapter.tree(30)
    assert tree.truncated and len(tree) == 1
    assert all(timeout <= 0.25 for timeout in api.timeouts)
    assert api.timeouts[-1] == pytest.approx(0.08)


def test_live_target_rechecks_owner_modal_and_pointer_hit(native):
    api, adapter = native
    front = positioned("AXWindow", "Front", (0, 0, 200, 100))
    button = positioned("AXButton", "Save", (50, 5, 30, 20), AXWindow=front, actions=["AXPress"])
    front.add(button)
    api.apps[10] = Node(AXFocusedWindow=front)
    target = next(target for target in adapter.tree(10).targets.values() if target.element is button)
    assert adapter.resolve(target, False).actions == {"press"}
    assert adapter.resolve(target, True) is None
    api.at_point = button
    assert adapter.resolve(target, True).bounds == (50, 5, 30, 20)
    adapter.perform(target, "press", lambda: api.mutations.append("guard"))
    assert api.mutations == ["guard", (button, "AXPress")]
    front.attrs["AXSheets"] = [Node(AXRole="AXSheet")]
    assert adapter.resolve(target, False) is None


def test_password_regions_cover_front_app_fields_only(native):
    api, adapter = native
    front = positioned("AXWindow", "Front", (0, 0, 100, 100))
    front.add(positioned("AXTextField", "", (10, 10, 30, 20), AXSubrole="AXSecureTextField"),
              positioned("AXTextField", "name", (10, 40, 30, 20)))
    back = positioned("AXWindow", "Back", (100, 0, 100, 100))
    back.add(positioned("AXTextField", "", (110, 10, 30, 20), AXSubrole="AXSecureTextField"))
    api.apps[10] = Node(AXWindows=[front])  # pid 10 is front
    api.apps[20] = Node(AXWindows=[back])
    # only the front app is scanned; unreadable or background windows are never blacked out
    assert adapter.secure_regions(Display("1", 0, 0, 300, 100, 1, True)) == [(10, 10, 30, 20)]


def test_password_region_scan_keeps_partial_results_and_never_masks_whole_windows(native):
    api, adapter = native
    window = positioned("AXWindow", "", (0, 0, 100, 100))
    window.add(positioned("AXTextField", "", (5, 5, 10, 10), AXSubrole="AXSecureTextField"),
               positioned("AXGroup", "", (0, 50, 100, 50), AXChildren=Value(5, -25204)))
    api.apps[10] = Node(AXWindows=[window])
    assert adapter.secure_regions(Display("1", 0, 0, 100, 100, 1, True)) == [(5, 5, 10, 10)]
