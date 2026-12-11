"""Pure tests for the portable parts of the Win32 backend."""

import ctypes as c
from types import SimpleNamespace

import pytest

from cu.backends import windows as win
from cu.backends.base import Backend, BackendError, normalize_combo


def test_backend_matches_protocol():
    assert isinstance(win.WindowsBackend(), Backend)


def test_input_struct_matches_win32_abi():
    is_64_bit = c.sizeof(c.c_void_p) == 8
    assert c.sizeof(win._Input) == (40 if is_64_bit else 28)
    assert win._Input.data.offset == (8 if is_64_bit else 4)
    assert c.sizeof(win._MouseInput) == (32 if is_64_bit else 24)
    assert win._MouseInput.dwExtraInfo.offset == (24 if is_64_bit else 20)
    assert c.sizeof(win._KeyboardInput) == (24 if is_64_bit else 16)
    assert win._KeyboardInput.dwExtraInfo.offset == (16 if is_64_bit else 12)
    assert c.sizeof(win._RawHeader) == (24 if is_64_bit else 16)
    assert win._RawMouse.buttons.offset == 4
    assert c.sizeof(win._RawMouse) == 24
    assert c.sizeof(win._RawKeyboard) == 16


def test_inputs_pack_flags_and_tag():
    tag = win._tag(0x1234)
    key = win._key_input(0, False, tag, scan=0xD83D)
    assert key.type == 1
    assert (key.ki.wVk, key.ki.wScan, key.ki.dwFlags, key.ki.dwExtraInfo) == (0, 0xD83D, 6, tag)
    arrow = win._key_input(0x25, True, tag)
    assert arrow.ki.dwFlags == win.EXTENDED
    mouse = win._mouse_input(123, 456, win.MOVE | win.VIRTUALDESK | win.ABSOLUTE, tag)
    assert (mouse.type, mouse.mi.dx, mouse.mi.dy, mouse.mi.dwFlags, mouse.mi.dwExtraInfo) == (
        0, 123, 456, 0xC001, tag,
    )
    scroll = win._mouse_input(0, 0, win.HWHEEL, tag, -120)
    assert c.c_int32(scroll.mi.mouseData).value == -120


@pytest.mark.parametrize(("char", "units"), [("A", (0x41,)), ("Ω", (0x3A9,)), ("🙂", (0xD83D, 0xDE42))])
def test_unicode_units(char, units):
    assert win._utf16_units(char) == units


@pytest.mark.parametrize("invalid", ["", "ab", "\ud800"])
def test_invalid_unicode_char(invalid):
    with pytest.raises(BackendError):
        win._utf16_units(invalid)


def test_type_char_orders_surrogate_transitions(monkeypatch):
    backend = win.WindowsBackend()
    batches = []
    monkeypatch.setattr(backend, "_send", batches.append)
    backend.type_char("🙂")
    backend.type_char("\n")
    assert [(item.ki.wScan, item.ki.dwFlags) for item in batches[0]] == [
        (0xD83D, win.UNICODE), (0xD83D, win.UNICODE | win.KEYUP),
        (0xDE42, win.UNICODE), (0xDE42, win.UNICODE | win.KEYUP),
    ]
    assert [(item.ki.wVk, item.ki.dwFlags) for item in batches[1]] == [(0x0D, 0), (0x0D, win.KEYUP)]
    assert all(item.ki.dwExtraInfo == backend._tag for batch in batches for item in batch)


@pytest.mark.parametrize(("origin", "size"), [(-1920, 5760), (-1280, 3840), (0, 1920), (12, 1)])
def test_normalized_coordinates_hit_physical_pixels(origin, size):
    normalize = win._normalize_absolute
    assert normalize(origin - 1, origin, size) == 0
    assert normalize(origin + size + 1, origin, size) == normalize(origin + size - 1, origin, size)
    for offset in range(size):
        absolute = normalize(origin + offset, origin, size)
        assert 0 <= absolute <= 65535
        assert absolute * size // 65536 == offset
    with pytest.raises(BackendError):
        normalize(origin, origin, 0)


def test_mixed_dpi_displays_round_trip_to_points():
    primary = win._Monitor("primary", 0, 0, 1920, 1080, 2.0, True)
    left = win._Monitor("left", -1280, -300, 0, 724, 1.0, False)
    right = win._Monitor("right", 1920, 0, 3840, 1080, 1.25, False)
    screens = win._layout([primary, left, right])
    assert [(s.display.x, s.display.width) for s in screens] == [(0, 960), (-1280, 1280), (960, 1536)]
    assert screens[0].display.y == 0
    assert screens[1].display.y == -300
    for px, py in ((0, 0), (1919, 1079), (-1280, -300), (-1, 723), (1920, 0), (3839, 1079)):
        x, y = win._to_points(screens, px, py)
        assert win._to_physical(screens, x, y) == (px, py)
    with pytest.raises(BackendError):
        win._to_physical(screens, 0, -100)


def test_tag_classification():
    own = win._tag(1234)
    assert own & win.PID_MASK == 1234
    assert win._classify(own, own) == "self"
    assert win._classify(win._tag(1235), own) == "other-agent"
    assert win._classify(0, own) == "user"
    assert win._classify(0xFF515700, own) == "user"


