"""Accessibility and batched dispatch against an in-memory desktop."""
from __future__ import annotations

import io
import json
from dataclasses import replace

import pytest
from PIL import Image

from cu.backends.base import AXActionName, BackendError, Display, Element, StaleRefError
from cu.backends.fake import FakeBackend
from cu.core.state import State
from cu.server import ComputerTools


def element(
    id_: str, name: str, *, role: str = "AXButton", actions: tuple[AXActionName, ...] = ("press",),
    value: str | None = None, focused: bool = False, secure: bool = False,
) -> Element:
    return Element(id_, role, name, value, (20, 30, 40, 20), True, focused, "Untitled",
                   frozenset(actions), secure)


@pytest.fixture
def desktop() -> tuple[ComputerTools, FakeBackend]:
    backend = FakeBackend()
    now = [100.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    state = State(clock=lambda: now[0], sleep=sleep)
    backend.start(state.on_input)
    return ComputerTools(backend, state), backend


def ref_from(tools: ComputerTools, name: str) -> str:
    [tree] = tools.see(mode="tree")
    return next(line.split()[0] for line in tree.splitlines() if line.startswith("e") and f'"{name}"' in line)


def act(tools: ComputerTools, *steps: dict) -> dict:
    raw = tools.act(list(steps), expect_app="TextEdit")
    assert "Since last step" in raw
    return json.loads(raw.splitlines()[0])


def pixels(output) -> Image.Image:
    return Image.open(io.BytesIO(output.data))


def test_observation_ids_refs_and_live_rechecks(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("save", "Save")]
    first = ref_from(tools, "Save")
    result = act(tools, {"do": "click", "ref": first})
    assert result["steps"][0] == {"step": 1, "do": "click", "channel": "ax", "status": "delivered"}
    assert backend.events == [("ax", "save", "press")]
    second = ref_from(tools, "Save")
    assert second != first
    with pytest.raises(StaleRefError, match="stale ref"):
        backend.ax_perform(first, "press")
    backend.ax_elements[0] = replace(backend.ax_elements[0], bounds=(60, 30, 40, 20))
    assert act(tools, {"do": "press", "ref": second})["steps"][0]["code"] == "stale_ref"
    assert backend.events == [("ax", "save", "press")]


def test_ref_invalidated_even_when_user_input_leaves_tree_unchanged(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("save", "Save")]
    ref = ref_from(tools, "Save")
    backend.simulate_user_input("key")
    assert act(tools, {"do": "click", "ref": ref})["steps"][0]["code"] == "stale_ref"
    assert backend.events == []


def test_front_window_only_and_search_prioritizes_interactive_elements(desktop):
    tools, backend = desktop
    backend.ax_elements = [
        element("label", "Caption", role="AXStaticText", actions=()),
        element("other", "Other window"),
        element("save", "Save"),
    ]
    backend.ax_elements[1] = replace(backend.ax_elements[1], window="Background")
    [result] = tools.see(mode="tree", max_nodes=1)
    assert "Save" in result and "truncated" in result and "Caption" not in result and "Other window" not in result
    [filtered] = tools.see(mode="tree", max_nodes=1, find="Caption")
    assert "Caption" in filtered and "Save" not in filtered
    found = backend.ax_find("sav", role="button")
    assert [node.name for node in found] == ["Save"]
    assert backend.ax_find("sav", role="AXStaticText") == []
    assert [e.name for e in backend.ax_tree(window="Background")] == ["Other window"]
    with pytest.raises(BackendError, match="No window"):
        backend.ax_tree(window="Missing")


def test_see_auto_falls_back_to_image_and_tree_counts_as_looking(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("one", "One"), element("two", "Two")]
    assert len(tools.see()) == 2
    backend.ax_elements.append(element("three", "Three"))
    [tree] = tools.see(find="three")
    assert '"Three"' in tree and '"One"' not in tree
    assert len(backend.captures) == 1
    backend.front_window = ("TextEdit", "Next")
    tools.see(mode="tree")
    assert act(tools, {"do": "key", "keys": ["shift", "tab"]})["steps"][0]["status"] == "delivered"


def test_optional_ax_contract_falls_back_to_image(desktop):
    tools, backend = desktop
    backend.accessibility = False
    assert not backend.capabilities().accessibility
    with pytest.raises(BackendError, match="^accessibility unavailable$"):
        backend.ax_tree()
    with pytest.raises(BackendError, match="^accessibility unavailable$"):
        backend.ax_perform("e1", "press")
    image, report = tools.see()
    assert pixels(image).size == (1024, 768)
    assert "accessibility unavailable" in report


def test_batch_stops_at_failure_and_diffs_added_removed_changed(desktop):
    tools, backend = desktop
    delete = element("delete", "Delete")
    field = element("field", "Title", role="AXTextField", value="old", actions=("set_value",))
    backend.ax_elements = [delete, field, element("unchanged", "Unchanged")]
    [tree] = tools.see(mode="tree")
    refs = {line.split('"')[1]: line.split()[0] for line in tree.splitlines() if line.startswith("e")}

    def change(event):
        if event[1] == "field":
            backend.ax_elements.remove(delete)
            backend.ax_elements.append(element("new", "Replaced"))

    backend.on_event = change
    result = act(tools,
                 {"do": "set_value", "ref": refs["Title"], "text": "new"},
                 {"do": "press", "ref": refs["Delete"]},
                 {"do": "type", "text": "should not send"})
    assert result["completed"] == 1 and result["requested"] == 3
    assert [step["status"] for step in result["steps"]] == ["verified", "failed"]
    assert result["steps"][1]["code"] == "stale_ref"
    assert [entry["name"] for entry in result["diff"]["added"]] == ["Replaced"]
    assert [entry["name"] for entry in result["diff"]["removed"]] == ["Delete"]
    change_row, = result["diff"]["changed"]
    assert (change_row["before"]["value"], change_row["after"]["value"]) == ("old", "new")
    assert backend.events == [("ax", "field", ("set_value", "new"))]


@pytest.mark.parametrize(("attribute", "value", "reason"), [
    ("monitor_alive", False, "Input monitor"), ("secure", True, "Secure input"),
    ("screen_locked", True, "locked"),
])
def test_batch_refuses_before_ax_dispatch(desktop, attribute, value, reason):
    tools, backend = desktop
    backend.ax_elements = [element("save", "Save")]
    ref = ref_from(tools, "Save")
    setattr(backend, attribute, value)
    step, = act(tools, {"do": "press", "ref": ref})["steps"]
    assert step["code"] == "guard_refused" and reason in step["detail"]
    assert backend.events == []


def test_user_interrupts_mid_batch_and_mid_typing(desktop):
    tools, backend = desktop
    tools.see(mode="tree")

    def change(event):
        if event == ("text", "i"):
            backend.simulate_user_input("click", (1, 2))

    backend.on_event = change
    result = act(tools, {"do": "key", "keys": "tab"}, {"do": "type", "text": "hi!"}, {"do": "key", "keys": "return"})
    assert [step["status"] for step in result["steps"]] == ["delivered", "interrupted"]
    assert "Typed 2 of 3" in result["steps"][1]["progress"]
    assert backend.events[-2:] == [("text", "h"), ("text", "i")]


def test_press_rechecks_guard_after_native_resolution(desktop, monkeypatch):
    tools, backend = desktop
    backend.ax_elements = [element("save", "Save")]
    ref = ref_from(tools, "Save")
    original = backend._ax_live

    def resolve(target, pointer):
        backend.monitor_alive = False
        return original(target, pointer)

    monkeypatch.setattr(backend, "_ax_live", resolve)
    step, = act(tools, {"do": "press", "ref": ref})["steps"]
    assert step["status"] == "interrupted" and "monitor" in step["detail"]
    assert backend.events == []


def test_ref_fallback_validates_occlusion_then_clicks_at_center(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("link", "Link", role="AXLink", actions=())]
    ref = ref_from(tools, "Link")
    backend.ax_occluded.add("link")
    assert act(tools, {"do": "click", "ref": ref})["steps"][0]["code"] == "stale_ref"
    assert backend.events == []
    backend.ax_occluded.clear()
    step, = act(tools, {"do": "click", "ref": ref})["steps"]
    assert step["channel"] == "pointer"
    assert backend.events == [("mouse", kind, 40, 40, "left", 1) for kind in ("move", "down", "up")] + [
        ("mouse", "move", 100.0, 100.0, "left", 1)]  # pointer handed back to the user


def test_pointer_fallback_aborts_after_move_if_user_acts(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("link", "Link", role="AXLink", actions=())]
    ref = ref_from(tools, "Link")
    backend.on_event = lambda _: backend.simulate_user_input("key")
    step, = act(tools, {"do": "click", "ref": ref})["steps"]
    assert step["status"] == "interrupted"
    # a keypress does not move the user's pointer, so it is handed back
    assert backend.events == [("mouse", "move", 40, 40, "left", 1), ("mouse", "move", 100.0, 100.0, "left", 1)]


def test_pointer_is_not_handed_back_when_the_user_moved_the_mouse(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("link", "Link", role="AXLink", actions=())]
    ref = ref_from(tools, "Link")
    backend.on_event = lambda _: backend.simulate_user_input("move")
    step, = act(tools, {"do": "click", "ref": ref})["steps"]
    assert step["status"] == "interrupted"
    assert backend.events == [("mouse", "move", 40, 40, "left", 1)]


def test_conditions_observe_text_gone_focus_and_settle(desktop):
    tools, backend = desktop
    field = element("field", "Title", role="AXTextField", actions=())
    backend.ax_elements = [element("send", "Send"), field]
    ref = ref_from(tools, "Send")

    def change(event):
        if event == ("key", "tab", True, frozenset()):
            backend.ax_elements[1] = replace(field, focused=True)
        elif event == ("ax", "send", "press"):
            backend.ax_elements = [element("receipt", "Sent!")]

    backend.on_event = change
    result = act(tools,
                 {"do": "key", "keys": "tab"},
                 {"do": "press", "ref": ref, "until": {"gone": ref}},
                 {"do": "wait", "until": {"text": "Sent!"}},
                 {"do": "wait"})
    assert [step["status"] for step in result["steps"]] == ["verified"] * 4
    assert len(backend.captures) == 2


def test_truncated_tree_does_not_prove_disappearance(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("send", "Send")]
    ref = ref_from(tools, "Send")

    def change(_):
        backend.ax_elements.clear()
        backend.ax_truncated = True

    backend.on_event = change
    result = act(tools, {"do": "press", "ref": ref, "until": {"gone": ref, "timeout_ms": 0}},
                 {"do": "key", "keys": "return"})
    step, = result["steps"]
    assert step["status"] == "failed" and step["code"] == "condition_timeout"
    assert result["diff"]["truncated"] and not result["diff"]["removed"]


def test_redaction_in_screenshot_cached_zoom_and_see(desktop):
    tools, backend = desktop
    backend.display_list = [Display("main", -50, -20, 200, 100, 2, True)]
    backend.images["main"] = Image.new("RGB", (400, 200), "white")
    backend.password_regions["main"] = [(-40.25, -10, 20.5, 15)]
    backend.pointer_position = (-37, -7)  # overlapping pointer marker is masked too
    shot, _ = tools.screenshot()
    assert pixels(shot).getpixel((11, 11)) == (0, 0, 0)
    assert pixels(shot).getpixel((50, 50)) == (255, 255, 255)
    assert tools.state.frame.full.getpixel((22, 22)) == (0, 0, 0)
    assert backend.images["main"].getpixel((22, 22)) == (255, 255, 255)
    backend.password_regions["main"].clear()
    zoom, _ = tools.zoom(9, 9, 25, 19)
    assert pixels(zoom).getpixel((4, 4)) == (0, 0, 0)
    assert backend.captures == ["main"]
    backend.password_regions["main"] = [(-40, -10, 20, 15)]
    seen, _ = tools.see(mode="image")
    assert pixels(seen).getpixel((11, 11)) == (0, 0, 0)


def test_secure_ax_fields_do_not_expose_names_or_values_in_tree_find_or_diff(desktop):
    tools, backend = desktop
    backend.ax_elements = [element("pwd", "Secret label", role="AXSecureTextField", value="Secret value")]
    [tree] = tools.see(mode="tree")
    assert "[secure]" in tree and "Secret" not in tree
    assert backend.ax_find("Secret") == []
    backend.on_event = lambda _: backend.ax_elements.clear()
    result = act(tools, {"do": "key", "keys": "tab"})
    assert "Secret" not in json.dumps(result)


def test_oversized_batch_does_not_emit_input(desktop):
    tools, backend = desktop
    assert act(tools, *([{"do": "key", "keys": "tab"}] * 33))["code"] == "invalid_batch"
    assert backend.events == []


# ---- background text writes: accessibility only, no focus, pointer or key events

def field(id_: str, *, focused: bool = False, window: str = "Untitled") -> Element:
    return Element(id_, "AXTextArea", "", "", (20, 30, 400, 200), True, focused, window,
                   frozenset({"set_value"}), False)


def test_background_type_completes_while_user_works_in_another_window(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("doc")]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    # the user switches to another window and keeps typing there
    backend.front_window = ("TextEdit", "Other")
    backend.simulate_user_input("key")
    result = act(tools, {"do": "type", "ref": ref, "text": "hello"}, {"do": "type", "ref": ref, "text": " world"})
    assert result["ok"], result
    assert [s["channel"] for s in result["steps"]] == ["ax-background"] * 2
    assert [s["status"] for s in result["steps"]] == ["verified"] * 2
    assert backend.ax_elements[0].value == "hello world"
    # nothing went through the keyboard or the pointer
    assert [e[0] for e in backend.events] == ["ax", "ax"]


def test_background_set_value_replaces_text(desktop):
    tools, backend = desktop
    backend.ax_elements = [replace(field("doc"), value="old")]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    result = act(tools, {"do": "set_value", "ref": ref, "text": "new"})
    assert result["ok"] and backend.ax_elements[0].value == "new"


@pytest.mark.parametrize("block", ["secure", "paused", "locked"])
def test_background_writes_still_refused_when_unsafe(desktop, block):
    tools, backend = desktop
    backend.ax_elements = [field("doc")]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    if block == "secure":
        backend.secure = True
    elif block == "paused":
        tools.state.toggle_pause("test")
    else:
        backend.screen_locked = True
    result = act(tools, {"do": "type", "ref": ref, "text": "x"})
    assert not result["ok"] and result["code"] == "guard_refused"
    assert backend.ax_elements[0].value == ""


def test_background_write_refused_when_user_is_typing_in_that_field(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("doc", focused=True)]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    backend.simulate_user_input("key")
    result = act(tools, {"do": "type", "ref": ref, "text": "x"})
    assert result["steps"][0]["status"] == "interrupted"
    assert "typing in that field" in result["steps"][0]["detail"]
    assert backend.ax_elements[0].value == ""


def test_background_ref_goes_stale_when_its_element_is_gone(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("doc")]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    backend.ax_elements = []  # window closed
    result = act(tools, {"do": "type", "ref": ref, "text": "x"})
    assert result["steps"][0]["code"] == "stale_ref"


def test_mixed_batch_keeps_foreground_guards(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("doc"), element("save", "Save")]
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    save = next(line.split()[0] for line in tree.splitlines() if '"Save"' in line)
    backend.simulate_user_input("key")  # the user is active: a batch that also presses a button must not run
    result = act(tools, {"do": "type", "ref": ref, "text": "x"}, {"do": "press", "ref": save})
    assert not result["ok"]
    assert backend.events == []


def test_background_write_allowed_when_field_is_focused_only_inside_a_background_window(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("doc", focused=True)]  # focused within its own window
    [tree] = tools.see(mode="tree")
    ref = next(line.split()[0] for line in tree.splitlines() if "AXTextArea" in line)
    backend.front_window = ("TextEdit", "Other")  # the user now types in another window of the same app
    backend.simulate_user_input("key")
    result = act(tools, {"do": "type", "ref": ref, "text": "x"})
    assert result["ok"] and backend.ax_elements[0].value == "x"


def test_see_a_background_window_and_write_into_it_while_user_types_elsewhere(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("mine", window="agent.txt"), field("theirs", focused=True, window="user.txt")]
    backend.front_window = ("TextEdit", "user.txt")  # the user is working in their own document
    [tree] = tools.see(mode="tree", window="agent.txt")
    refs = [line.split()[0] for line in tree.splitlines() if "AXTextArea" in line]
    assert len(refs) == 1
    backend.simulate_user_input("key")
    result = act(tools, {"do": "type", "ref": refs[0], "text": "agent text"})
    assert result["ok"], result
    assert [e.value for e in backend.ax_elements] == ["agent text", ""]
    assert [e[0] for e in backend.events] == ["ax"]


def test_background_window_refs_cannot_drive_the_pointer_or_keys(desktop):
    tools, backend = desktop
    backend.ax_elements = [field("mine", window="agent.txt"), element("ok", "OK")]
    backend.ax_elements[1] = replace(backend.ax_elements[1], window="agent.txt")
    [tree] = tools.see(mode="tree", window="agent.txt")
    ok = next(line.split()[0] for line in tree.splitlines() if '"OK"' in line)
    result = act(tools, {"do": "press", "ref": ok})
    assert not result["ok"] and backend.events == []
