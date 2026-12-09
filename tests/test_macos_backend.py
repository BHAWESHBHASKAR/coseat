"""Native mapping and event construction tests. No event is posted to the desktop."""
from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

q = pytest.importorskip("Quartz")
mac = pytest.importorskip("cu.backends.macos")

from cu.backends.base import BackendError, Display, normalize_combo


def test_tag_is_unique_per_instance_and_classified():
    assert mac.TAG != mac.LEGACY_MAGIC
    assert mac.classify(mac.TAG) == "self"
    other = (mac.MAGIC_BASE << 24) | ((os.getpid() + 1) & 0xFFFFFF)
    assert mac.classify(other) == "other-agent"
    assert mac.classify(mac.LEGACY_MAGIC) == "other-agent"
    assert mac.classify(0) == "user"


def test_secure_input_unknown_counts_as_on(monkeypatch):
    def unavailable(path):
        raise OSError("unavailable")

    mac._secure_event_input.cache_clear()
    monkeypatch.setattr(mac.c.cdll, "LoadLibrary", unavailable)
    backend = object.__new__(mac.MacOSBackend)
    assert backend.secure_input() is True


def test_combo_uses_current_layout_and_falls_back_to_ansi_when_unavailable():
    mods, key = normalize_combo("Command+Shift+T")
    assert mods == {"cmd", "shift"}
    assert mac.resolve_key(key, lambda: {"t": (0, 0)}) == (0, 0)
    assert mac.resolve_key(key, lambda: None) == (17, 0)
    assert mac.resolve_key("f20", lambda: None) == (90, 0)
    assert mac.resolve_key("?", lambda: None) == (44, mac.MODS["shift"][1])
    assert mac.resolve_key("@", lambda: {"@": (11, mac.MODS["alt"][1])}) == (11, mac.MODS["alt"][1])
    with pytest.raises(BackendError, match="current keyboard layout"):
        mac.resolve_key("t", lambda: {"y": (17, 0)})


def test_key_release_uses_code_from_key_down_after_layout_change(monkeypatch):
    backend = object.__new__(mac.MacOSBackend)
    backend._pressed_keys = {}
    backend._layout_snapshot = {"t": (12, mac.MODS["shift"][1])}
    events = []
    monkeypatch.setattr(backend, "_keyboard_event", lambda *args: events.append(args))
    backend.key("t", True, frozenset({"cmd"}))
    backend._layout_snapshot = {"t": (33, 0)}
    backend.key("t", False, frozenset({"cmd"}))
    flags = mac.MODS["cmd"][1] | mac.MODS["shift"][1]
    assert events == [(12, True, flags), (12, False, flags)]


def test_layout_builder_reads_shift_and_option_and_prefers_unmodified_keys():
    layout = object.__new__(mac.KeyboardLayout)
    characters = {(0, 12): "a", (2, 12): "A", (2, 27): "?", (8, 11): "@", (10, 11): "a"}

    def translate(data, code, action, modifiers, keyboard_type, options, dead, capacity, length, output):
        assert keyboard_type == 42
        char = characters.get((modifiers, code))
        if char is not None:
            output[0] = ord(char)
            length.value = 1
        return 0

    layout._translate = translate
    assert layout._build_keys(b"synthetic", 42) == {
        "a": (12, 0), "A": (12, mac.MODS["shift"][1]),
        "?": (27, mac.MODS["shift"][1]), "@": (11, mac.MODS["alt"][1]),
    }


@pytest.mark.parametrize(("changes", "expected"), [
    ({}, True),
    ({"userdata": mac.TAG}, False),
    ({"userdata": mac.LEGACY_MAGIC}, False),
    ({"pid": 123}, False),
    ({"source_state": q.kCGEventSourceStatePrivate}, False),
    ({"autorepeat": True}, False),
    ({"flags": mac.PAUSE_FLAGS | q.kCGEventFlagMaskShift}, False),
    ({"event_type": q.kCGEventKeyUp}, False),
    ({"keycode": 35}, False),
])
def test_pause_hotkey_rejects_injected_keys_and_repeats(changes, expected):
    event = dict(event_type=q.kCGEventKeyDown, userdata=0, pid=0, source_state=q.kCGEventSourceStateHIDSystemState,
                 flags=mac.PAUSE_FLAGS, keycode=12, pause_code=12, autorepeat=False)
    assert mac.is_pause_hotkey(**(event | changes)) is expected


def test_mouse_events_clear_user_modifiers(monkeypatch):
    backend = object.__new__(mac.MacOSBackend)
    backend._source = object()
    events = []

    def create(source, kind, position, button):
        assert source is backend._source
        return {"flags": q.kCGEventFlagMaskShift | q.kCGEventFlagMaskCommand, "kind": kind}

    monkeypatch.setattr(q, "CGEventCreateMouseEvent", create)
    monkeypatch.setattr(q, "CGEventSetIntegerValueField", lambda event, field, value: event.update({field: value}))
    monkeypatch.setattr(q, "CGEventSetFlags", lambda event, flags: event.update(flags=flags))
    monkeypatch.setattr(q, "CGEventPost", lambda tap, event: events.append(event))
    for kind in ("move", "down", "drag", "up"):
        backend.mouse(kind, 0, 0, "right")
    assert [event["kind"] for event in events] == [
        q.kCGEventMouseMoved, q.kCGEventRightMouseDown, q.kCGEventRightMouseDragged, q.kCGEventRightMouseUp,
    ]
    assert all(event["flags"] == 0 and event[q.kCGEventSourceUserData] == mac.TAG for event in events)