@pytest.mark.parametrize(("combo", "lookup_result", "expected"), [
    ("Win+Shift+T", 0x54, (0x54, frozenset({"cmd", "shift"}))),
    ("ctrl+fwd-delete", -1, (0x2E, frozenset({"ctrl"}))),
    ("option+F20", -1, (0x83, frozenset({"alt"}))),
    ("ctrl+/", 0x137, (0x37, frozenset({"ctrl", "shift"}))),
    ("@", 0x651, (0x51, frozenset({"ctrl", "alt"}))),
])
def test_combo_maps_through_foreground_layout(combo, lookup_result, expected):
    mods, char = normalize_combo(combo)
    assert win._resolve_key(char, mods, lambda _: lookup_result) == expected


@pytest.mark.parametrize(("key", "mods", "result"), [
    ("é", frozenset(), -1),
    ("?", frozenset(), 0x8BF),
    ("a", frozenset({"fn"}), 0x41),
])
def test_unavailable_key_or_modifier(key, mods, result):
    with pytest.raises(BackendError):
        win._resolve_key(key, mods, lambda _: result)


def test_key_release_uses_vk_and_modifiers_from_original_layout(monkeypatch):
    backend = win.WindowsBackend()
    batches = []
    monkeypatch.setattr(backend, "_send", batches.append)
    monkeypatch.setattr(backend, "_lookup_key", lambda _: 0x137)
    backend.key("ctrl", True, frozenset())
    backend.key("/", True, frozenset({"ctrl"}))
    monkeypatch.setattr(backend, "_lookup_key", lambda _: -1)
    backend.key("/", False, frozenset({"ctrl"}))
    backend.key("ctrl", False, frozenset())
    assert [[(event.ki.wVk, event.ki.dwFlags) for event in batch] for batch in batches] == [
        [(0xA2, 0)], [(0xA0, 0), (0x37, 0)], [(0x37, 2), (0xA0, 2)], [(0xA2, 2)],
    ]


def test_mouse_refuses_held_modifiers_and_can_release_owned_button(monkeypatch):
    backend = win.WindowsBackend()
    batches = []
    monkeypatch.setattr(backend, "_send", batches.append)
    monkeypatch.setattr(backend, "_absolute", lambda x, y: (100, 200))
    monkeypatch.setattr(backend, "_mods_down", lambda _: False)
    backend.mouse("down", 10, 20)
    monkeypatch.setattr(backend, "_mods_down", lambda _: True)
    with pytest.raises(BackendError, match="modifier"):
        backend.mouse("drag", 11, 20)
    backend.mouse("up", 11, 20)
    assert [batch[0].mi.dwFlags for batch in batches] == [0xC003, 0x0004]


def test_raw_input_preserves_null_device_touchpad_activity():
    packet = win._RawInput()
    packet.data.mouse.x = 3

    def read(_handle, _command, dest, _size, _header_size):
        c.memmove(dest, c.byref(packet), c.sizeof(packet))
        return c.sizeof(packet)

    user = SimpleNamespace(GetRawInputData=read, GetPhysicalCursorPos=lambda _: False)
    tag = win._tag(1234)
    monitor = win._InputMonitor(SimpleNamespace(user=user), tag, lambda _: None)
    monitor._raw_input(1)
    assert monitor._events.get_nowait()[1] == ("user", "move", None)
    for value in (tag, win._tag(1235)):
        packet.data.mouse.extra = value
        monitor._raw_input(1)
        assert monitor._events.empty()  # Tagged injections are handled by the hooks.
    packet.header.device = 5
    monitor._raw_input(1)
    assert monitor._events.get_nowait()[1] == ("user", "move", None)


@pytest.mark.parametrize(("desktop", "integrity_ok", "control", "style", "secure"), [
    (None, True, "Edit", 0, True),
    ("Winlogon", True, "Edit", 0, True),
    ("Default", False, "Edit", 0, True),
    ("Default", True, "Edit", 0x20, True),
    ("Default", True, "Edit", 0, False),
    ("Default", True, "RichEditD2DPT", 0, False),
    ("Default", True, "Chrome_RenderWidgetHostHWND", 0, False),  # browser: not detectable without UIA
    # WinForms superclasses Edit under its own class name; only the base class says "Edit".
    ("Default", True, "WindowsForms10.EDIT.app.0.3aa3ae8_r8_ad1>Edit", 0x20, True),
    ("Default", True, "WindowsForms10.EDIT.app.0.3aa3ae8_r8_ad1>Edit", 0, False),
])
def test_secure_input_fails_closed(monkeypatch, desktop, integrity_ok, control, style, secure):
    registered, _, base = control.partition(">")

    def class_getter(value):
        def get(_window, buffer, _capacity):
            buffer.value = value
            return len(value)
        return get

    api = SimpleNamespace(
        user=SimpleNamespace(GetForegroundWindow=lambda: 10, GetClassNameW=class_getter(registered),
                             RealGetWindowClassW=class_getter(base or registered),
                             GetWindowLongW=lambda *_: style),
        kernel=SimpleNamespace(GetCurrentProcess=lambda: 1),
    )
    backend = win.WindowsBackend()
    monkeypatch.setattr(win, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(c, "set_last_error", lambda _: None, raising=False)
    monkeypatch.setattr(c, "get_last_error", lambda: 0, raising=False)
    monkeypatch.setattr(backend, "_win32", lambda: api)
    monkeypatch.setattr(backend, "_input_desktop_name", lambda: desktop)
    monkeypatch.setattr(backend, "_window_identity", lambda _: (2, 3))
    monkeypatch.setattr(backend, "_focus", lambda _: 11)
    monkeypatch.setattr(backend, "_integrity", lambda _: 0x2000)
    monkeypatch.setattr(backend, "_can_access", lambda *_: integrity_ok)
    assert backend.secure_input() is secure
