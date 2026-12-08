"""Pure unit tests for cu.backends.linux_x11 (no X server required; runs on macOS or Linux).

Skipped automatically if python-xlib is not installed in the current environment.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("Xlib")

from Xlib import X, XK  # noqa: E402
from Xlib.ext import ge, xfixes, xinput  # noqa: E402

from cu.backends.base import Backend, BackendError  # noqa: E402
import cu.backends.linux_x11 as lx  # noqa: E402


# ---------------------------------------------------------------- fake X11 objects
class FakeWindow:
    def __init__(
        self,
        wid: int = 1,
        *,
        wm_class: tuple[str, str] | None = None,
        wm_name: str | None = None,
        net_wm_name: bytes | None = None,
        parent: FakeWindow | None = None,
    ) -> None:
        self.id = wid
        self._wm_class = wm_class
        self._wm_name = wm_name
        self._net_wm_name = net_wm_name
        self._parent = parent
        self.properties: dict[int, Any] = {}
        self.grab_status = X.GrabSuccess
        self.grab_exc: Exception | None = None
        self.pointer_xy = (10, 20)
        self.image_data: bytes = b""
        self.image_depth: int = 24
        self.randr_monitors: list[Any] | None = None

    def get_full_property(self, atom: int, prop_type: int) -> Any:
        if atom in self.properties:
            return SimpleNamespace(value=self.properties[atom])
        if atom == 202 and self._net_wm_name is not None:
            return SimpleNamespace(value=self._net_wm_name)
        return None

    def get_wm_class(self) -> tuple[str, str] | None:
        return self._wm_class

    def get_wm_name(self) -> str | None:
        return self._wm_name

    def query_tree(self) -> Any:
        return SimpleNamespace(parent=self._parent)

    def grab_keyboard(self, *args: Any) -> int:
        if self.grab_exc is not None:
            raise self.grab_exc
        return self.grab_status

    def query_pointer(self) -> Any:
        return SimpleNamespace(root_x=self.pointer_xy[0], root_y=self.pointer_xy[1])

    def get_image(self, x: int, y: int, w: int, h: int, fmt: int, mask: int) -> Any:
        return SimpleNamespace(data=self.image_data, depth=self.image_depth)

    def xrandr_get_monitors(self, is_active: bool = True) -> Any:
        if self.randr_monitors is None:
            raise RuntimeError("no monitors")
        return SimpleNamespace(monitors=self.randr_monitors)


class FakeDisplay:
    def __init__(self, width: int = 800, height: int = 600) -> None:
        self.root = FakeWindow(wid=100)
        self._atoms = {
            "_NET_ACTIVE_WINDOW": 201,
            "_NET_WM_NAME": 202,
            "UTF8_STRING": 203,
            "CLIPBOARD": 204,
            "PRIMARY": 205,
        }
        self._atom_names = {v: k for k, v in self._atoms.items()}
        self._windows: dict[int, FakeWindow] = {100: self.root}
        self._focus: Any = SimpleNamespace(focus=X.NONE)
        self._extensions = {"XInputExtension", "XFIXES", "RANDR", "XTEST"}
        self._keymap = [0] * 32
        # Rows: 0=Shift(50), 1=Lock(66), 2=Ctrl(37), 3=Mod1(64), 4=Mod2(77), 5=[], 6=Mod4(133), 7=[]
        self._modmap = [[50, 62], [66], [37, 105], [64, 108], [77], [], [133], []]
        # Minimal keyboard mapping for keycodes 8..60
        self._min_kc = 8
        self._max_kc = 60
        self._kb_mapping: list[list[int]] = [[0, 0] for _ in range(self._max_kc - self._min_kc + 1)]
        self._keysym_to_kc: dict[int, int] = {}
        self._set_key(38, ord("a"), ord("A"))
        self._set_key(54, ord("c"), ord("C"))
        self._set_key(36, int(XK.XK_Return), 0)
        self._set_key(23, int(XK.XK_Tab), 0)
        self._set_key(50, int(XK.XK_Shift_L), 0)
        self._set_key(37, int(XK.XK_Control_L), 0)
        self._set_key(64, int(XK.XK_Alt_L), 0)
        self._set_key(133, int(XK.XK_Super_L), 0)
        self._set_key(22, int(XK.XK_BackSpace), 0)
        self._set_key(19, int(XK.XK_Delete), 0)
        self._set_key(40, int(XK.XK_F12), 0)
        self._set_key(41, ord("z"), 0)  # XKB implicit uppercase row [lower, 0]

        self.ungrab_calls = 0
        self.sync_calls = 0
        self.remap_history: list[tuple[int, list[tuple[int, ...]]]] = []
        self.closed = False
        self._screen = SimpleNamespace(
            root=self.root,
            width_in_pixels=width,
            height_in_pixels=height,
            root_depth=24,
            root_visual=1,
            allowed_depths=[
                SimpleNamespace(
                    visuals=[
                        SimpleNamespace(
                            visual_id=1,
                            red_mask=0xFF0000,
                            green_mask=0x00FF00,
                            blue_mask=0x0000FF,
                        )
                    ]
                )
            ],
        )
        self.display = SimpleNamespace(
            info=SimpleNamespace(
                min_keycode=self._min_kc,
                max_keycode=self._max_kc,
                image_byte_order=X.LSBFirst,
            )
        )

    def _set_key(self, kc: int, sym0: int, sym1: int = 0) -> None:
        if self._min_kc <= kc <= self._max_kc:
            self._kb_mapping[kc - self._min_kc] = [sym0, sym1]
        if sym0:
            self._keysym_to_kc[sym0] = kc
        if sym1:
            self._keysym_to_kc[sym1] = kc

    def screen(self) -> Any:
        return self._screen

    def intern_atom(self, name: str) -> int:
        if name not in self._atoms:
            aid = 300 + len(self._atoms)
            self._atoms[name] = aid
            self._atom_names[aid] = name
        return self._atoms[name]

    def get_atom_name(self, atom: int) -> str:
        return self._atom_names.get(atom, f"atom-{atom}")

    def has_extension(self, ext: str) -> bool:
        return ext in self._extensions

    def create_resource_object(self, kind: str, rid: int) -> FakeWindow:
        assert kind == "window"
        return self._windows[rid]

    def get_input_focus(self) -> Any:
        return self._focus

    def ungrab_keyboard(self, ts: int) -> None:
        self.ungrab_calls += 1

    def sync(self) -> None:
        self.sync_calls += 1

    def get_modifier_mapping(self) -> list[list[int]]:
        return self._modmap

    def query_keymap(self) -> list[int]:
        return list(self._keymap)

    def keysym_to_keycode(self, keysym: int) -> int:
        return self._keysym_to_kc.get(int(keysym), 0)

    def get_keyboard_mapping(self, first: int, count: int) -> list[list[int]]:
        start = first - self._min_kc
        return [list(row) for row in self._kb_mapping[start : start + count]]

    def change_keyboard_mapping(self, first: int, syms: list[tuple[int, ...]]) -> None:
        self.remap_history.append((first, [tuple(s) for s in syms]))
        idx = first - self._min_kc
        for offset, row in enumerate(syms):
            self._kb_mapping[idx + offset] = list(row)

    def xinput_query_device(self, deviceid: int) -> Any:
        return SimpleNamespace(
            devices=[
                SimpleNamespace(deviceid=2, use=1, name="Virtual core pointer"),
                SimpleNamespace(deviceid=3, use=2, name="Virtual core keyboard"),
                SimpleNamespace(deviceid=4, use=3, name="Virtual core XTEST pointer"),
                SimpleNamespace(deviceid=5, use=4, name="Virtual core XTEST keyboard"),
                SimpleNamespace(deviceid=9, use=4, name="AT Translated Set 2 keyboard"),
            ]
        )

    def close(self) -> None:
        self.closed = True


def _make_backend(monkeypatch: pytest.MonkeyPatch, fake: FakeDisplay | None = None) -> tuple[lx.LinuxX11Backend, FakeDisplay, list[tuple[int, dict[str, Any]]]]:
    disp = fake or FakeDisplay()
    injected: list[tuple[int, dict[str, Any]]] = []

    def fake_input(d: Any, ev_type: int, **kwargs: Any) -> None:
        injected.append((ev_type, kwargs))
        if ev_type == X.MotionNotify and "x" in kwargs and "y" in kwargs:
            disp.root.pointer_xy = (int(kwargs["x"]), int(kwargs["y"]))

    monkeypatch.setattr(lx.xtest, "fake_input", fake_input)
    monkeypatch.setattr(lx, "_check_dbus_screensaver", lambda: None)
    monkeypatch.setattr(lx, "_try_import_pyatspi", lambda: None)
    backend = lx.LinuxX11Backend(
        _display=disp,
        _remap_settle_s=0.0,
        _enable_xss_probe=False,
    )
    return backend, disp, injected


# ---------------------------------------------------------------- protocol & capabilities
def test_implements_backend_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    assert isinstance(backend, Backend)
    assert backend.name == "linux-x11"
    assert backend.input_monitor_alive() is False
    caps = backend.capabilities()
    assert caps.observe_user_input is True
    assert caps.detect_other_agents is True
    assert caps.detect_secure_input is True
    assert caps.detect_lock is False
    assert any("XGrabKeyboard" in n for n in caps.notes)
    assert any("locked()" in n for n in caps.notes)


# ---------------------------------------------------------------- ledger & attribution
def test_ledger_consume_and_expiry() -> None:
    now = [100.0]
    ledger = lx.InjectionLedger(ttl=0.5, clock=lambda: now[0])
    ledger.record("key", 38)
    ledger.record("click", 1)
    assert ledger.consume("key", 99) is False
    assert ledger.consume("key", 38) is True
    assert ledger.consume("key", 38) is False  # consumed once

    now[0] = 101.0  # past TTL
    assert ledger.consume("click", 1) is False


def test_classify_raw_event_user_self_and_other_agent() -> None:
    ledger = lx.InjectionLedger()
    xtest_ids = {4, 5}
    # Physical device -> user
    assert lx.classify_raw_event(9, "key", 38, xtest_ids, ledger) == "user"
    # XTEST without ledger entry -> other-agent
    assert lx.classify_raw_event(5, "key", 38, xtest_ids, ledger) == "other-agent"
    # XTEST with matching ledger entry -> self once, then other-agent
    ledger.record("key", 38)
    assert lx.classify_raw_event(5, "key", 38, xtest_ids, ledger) == "self"
    assert lx.classify_raw_event(5, "key", 38, xtest_ids, ledger) == "other-agent"


def test_monitor_event_handling_and_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    import struct

    backend, disp, _ = _make_backend(monkeypatch)
    events: list[tuple[str, str, tuple[int, int] | None]] = []
    backend._on_input = lambda who, kind, pos: events.append((who, kind, pos))
    backend._xtest_ids = {4, 5}
    backend._master_ids = {2, 3}

    clip_atom = disp.intern_atom("CLIPBOARD")
    prim_atom = disp.intern_atom("PRIMARY")
    xfixes_types: list[Any] = [(87, 0)]

    # Master-device duplicate event (deviceid=3) -> ignored
    ev_master = SimpleNamespace(
        type=ge.GenericEventCode,
        evtype=xinput.RawKeyPress,
        data=SimpleNamespace(deviceid=3, sourceid=0, detail=38),
    )
    backend._handle_monitor_event(disp, disp.root, clip_atom, xfixes_types, ev_master)
    assert events == []

    # Self key event from XTEST slave (deviceid=5) -> filtered out
    backend._ledger.record("key", 38)
    ev_self = SimpleNamespace(
        type=ge.GenericEventCode,
        evtype=xinput.RawKeyPress,
        data=SimpleNamespace(deviceid=5, sourceid=0, detail=38),
    )
    backend._handle_monitor_event(disp, disp.root, clip_atom, xfixes_types, ev_self)
    assert events == []

    # Other-agent key event (also exercises raw bytes payload decoding)
    ev_other = SimpleNamespace(
        type=ge.GenericEventCode,
        evtype=xinput.RawKeyPress,
        data=struct.pack("<HIIH", 5, 1234, 38, 0),
    )
    backend._handle_monitor_event(disp, disp.root, clip_atom, xfixes_types, ev_other)
    assert events[-1] == ("other-agent", "key", None)

    # User click & scroll (buttons 1 and 5) from physical slave deviceid=9
    disp.root.pointer_xy = (123, 456)
    ev_click = SimpleNamespace(
        type=ge.GenericEventCode,
        evtype=xinput.RawButtonPress,
        data=SimpleNamespace(deviceid=9, sourceid=0, detail=1),
    )
    ev_scroll = SimpleNamespace(
        type=ge.GenericEventCode,
        evtype=xinput.RawButtonPress,
        data=SimpleNamespace(deviceid=9, sourceid=0, detail=5),
    )
    backend._handle_monitor_event(disp, disp.root, clip_atom, xfixes_types, ev_click)
    backend._handle_monitor_event(disp, disp.root, clip_atom, xfixes_types, ev_scroll)
    assert events[-2] == ("user", "click", (123, 456))
    assert events[-1] == ("user", "scroll", (123, 456))

    # Clipboard XFixes event increments only for CLIPBOARD, not PRIMARY
    assert backend.clipboard_change_count() == 0
    backend._handle_monitor_event(
        disp, disp.root, clip_atom, xfixes_types, SimpleNamespace(type=87, sub_code=0, selection=prim_atom)
    )
    assert backend.clipboard_change_count() == 0
    backend._handle_monitor_event(
        disp, disp.root, clip_atom, xfixes_types, SimpleNamespace(type=87, sub_code=0, selection=clip_atom)
    )
    assert backend.clipboard_change_count() == 1


# ---------------------------------------------------------------- front window & cache bypass
def test_front_and_front_verified_bypass_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    w1 = FakeWindow(wid=10, wm_class=("xterm", "XTerm"), net_wm_name=b"bash \xe2\x80\x94 ~/src")
    w2 = FakeWindow(wid=11, wm_class=("tk", "Tk"), wm_name="Entry Demo")
    disp._windows[10] = w1
    disp._windows[11] = w2
    disp.root.properties[disp.intern_atom("_NET_ACTIVE_WINDOW")] = [10]

    assert backend.front() == ("XTerm", "bash — ~/src")

    # Change active window immediately (within cache TTL)
    disp.root.properties[disp.intern_atom("_NET_ACTIVE_WINDOW")] = [11]
    assert backend.front() == ("XTerm", "bash — ~/src")  # served from short cache
    assert backend.front_verified() == "Tk"  # bypasses cache and re-reads server
    assert backend.front() == ("Tk", "Entry Demo")  # cache refreshed


def test_front_falls_back_to_input_focus_when_no_ewmh(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    top = FakeWindow(wid=20, wm_class=("cu_entry", "CuEntry"), wm_name="Test Entry")
    child = FakeWindow(wid=21, parent=top)
    disp._focus = SimpleNamespace(focus=child)
    assert backend.front() == ("CuEntry", "Test Entry")


# ---------------------------------------------------------------- displays & capture
def test_displays_shifts_origin_to_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    disp.root.randr_monitors = [
        SimpleNamespace(name=disp.intern_atom("DP-1"), x=0, y=0, width_in_pixels=1280, height_in_pixels=720, primary=0),
        SimpleNamespace(name=disp.intern_atom("HDMI-1"), x=1280, y=0, width_in_pixels=1920, height_in_pixels=1080, primary=1),
    ]
    ds = backend.displays()
    assert len(ds) == 2
    by_id = {d.id: d for d in ds}
    assert by_id["HDMI-1"].main is True
    assert (by_id["HDMI-1"].x, by_id["HDMI-1"].y) == (0, 0)
    assert (by_id["DP-1"].x, by_id["DP-1"].y) == (-1280, 0)


def test_capture_decodes_bgrx_to_rgb(monkeypatch: pytest.MonkeyPatch) -> None:
    disp = FakeDisplay(width=2, height=1)
    # Two BGRX pixels: red (0, 0, 255, 0) and green (0, 255, 0, 0)
    disp.root.image_data = bytes([0, 0, 255, 0, 0, 255, 0, 0])
    backend, _, _ = _make_backend(monkeypatch, disp)
    img = backend.capture()
    assert img.size == (2, 1)
    assert img.mode == "RGB"
    assert img.getpixel((0, 0)) == (255, 0, 0)
    assert img.getpixel((1, 0)) == (0, 255, 0)
    with pytest.raises(BackendError):
        backend.capture("NO-SUCH-DISPLAY")


# ---------------------------------------------------------------- secure_input & locked
def test_secure_input_grab_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    disp.root.grab_status = X.GrabSuccess
    assert backend.secure_input() is False
    assert disp.ungrab_calls == 1

    disp.root.grab_status = X.AlreadyGrabbed
    assert backend.secure_input() is True

    disp.root.grab_exc = RuntimeError("X11 lost")
    assert backend.secure_input() is True


def test_secure_input_atspi_password_role(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    disp.root.grab_status = X.GrabSuccess

    fake_node = SimpleNamespace(
        childCount=0,
        getState=lambda: SimpleNamespace(contains=lambda s: s == "FOCUSED"),
        getRole=lambda: "PASSWORD_TEXT",
    )
    fake_pyatspi = SimpleNamespace(
        STATE_FOCUSED="FOCUSED",
        ROLE_PASSWORD_TEXT="PASSWORD_TEXT",
        Registry=SimpleNamespace(getDesktop=lambda i: [[fake_node]]),
    )
    backend._pyatspi = fake_pyatspi
    assert backend.secure_input() is True


def test_locked_dbus_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    monkeypatch.setattr(lx, "_check_dbus_screensaver", lambda: True)
    assert backend.locked() is True
    monkeypatch.setattr(lx, "_check_dbus_screensaver", lambda: False)
    assert backend.locked() is False
    monkeypatch.setattr(lx, "_check_dbus_screensaver", lambda: None)
    assert backend.locked() is False


# ---------------------------------------------------------------- modifiers & mouse
def test_modifiers_held_ignores_capslock_and_numlock(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, _ = _make_backend(monkeypatch)
    assert backend.modifiers_held() is False
    # Set CapsLock (66) and NumLock (77) -> still False
    disp._keymap[66 >> 3] |= 1 << (66 & 7)
    disp._keymap[77 >> 3] |= 1 << (77 & 7)
    assert backend.modifiers_held() is False
    # Set Shift_L (50) -> True
    disp._keymap[50 >> 3] |= 1 << (50 & 7)
    assert backend.modifiers_held() is True


def test_mouse_suppresses_held_modifiers_and_restores(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, injected = _make_backend(monkeypatch)
    # Simulate Shift_L (50) held by user
    disp._keymap[50 >> 3] |= 1 << (50 & 7)
    disp.root.pointer_xy = (50, 60)

    backend.mouse("down", 50, 60, button="left")
    # Sequence: KeyRelease(50), ButtonPress(1), KeyPress(50)
    assert [(t, kw.get("detail")) for t, kw in injected] == [
        (X.KeyRelease, 50),
        (X.ButtonPress, 1),
        (X.KeyPress, 50),
    ]
    # Both click and re-pressed Shift were recorded in ledger
    assert backend._ledger.consume("click", 1) is True
    assert backend._ledger.consume("key", 50) is True


def test_scroll_maps_directions_to_x11_buttons(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, injected = _make_backend(monkeypatch)
    disp.root.pointer_xy = (100, 100)
    backend.scroll(100, 100, dx=2, dy=-3)
    presses = [kw["detail"] for t, kw in injected if t == X.ButtonPress]
    releases = [kw["detail"] for t, kw in injected if t == X.ButtonRelease]
    assert presses == [5, 5, 5, 6, 6]
    assert releases == [5, 5, 5, 6, 6]


# ---------------------------------------------------------------- key & type_char
def test_key_maps_portable_names_and_modifiers(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _, injected = _make_backend(monkeypatch)
    backend.key("cmd", True, frozenset({"cmd"}))
    backend.key("fwd-delete", True, frozenset({"cmd"}))
    backend.key("fwd-delete", False, frozenset({"cmd"}))
    backend.key("cmd", False, frozenset())
    assert [(t, kw["detail"]) for t, kw in injected] == [
        (X.KeyPress, 133),
        (X.KeyPress, 19),
        (X.KeyRelease, 19),
        (X.KeyRelease, 133),
    ]
    with pytest.raises(BackendError):
        backend.key("fn", True, frozenset())


def test_type_char_layout_shift_and_spare_remap_restores(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, disp, injected = _make_backend(monkeypatch)
    # Unshifted 'a'
    backend.type_char("a")
    assert [(t, kw["detail"]) for t, kw in injected] == [(X.KeyPress, 38), (X.KeyRelease, 38)]

    # Shifted 'Z' via implicit uppercase row [ord('z'), 0]
    injected.clear()
    backend.type_char("Z")
    assert [(t, kw["detail"]) for t, kw in injected] == [
        (X.KeyPress, 50),
        (X.KeyPress, 41),
        (X.KeyRelease, 41),
        (X.KeyRelease, 50),
    ]

    # Newline -> Return
    injected.clear()
    backend.type_char("\n")
    assert [(t, kw["detail"]) for t, kw in injected] == [(X.KeyPress, 36), (X.KeyRelease, 36)]

    # Unmapped Unicode '€' (U+20AC -> keysym 0x010020AC) remaps spare keycode and restores it
    injected.clear()
    disp.remap_history.clear()
    backend.type_char("€")
    assert len(disp.remap_history) == 2
    spare_kc, new_syms = disp.remap_history[0]
    restored_kc, orig_syms = disp.remap_history[1]
    assert spare_kc == restored_kc
    assert new_syms == [(0x010020AC, 0x010020AC)]
    assert orig_syms == [(0, 0)]
    assert [(t, kw["detail"]) for t, kw in injected] == [
        (X.KeyPress, spare_kc),
        (X.KeyRelease, spare_kc),
    ]


# ---------------------------------------------------------------- open_app & notify
def test_open_app_desktop_file_and_path_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    app_dir = tmp_path / "applications"
    app_dir.mkdir()
    (app_dir / "my-editor.desktop").write_text(
        "[Desktop Entry]\nName=Super Editor\nExec=my-editor --new %U\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "empty"))

    launched: list[list[str]] = []
    monkeypatch.setattr(lx.subprocess, "Popen", lambda argv, **kw: launched.append(list(argv)))

    # With gtk-launch available
    monkeypatch.setattr(lx.shutil, "which", lambda cmd: "/usr/bin/gtk-launch" if cmd == "gtk-launch" else None)
    backend.open_app("Super Editor")
    assert launched[-1] == ["/usr/bin/gtk-launch", "my-editor.desktop"]

    # Without gtk-launch: falls back to desktop Exec=
    monkeypatch.setattr(lx.shutil, "which", lambda cmd: None)
    backend.open_app("my-editor")
    assert launched[-1] == ["my-editor", "--new"]

    # Executable on PATH
    monkeypatch.setattr(lx.shutil, "which", lambda cmd: "/usr/bin/xterm" if cmd == "xterm" else None)
    backend.open_app("xterm")
    assert launched[-1] == ["/usr/bin/xterm"]

    # Missing app raises BackendError
    monkeypatch.setattr(lx.shutil, "which", lambda cmd: None)
    with pytest.raises(BackendError):
        backend.open_app("definitely-not-installed-xyz")


def test_notify_passes_text_as_argv_never_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(lx.shutil, "which", lambda cmd: "/usr/bin/notify-send" if cmd == "notify-send" else None)
    monkeypatch.setattr(lx.subprocess, "Popen", lambda argv, **kw: calls.append((list(argv), kw)))

    payload = "--expire-time=0; $(rm -rf /) 'quoted' \"double\""
    backend.notify(payload)
    assert len(calls) == 1
    argv, kw = calls[0]
    assert argv == ["/usr/bin/notify-send", "--", "Computer Use", payload]
    assert kw.get("shell") is not True


def test_run_main_loop_exits_when_predicate_false(monkeypatch: pytest.MonkeyPatch) -> None:
    backend, _, _ = _make_backend(monkeypatch)
    monkeypatch.setattr(lx.time, "sleep", lambda s: None)
    calls = iter([True, True, False])
    backend.run_main_loop(lambda: next(calls))