def test_utf16_length_and_unicode_event_construction(monkeypatch):
    assert mac.utf16_length("a") == 1
    assert mac.utf16_length("😀") == 2
    backend = object.__new__(mac.MacOSBackend)
    backend._source = None
    events = []
    monkeypatch.setattr(backend, "_post", events.append)
    backend.type_char("😀")
    assert [q.CGEventKeyboardGetUnicodeString(event, 8, None, None) for event in events] == [(2, "😀")] * 2
    events.clear()
    backend.type_char("\n")
    assert [q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode) for event in events] == [36, 36]


def test_notify_passes_text_as_argument(monkeypatch):
    calls = []
    monkeypatch.setattr(mac.subprocess, "Popen", calls.append)
    backend = object.__new__(mac.MacOSBackend)
    message = 'quotes & do shell script "example"'
    backend.notify(message)
    assert calls[0][-1] == message
    assert not any("example" in arg for arg in calls[0][:-1])


@pytest.mark.parametrize(("pixels", "stride", "bitmap"), [
    (bytes([0, 0, 255, 255, 0, 255, 0, 255, 1, 2, 3, 4,
            255, 0, 0, 255, 255, 255, 255, 255, 5, 6, 7, 8]), 12, mac.BITMAP_FLAGS),
    (bytes([255, 0, 0, 255, 0, 255, 0, 255,
            0, 0, 255, 255, 255, 255, 255, 255]), 8, q.kCGImageAlphaPremultipliedLast),
])
def test_synthetic_cgimage_to_pil_preserves_rows_and_channels(pixels, stride, bitmap):
    provider = q.CGDataProviderCreateWithCFData(pixels)
    image = q.CGImageCreate(2, 2, 8, 32, stride, q.CGColorSpaceCreateDeviceRGB(),
                            bitmap, provider, None, False, q.kCGRenderingIntentDefault)
    converted = mac.image_to_pil(image)
    assert converted.mode == "RGB"
    assert list(converted.get_flattened_data()) == [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]


def test_displays_use_active_ids_offsets_and_backing_scale(monkeypatch):
    calls = []

    def active(count, displays, count_out):
        calls.append((count, displays, count_out))
        return (0, (100, 20), 2)

    bounds = {
        100: SimpleNamespace(origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=1024, height=768)),
        20: SimpleNamespace(origin=SimpleNamespace(x=-1920, y=400), size=SimpleNamespace(width=1920, height=1080)),
    }
    monkeypatch.setattr(q, "CGGetActiveDisplayList", active)
    monkeypatch.setattr(q, "CGMainDisplayID", lambda: 100)
    monkeypatch.setattr(q, "CGDisplayBounds", bounds.__getitem__)
    monkeypatch.setattr(q, "CGDisplayCopyDisplayMode", lambda display: display)
    monkeypatch.setattr(q, "CGDisplayModeGetPixelWidth", {100: 2048, 20: 1920}.__getitem__)
    backend = object.__new__(mac.MacOSBackend)
    assert backend.displays() == [
        Display("100", 0, 0, 1024, 768, 2, True), Display("20", -1920, 400, 1920, 1080, 1),
    ]
    assert calls == [(8, None, None)]


def test_capture_uses_the_requested_native_display_and_its_fallback_region(monkeypatch, tmp_path):
    backend = object.__new__(mac.MacOSBackend)
    displays = [Display("11", 0, 0, 800, 600, 1, True), Display("42", -80, 10, 80, 60, 2)]
    monkeypatch.setattr(backend, "displays", lambda: displays)
    captured_ids = []
    monkeypatch.setattr(q, "CGDisplayCreateImage", captured_ids.append)
    monkeypatch.setattr(mac.tempfile, "TemporaryDirectory", lambda: nullcontext(tmp_path))
    commands = []

    def capture(args, **kwargs):
        commands.append(args[:-1])
        Image.new("RGB", (160, 120)).save(Path(args[-1]))

    monkeypatch.setattr(mac.subprocess, "run", capture)
    assert backend.capture("42").size == (160, 120)
    assert captured_ids == [42]
    assert commands == [["/usr/sbin/screencapture", "-x", "-R-80,10,80,60"]]


def test_capture_stops_calling_a_failing_quartz_api(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from PIL import Image as PILImage
    import cu.backends.macos as macos
    from cu.backends.base import Display

    calls = []
    monkeypatch.setattr(macos.q, "CGDisplayCreateImage", lambda _id: calls.append(_id))  # returns None

    def fake_screencapture(args, **_):
        PILImage.new("RGB", (4, 3)).save(args[-1])
    monkeypatch.setattr(macos.subprocess, "run", fake_screencapture)
    me = SimpleNamespace(displays=lambda: [Display("1", 0, 0, 4, 3, 1.0, True)])
    assert macos.MacOSBackend.capture(me).size == (4, 3)
    assert macos.MacOSBackend.capture(me).size == (4, 3)
    assert len(calls) == 1  # the failing API is not retried on every screenshot
