"""Linux X11 backend implementing `cu.backends.base.Backend`.

Uses:
  * XTEST (python-xlib) for input injection; mouse/scroll events suppress held modifiers.
  * XInput2 raw events (XI_RawKeyPress, XI_RawButtonPress, XI_RawMotion) on a dedicated
    X11 connection to observe user vs. self vs. other-agent input via XTEST slave device
    IDs and a short-lived injection ledger.
  * XFixes selection-notify on CLIPBOARD for clipboard change tracking.
  * EWMH (_NET_ACTIVE_WINDOW, _NET_WM_NAME) + WM_CLASS for front window detection.
  * RandR for multi-monitor geometry and XGetImage for screen capture.
  * Active keyboard grab check (+ optional AT-SPI password role) for secure_input().
  * D-Bus org.freedesktop.ScreenSaver GetActive (+ optional XScreenSaver) for locked().
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import select
import shlex
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Iterator, Literal

from PIL import Image as PILImage
from PIL.Image import Image

from Xlib import X, XK, display as xdisplay
from Xlib.ext import randr, xfixes, xinput, xtest

from cu.backends.base import (
    BackendError,
    Button,
    Capabilities,
    Display,
    InputKind,
    MOD_ALIASES,
    MouseKind,
    OnInput,
)

# ---------------------------------------------------------------- constants
_BUTTON_MAP: dict[Button, int] = {"left": 1, "middle": 2, "right": 3}
_SCROLL_BUTTONS = frozenset({4, 5, 6, 7})
_FRONT_CACHE_TTL = 0.05
_LEDGER_TTL = 1.0
_REMAP_SETTLE_S = 0.025

# Modifier mapping table row indices in XGetModifierMapping (8 rows total):
# 0=Shift, 1=Lock (CapsLock), 2=Control, 3=Mod1 (Alt), 4=Mod2 (NumLock),
# 5=Mod3, 6=Mod4 (Super/Win), 7=Mod5.
_HELD_MOD_ROWS = (0, 2, 3, 6)

_KEY_NAME_TO_KEYSYM: dict[str, str] = {
    "return": "Return",
    "enter": "Return",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "BackSpace",
    "fwd-delete": "Delete",
    "esc": "Escape",
    "escape": "Escape",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    **{f"f{i}": f"F{i}" for i in range(1, 21)},
}

_MOD_NAME_TO_KEYSYM: dict[str, str] = {
    "cmd": "Super_L",
    "ctrl": "Control_L",
    "alt": "Alt_L",
    "shift": "Shift_L",
}


# ---------------------------------------------------------------- helpers
def char_to_keysym(ch: str) -> int:
    """Map a single Unicode character to its X11 keysym."""
    if len(ch) != 1:
        raise ValueError(f"Expected single character, got {ch!r}")
    if ch in ("\n", "\r"):
        return int(XK.XK_Return)
    if ch == "\t":
        return int(XK.XK_Tab)
    cp = ord(ch)
    if 0x0020 <= cp <= 0x007E or 0x00A0 <= cp <= 0x00FF:
        return cp
    return 0x01000000 | cp


def decode_x_bytes(val: Any) -> str:
    """Decode an X11 string/bytes property cleanly."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (bytes, bytearray)):
        try:
            return bytes(val).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(val).decode("latin-1", errors="replace")
    return str(val)


def decode_ximage(
    data: bytes | bytearray,
    width: int,
    height: int,
    depth: int,
    byte_order: int,
    red_mask: int = 0xFF0000,
    green_mask: int = 0x00FF00,
    blue_mask: int = 0x0000FF,
) -> Image:
    """Convert raw XGetImage ZPixmap bytes into a PIL RGB Image."""
    buf = bytes(data)
    if depth in (24, 32):
        if byte_order == X.LSBFirst:
            raw_mode = "BGRX" if red_mask == 0xFF0000 and blue_mask == 0x0000FF else "RGBX"
        else:
            raw_mode = "XRGB" if red_mask == 0xFF0000 and blue_mask == 0x0000FF else "XBGR"
        return PILImage.frombytes("RGB", (width, height), buf, "raw", raw_mode)
    if depth == 16:
        raw_mode = "BGR;16" if byte_order == X.LSBFirst else "RGB;16"
        return PILImage.frombytes("RGB", (width, height), buf, "raw", raw_mode)
    raise BackendError(f"Unsupported X11 screen depth: {depth}")


@dataclass
class _LedgerEntry:
    kind: InputKind
    detail: int
    ts: float


class InjectionLedger:
    """Thread-safe short-lived ledger of events injected by THIS process."""

    def __init__(
        self,
        ttl: float = _LEDGER_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: deque[_LedgerEntry] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - self._ttl
        while self._entries and self._entries[0].ts < cutoff:
            self._entries.popleft()

    def record(self, kind: InputKind, detail: int = 0) -> None:
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._entries.append(_LedgerEntry(kind=kind, detail=detail, ts=now))

    def consume(self, kind: InputKind, detail: int = 0) -> bool:
        """Consume the oldest matching unexpired entry; return True if matched."""
        now = self._clock()
        with self._lock:
            self._prune(now)
            for idx, entry in enumerate(self._entries):
                if entry.kind == kind and (kind == "move" or entry.detail == detail):
                    del self._entries[idx]
                    return True
            return False

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def classify_raw_event(
    sourceid: int,
    kind: InputKind,
    detail: int,
    xtest_ids: set[int],
    ledger: InjectionLedger,
) -> Literal["self", "other-agent", "user"]:
    """Classify an XInput2 raw event as 'self', 'other-agent', or 'user'."""
    if sourceid in xtest_ids:
        if ledger.consume(kind, detail):
            return "self"
        return "other-agent"
    return "user"


def normalize_displays(raw_monitors: list[dict[str, Any]]) -> tuple[list[Display], tuple[int, int]]:
    """Convert raw monitor dicts into Display objects shifted to main display origin."""
    if not raw_monitors:
        return [], (0, 0)
    primary_idx = next((i for i, m in enumerate(raw_monitors) if m.get("primary")), 0)
    ox = int(raw_monitors[primary_idx]["x"])
    oy = int(raw_monitors[primary_idx]["y"])
    out: list[Display] = []
    for i, m in enumerate(raw_monitors):
        out.append(
            Display(
                id=str(m["id"]),
                x=int(m["x"]) - ox,
                y=int(m["y"]) - oy,
                width=int(m["width"]),
                height=int(m["height"]),
                scale=float(m.get("scale", 1.0)),
                main=(i == primary_idx),
            )
        )
    return out, (ox, oy)


def find_desktop_file(name: str, search_dirs: list[Path] | None = None) -> tuple[str, Path] | None:
    """Locate a .desktop entry matching `name` (by desktop ID/stem or Name=).

    Returns (desktop_id, path) or None.
    """
    needle = name.strip().casefold()
    if not needle:
        return None
    if search_dirs is None:
        dirs: list[Path] = []
        data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
        dirs.append(Path(data_home) / "applications")
        data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
        for d in data_dirs.split(":"):
            if d:
                dirs.append(Path(d) / "applications")
    else:
        dirs = search_dirs

    name_match: tuple[str, Path] | None = None
    for base in dirs:
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.glob("*.desktop"))
        except OSError:
            continue
        for path in entries:
            desktop_id = path.name
            stem = path.stem.casefold()
            if needle == stem or needle == desktop_id.casefold():
                return desktop_id, path
            if name_match is None:
                entry_name = _read_desktop_field(path, "Name")
                if entry_name and entry_name.casefold() == needle:
                    name_match = (desktop_id, path)
    return name_match


def _read_desktop_field(path: Path, key: str) -> str | None:
    """Read a key from the [Desktop Entry] section of a .desktop file."""
    in_section = False
    prefix = f"{key}="
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_section = line == "[Desktop Entry]"
            continue
        if in_section and line.startswith(prefix):
            return line[len(prefix) :].strip()
    return None


def parse_desktop_exec(exec_line: str) -> list[str]:
    """Parse a .desktop Exec= value into argv, stripping freedesktop field codes."""
    tokens = shlex.split(exec_line)
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) == 2 and tok[0] == "%" and tok[1] in "fFuUdDnNickvm":
            continue
        cleaned.append(tok.replace("%%", "%"))
    return cleaned


def _check_dbus_screensaver() -> bool | None:
    """Query org.freedesktop.ScreenSaver GetActive over D-Bus.

    Returns True/False if answered, or None if unavailable.
    """
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return None
    dbus_send = shutil.which("dbus-send")
    if not dbus_send:
        return None
    try:
        res = subprocess.run(
            [
                dbus_send,
                "--session",
                "--print-reply=literal",
                "--dest=org.freedesktop.ScreenSaver",
                "/org/freedesktop/ScreenSaver",
                "org.freedesktop.ScreenSaver.GetActive",
            ],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    out = res.stdout.strip().lower()
    if "boolean true" in out or out == "true":
        return True
    if "boolean false" in out or out == "false":
        return False
    return None


class _XScreenSaverInfo(ctypes.Structure):
    _fields_ = [
        ("window", ctypes.c_ulong),
        ("state", ctypes.c_int),
        ("kind", ctypes.c_int),
        ("til_or_since", ctypes.c_ulong),
        ("idle", ctypes.c_ulong),
        ("eventMask", ctypes.c_ulong),
    ]


class _XScreenSaverProbe:
    """Optional ctypes wrapper around libXss (MIT-SCREEN-SAVER)."""

    _SCREEN_SAVER_ON = 1

    def __init__(self, display_name: str | None) -> None:
        self._display_name = display_name
        self._libx11: Any = None
        self._libxss: Any = None
        self.available = False
        try:
            self._libx11 = ctypes.cdll.LoadLibrary("libX11.so.6")
            self._libxss = ctypes.cdll.LoadLibrary("libXss.so.1")
            self._libx11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            self._libx11.XOpenDisplay.restype = ctypes.c_void_p
            self._libx11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            self._libx11.XDefaultRootWindow.restype = ctypes.c_ulong
            self._libx11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            self._libx11.XFree.argtypes = [ctypes.c_void_p]
            self._libxss.XScreenSaverQueryExtension.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
            ]
            self._libxss.XScreenSaverQueryExtension.restype = ctypes.c_int
            self._libxss.XScreenSaverAllocInfo.argtypes = []
            self._libxss.XScreenSaverAllocInfo.restype = ctypes.POINTER(_XScreenSaverInfo)
            self._libxss.XScreenSaverQueryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(_XScreenSaverInfo),
            ]
            self._libxss.XScreenSaverQueryInfo.restype = ctypes.c_int
            self.available = self._query_state() is not None
        except OSError:
            self.available = False

    def _query_state(self) -> int | None:
        if self._libx11 is None or self._libxss is None:
            return None
        name_b = self._display_name.encode() if self._display_name else None
        dpy = self._libx11.XOpenDisplay(name_b)
        if not dpy:
            return None
        info = None
        try:
            ev_base = ctypes.c_int()
            err_base = ctypes.c_int()
            if not self._libxss.XScreenSaverQueryExtension(
                dpy, ctypes.byref(ev_base), ctypes.byref(err_base)
            ):
                return None
            info = self._libxss.XScreenSaverAllocInfo()
            if not info:
                return None
            root = self._libx11.XDefaultRootWindow(dpy)
            if not self._libxss.XScreenSaverQueryInfo(dpy, root, info):
                return None
            return int(info.contents.state)
        finally:
            if info:
                self._libx11.XFree(info)
            self._libx11.XCloseDisplay(dpy)

    def is_locked(self) -> bool | None:
        state = self._query_state()
        if state is None:
            return None
        return state == self._SCREEN_SAVER_ON


def _try_import_pyatspi() -> Any | None:
    try:
        import pyatspi  # type: ignore[import-not-found]
        return pyatspi
    except Exception:
        return None


def _atspi_password_focused(pyatspi_mod: Any) -> bool:
    """Return True if the currently focused AT-SPI element is a password field."""
    if pyatspi_mod is None:
        return False
    try:
        desktop = pyatspi_mod.Registry.getDesktop(0)
        for app in desktop:
            if app is None:
                continue
            for win in app:
                if win is None:
                    continue
                if _walk_focused_password(win, pyatspi_mod, depth=0):
                    return True
    except Exception:
        return False
    return False


def _walk_focused_password(node: Any, pyatspi_mod: Any, depth: int) -> bool:
    if depth > 12:
        return False
    try:
        state = node.getState()
        if state.contains(pyatspi_mod.STATE_FOCUSED):
            return node.getRole() == pyatspi_mod.ROLE_PASSWORD_TEXT
        for i in range(node.childCount):
            child = node.getChildAtIndex(i)
            if child is not None and _walk_focused_password(child, pyatspi_mod, depth + 1):
                return True
    except Exception:
        return False
    return False


# ---------------------------------------------------------------- backend
class LinuxX11Backend:
    """X11 implementation of `cu.backends.base.Backend`."""

    name: str = "linux-x11"

    def __init__(
        self,
        display_name: str | None = None,
        *,
        _display: Any | None = None,
        _mon_display_factory: Callable[[], Any] | None = None,
        _ledger_ttl: float = _LEDGER_TTL,
        _remap_settle_s: float = _REMAP_SETTLE_S,
        _enable_xss_probe: bool = True,
    ) -> None:
        self._display_name = display_name
        self._xlock = threading.RLock()
        self._state_lock = threading.Lock()
        self._display = _display if _display is not None else xdisplay.Display(display_name)
        self._root = self._display.screen().root
        self._mon_display_factory = _mon_display_factory or (
            lambda: xdisplay.Display(self._display_name)
        )
        self._remap_settle_s = _remap_settle_s

        self._atom_net_active = self._display.intern_atom("_NET_ACTIVE_WINDOW")
        self._atom_net_wm_name = self._display.intern_atom("_NET_WM_NAME")
        self._atom_utf8 = self._display.intern_atom("UTF8_STRING")
        self._atom_clipboard = self._display.intern_atom("CLIPBOARD")

        self._ledger = InjectionLedger(ttl=_ledger_ttl)
        self._xtest_ids: set[int] = set()
        self._master_ids: set[int] = set()
        self._clipboard_count = 0
        self._front_cache: tuple[float, str, str] | None = None
        self._origin: tuple[int, int] = (0, 0)

        self._on_input: OnInput | None = None
        self._mon_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._mon_ready = threading.Event()
        self._monitor_alive = False
        self._xinput_ok = bool(self._display.has_extension("XInputExtension"))
        self._xfixes_ok = bool(self._display.has_extension("XFIXES"))
        self._randr_ok = bool(self._display.has_extension("RANDR"))
        self._xtest_ok = bool(self._display.has_extension("XTEST"))
        self._pyatspi = _try_import_pyatspi()
        self._xss = _XScreenSaverProbe(display_name) if _enable_xss_probe else None
        self._dbus_lock_ok = _check_dbus_screensaver() is not None

        # Initialize display origin
        try:
            self.displays()
        except Exception:
            self._origin = (0, 0)

    # ------------------------------------------------------------ lifecycle
    def start(self, on_input: OnInput) -> None:
        """Start the XInput2 + XFixes monitor thread and wait briefly until subscribed."""
        if self._mon_thread is not None and self._mon_thread.is_alive():
            self._on_input = on_input
            return
        self._on_input = on_input
        self._stop_event.clear()
        self._mon_ready.clear()
        self._mon_thread = threading.Thread(
            target=self._monitor_loop,
            daemon=True,
            name="x11-input-monitor",
        )
        self._mon_thread.start()
        self._mon_ready.wait(timeout=2.0)

    def close(self) -> None:
        """Stop the monitor thread and close X11 connections."""
        self._stop_event.set()
        if self._mon_thread is not None:
            self._mon_thread.join(timeout=2.0)
            self._mon_thread = None
        with self._xlock:
            try:
                self._display.close()
            except Exception:
                pass

    def input_monitor_alive(self) -> bool:
        return (
            self._monitor_alive
            and self._mon_thread is not None
            and self._mon_thread.is_alive()
        )

    def run_main_loop(self, keep_running: Callable[[], bool]) -> None:
        while keep_running():
            time.sleep(0.1)

    def capabilities(self) -> Capabilities:
        notes: list[str] = [
            "Input attribution uses XInput2 raw events; events from XTEST slave devices "
            "are matched against an in-process injection ledger to separate self from other-agent.",
        ]
        if self._pyatspi is not None:
            notes.append(
                "secure_input() heuristic: True if XGrabKeyboard returns AlreadyGrabbed "
                "(or grab fails) or focused AT-SPI element has ROLE_PASSWORD_TEXT."
            )
        else:
            notes.append(
                "secure_input() heuristic: True if XGrabKeyboard on root returns AlreadyGrabbed "
                "(or grab fails); pyatspi is not installed so unfocused-grab password fields "
                "cannot be inspected via AT-SPI."
            )
        detect_lock = self._dbus_lock_ok or bool(self._xss and self._xss.available)
        if self._dbus_lock_ok:
            notes.append("locked() uses D-Bus org.freedesktop.ScreenSaver.GetActive.")
        elif self._xss and self._xss.available:
            notes.append("locked() uses XScreenSaver extension (MIT-SCREEN-SAVER).")
        else:
            notes.append(
                "locked() unavailable: neither D-Bus org.freedesktop.ScreenSaver nor "
                "XScreenSaver extension responded; returns False."
            )
        if not self._xfixes_ok:
            notes.append("XFixes unavailable: clipboard_change_count() will stay 0.")
        return Capabilities(
            observe_user_input=self._xinput_ok,
            detect_other_agents=self._xinput_ok and self._xtest_ok,
            detect_secure_input=True,
            detect_lock=detect_lock,
            multi_display=self._randr_ok,
            accessibility=self._pyatspi is not None,
            notes=notes,
        )

    # ------------------------------------------------------------ monitor thread
    def _query_device_roles(self, disp: Any) -> tuple[set[int], set[int]]:
        """Return (xtest_slave_ids, master_ids) from XInput2 XIQueryDevice."""
        xtest_ids: set[int] = set()
        master_ids: set[int] = set()
        try:
            reply = disp.xinput_query_device(xinput.AllDevices)
        except Exception:
            return xtest_ids, master_ids
        master_uses = {
            getattr(xinput, "MasterPointer", 1),
            getattr(xinput, "MasterKeyboard", 2),
        }
        for dev in getattr(reply, "devices", ()):
            dev_id = int(dev.deviceid)
            use = getattr(dev, "use", None)
            if use in master_uses:
                master_ids.add(dev_id)
            name = decode_x_bytes(getattr(dev, "name", ""))
            if "xtest" in name.lower():
                xtest_ids.add(dev_id)
        return xtest_ids, master_ids

    def _subscribe_monitor(self, mon: Any) -> tuple[Any, Any, list[Any]]:
        """Subscribe to XInput2 raw events and XFixes CLIPBOARD on `mon`."""
        mon_root = mon.screen().root
        if not mon.has_extension("XInputExtension"):
            raise BackendError("XInput2 extension not available")
        mon.xinput_query_version()
        xtest_ids, master_ids = self._query_device_roles(mon)
        with self._state_lock:
            self._xtest_ids = xtest_ids
            self._master_ids = master_ids
        # Select on AllDevices: HierarchyChangedMask is only valid on AllDevices per XI2 spec,
        # and slave events carry the slave deviceid (XTEST vs physical) even when xXIRawEvent
        # has no wire sourceid field. Master duplicates are filtered via _master_ids.
        xi_mask = (
            xinput.RawKeyPressMask
            | xinput.RawButtonPressMask
            | xinput.RawMotionMask
            | xinput.HierarchyChangedMask
        )
        mon_root.xinput_select_events([(xinput.AllDevices, xi_mask)])

        clip_atom = mon.intern_atom("CLIPBOARD")
        xfixes_ev_types: list[Any] = []
        if mon.has_extension("XFIXES"):
            try:
                mon.xfixes_query_version()
                if hasattr(mon_root, "xfixes_select_selection_input"):
                    mon_root.xfixes_select_selection_input(
                        clip_atom, xfixes.XFixesSetSelectionOwnerNotifyMask
                    )
                else:
                    mon.xfixes_select_selection_input(
                        mon_root, clip_atom, xfixes.XFixesSetSelectionOwnerNotifyMask
                    )
                ext_ev = getattr(mon, "extension_event", None)
                for attr in ("SetSelectionOwnerNotify", "XFixesSelectionNotify", "SelectionNotify"):
                    code = getattr(ext_ev, attr, None)
                    if code is not None and code not in xfixes_ev_types:
                        xfixes_ev_types.append(code)
            except Exception:
                xfixes_ev_types = []
        mon.sync()
        return mon_root, clip_atom, xfixes_ev_types

    def _monitor_loop(self) -> None:
        mon = None
        try:
            mon = self._mon_display_factory()
            mon_root, clip_atom, xfixes_ev_types = self._subscribe_monitor(mon)
            self._monitor_alive = True
            self._mon_ready.set()

            fd = mon.fileno()
            while not self._stop_event.is_set():
                if not mon.pending_events():
                    ready, _, _ = select.select([fd], [], [], 0.1)
                    if not ready:
                        continue
                while mon.pending_events() and not self._stop_event.is_set():
                    ev = mon.next_event()
                    self._handle_monitor_event(mon, mon_root, clip_atom, xfixes_ev_types, ev)
        except Exception:
            self._monitor_alive = False
            self._mon_ready.set()
        finally:
            self._monitor_alive = False
            if mon is not None:
                try:
                    mon.close()
                except Exception:
                    pass

    @staticmethod
    def _is_xfixes_selection_event(ev: Any, xfixes_ev_types: list[Any]) -> bool:
        ev_type = getattr(ev, "type", None)
        ev_sub = getattr(ev, "sub_code", None)
        for code in xfixes_ev_types:
            if isinstance(code, tuple) and len(code) == 2:
                if ev_type == code[0] and (ev_sub is None or ev_sub == code[1]):
                    return True
            elif ev_type == code:
                return True
        cls = getattr(xfixes, "SetSelectionOwnerNotify", None)
        if isinstance(cls, type) and isinstance(ev, cls):
            return True
        return False

    @staticmethod
    def _parse_raw_event_data(data: Any) -> tuple[int, int, int] | None:
        """Return (deviceid, sourceid, detail) from an XInput2 raw event payload."""
        if isinstance(data, (bytes, bytearray)):
            if len(data) < 12:
                return None
            deviceid, _ts, detail, sourceid = struct.unpack_from("<HIIH", data, 0)
            return int(deviceid), int(sourceid), int(detail)
        if isinstance(data, dict):
            return (
                int(data.get("deviceid", 0)),
                int(data.get("sourceid", 0)),
                int(data.get("detail", 0)),
            )
        deviceid = getattr(data, "deviceid", None)
        detail = getattr(data, "detail", None)
        if deviceid is None and detail is None:
            return None
        return (
            int(deviceid or 0),
            int(getattr(data, "sourceid", 0) or 0),
            int(detail or 0),
        )

    def _handle_monitor_event(
        self,
        mon: Any,
        mon_root: Any,
        clip_atom: Any,
        xfixes_ev_types: list[Any],
        ev: Any,
    ) -> None:
        # XFixes CLIPBOARD owner change
        if self._is_xfixes_selection_event(ev, xfixes_ev_types):
            if getattr(ev, "selection", None) == clip_atom:
                with self._state_lock:
                    self._clipboard_count += 1
            return

        # XInput2 GenericEvent
        evtype = getattr(ev, "evtype", None)
        if evtype is None:
            return
        if evtype == xinput.HierarchyChanged:
            xtest_ids, master_ids = self._query_device_roles(mon)
            with self._state_lock:
                self._xtest_ids = xtest_ids
                self._master_ids = master_ids
            return

        data = getattr(ev, "data", None)
        if data is None:
            return
        parsed = self._parse_raw_event_data(data)
        if parsed is None:
            return
        deviceid, sourceid, detail = parsed

        with self._state_lock:
            xtest_ids = set(self._xtest_ids)
            master_ids = set(self._master_ids)

        # Ignore master-device raw events: subscribing to AllDevices delivers both the
        # master event and the originating slave event (XTEST vs physical), so skipping
        # master IDs prevents duplicates and preserves the exact slave device ID.
        if deviceid in master_ids:
            return
        effective_dev = sourceid if sourceid else deviceid

        kind: InputKind
        pos: tuple[int, int] | None = None

        if evtype == xinput.RawKeyPress:
            kind = "key"
        elif evtype == xinput.RawButtonPress:
            kind = "scroll" if detail in _SCROLL_BUTTONS else "click"
            pos = self._pointer_int_on(mon_root)
        elif evtype == xinput.RawMotion:
            kind = "move"
            detail = 0
            pos = self._pointer_int_on(mon_root)
        else:
            return

        who = classify_raw_event(effective_dev, kind, detail, xtest_ids, self._ledger)
        if who == "self":
            return
        cb = self._on_input
        if cb is not None:
            try:
                cb(who, kind, pos)
            except Exception:
                pass

    def _pointer_int_on(self, root_win: Any) -> tuple[int, int] | None:
        try:
            qp = root_win.query_pointer()
            ox, oy = self._origin
            return (int(qp.root_x) - ox, int(qp.root_y) - oy)
        except Exception:
            return None

    # ------------------------------------------------------------ screen
    def displays(self) -> list[Display]:
        with self._xlock:
            raw = self._query_randr_monitors()
            if not raw:
                scr = self._display.screen()
                raw = [
                    {
                        "id": "screen-0",
                        "x": 0,
                        "y": 0,
                        "width": int(scr.width_in_pixels),
                        "height": int(scr.height_in_pixels),
                        "primary": True,
                        "scale": 1.0,
                    }
                ]
            result, origin = normalize_displays(raw)
            self._origin = origin
            return result

    def _query_randr_monitors(self) -> list[dict[str, Any]]:
        if not self._randr_ok:
            return []
        # Prefer RandR 1.5 get_monitors if available in python-xlib
        get_mons = getattr(self._root, "xrandr_get_monitors", None) or getattr(
            self._root, "randr_get_monitors", None
        )
        if get_mons is not None:
            try:
                reply = get_mons(True)
                mons = getattr(reply, "monitors", None) or []
                out: list[dict[str, Any]] = []
                for idx, m in enumerate(mons):
                    name_atom = getattr(m, "name", 0)
                    name = (
                        self._display.get_atom_name(name_atom)
                        if name_atom
                        else f"monitor-{idx}"
                    )
                    out.append(
                        {
                            "id": str(name),
                            "x": int(m.x),
                            "y": int(m.y),
                            "width": int(m.width_in_pixels),
                            "height": int(m.height_in_pixels),
                            "primary": bool(getattr(m, "primary", False)),
                            "scale": 1.0,
                        }
                    )
                if out:
                    return out
            except Exception:
                pass

        # Fallback: RandR 1.2+ screen resources -> outputs -> CRTCs
        try:
            if hasattr(randr, "get_screen_resources_current"):
                res = randr.get_screen_resources_current(self._root)
            else:
                res = randr.get_screen_resources(self._root)
            primary_out = 0
            if hasattr(randr, "get_output_primary"):
                try:
                    primary_out = int(randr.get_output_primary(self._root).output)
                except Exception:
                    primary_out = 0
            out = []
            for output in getattr(res, "outputs", ()):
                info = randr.get_output_info(self._display, output, res.config_timestamp)
                if not getattr(info, "crtc", 0):
                    continue
                crtc = randr.get_crtc_info(self._display, info.crtc, res.config_timestamp)
                if int(crtc.width) <= 0 or int(crtc.height) <= 0:
                    continue
                name = decode_x_bytes(getattr(info, "name", "")) or f"output-{output}"
                out.append(
                    {
                        "id": name,
                        "x": int(crtc.x),
                        "y": int(crtc.y),
                        "width": int(crtc.width),
                        "height": int(crtc.height),
                        "primary": (int(output) == primary_out),
                        "scale": 1.0,
                    }
                )
            return out
        except Exception:
            return []

    def capture(self, display_id: str | None = None) -> Image:
        disps = self.displays()
        target: Display | None = None
        if display_id is None:
            target = next((d for d in disps if d.main), disps[0] if disps else None)
        else:
            target = next((d for d in disps if d.id == display_id), None)
        if target is None:
            raise BackendError(f"Unknown display: {display_id!r}")

        ox, oy = self._origin
        rx = target.x + ox
        ry = target.y + oy
        with self._xlock:
            scr = self._display.screen()
            try:
                raw = self._root.get_image(
                    rx, ry, target.width, target.height, X.ZPixmap, 0xFFFFFFFF
                )
            except Exception as exc:
                raise BackendError(f"XGetImage failed: {exc}") from exc
            byte_order = getattr(self._display.display, "info", None)
            order = getattr(byte_order, "image_byte_order", X.LSBFirst)
            red_mask, green_mask, blue_mask = self._root_visual_masks(scr)
            return decode_ximage(
                raw.data,
                target.width,
                target.height,
                int(getattr(raw, "depth", scr.root_depth)),
                order,
                red_mask,
                green_mask,
                blue_mask,
            )

    def _root_visual_masks(self, scr: Any) -> tuple[int, int, int]:
        root_vid = getattr(scr, "root_visual", None)
        for depth_info in getattr(scr, "allowed_depths", ()):
            for vis in getattr(depth_info, "visuals", ()):
                if getattr(vis, "visual_id", None) == root_vid:
                    return int(vis.red_mask), int(vis.green_mask), int(vis.blue_mask)
        return 0xFF0000, 0x00FF00, 0x0000FF

    def pointer(self) -> tuple[float, float]:
        with self._xlock:
            qp = self._root.query_pointer()
            ox, oy = self._origin
            return float(qp.root_x - ox), float(qp.root_y - oy)

    # ------------------------------------------------------------ state
    def _read_front_from_server(self) -> tuple[str, str]:
        with self._xlock:
            win = self._active_window()
            if win is None:
                app, title = "", ""
            else:
                app, title = self._window_app_and_title(win)
            self._front_cache = (time.monotonic(), app, title)
            return app, title

    def _active_window(self) -> Any | None:
        try:
            prop = self._root.get_full_property(self._atom_net_active, X.AnyPropertyType)
            if prop and prop.value and int(prop.value[0]) != 0:
                return self._display.create_resource_object("window", int(prop.value[0]))
        except Exception:
            pass

        # Fallback for environments without an EWMH window manager (e.g. bare Xvfb)
        try:
            focus = self._display.get_input_focus().focus
        except Exception:
            return None
        if not hasattr(focus, "id") or focus.id in (X.NONE, X.PointerRoot, self._root.id):
            return None
        cur = focus
        for _ in range(32):
            try:
                if cur.get_wm_class() or self._window_title(cur):
                    return cur
                parent = cur.query_tree().parent
                if not parent or parent.id in (0, self._root.id):
                    return cur
                cur = parent
            except Exception:
                return cur
        return cur

    def _window_title(self, win: Any) -> str:
        try:
            prop = win.get_full_property(self._atom_net_wm_name, self._atom_utf8)
            if prop and prop.value:
                return decode_x_bytes(prop.value)
        except Exception:
            pass
        try:
            name = win.get_wm_name()
            if name:
                return decode_x_bytes(name)
        except Exception:
            pass
        return ""

    def _window_app_and_title(self, win: Any) -> tuple[str, str]:
        title = self._window_title(win)
        app = ""
        try:
            wm_class = win.get_wm_class()
            if wm_class:
                instance, cls = wm_class
                app = decode_x_bytes(cls) or decode_x_bytes(instance)
        except Exception:
            pass
        if not app and title:
            app = title
        return app, title

    def front(self) -> tuple[str, str]:
        cache = self._front_cache
        if cache is not None and (time.monotonic() - cache[0]) < _FRONT_CACHE_TTL:
            return cache[1], cache[2]
        return self._read_front_from_server()

    def front_verified(self) -> str:
        """Re-read the active window directly from the X server, bypassing any cache."""
        app, _ = self._read_front_from_server()
        return app

    def clipboard_change_count(self) -> int:
        with self._state_lock:
            return self._clipboard_count

    def secure_input(self) -> bool:
        """Fail-closed check: active keyboard grab OR AT-SPI password field."""
        with self._xlock:
            try:
                status = self._root.grab_keyboard(
                    False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime
                )
            except Exception:
                return True
            if status == X.GrabSuccess:
                try:
                    self._display.ungrab_keyboard(X.CurrentTime)
                    self._display.sync()
                except Exception:
                    return True
            else:
                return True
        if self._pyatspi is not None and _atspi_password_focused(self._pyatspi):
            return True
        return False

    def locked(self) -> bool:
        dbus_res = _check_dbus_screensaver()
        if dbus_res is not None:
            self._dbus_lock_ok = True
            return dbus_res
        if self._xss is not None:
            xss_res = self._xss.is_locked()
            if xss_res is not None:
                return xss_res
        return False

    def _modifier_keycodes(self) -> list[int]:
        mapping = self._display.get_modifier_mapping()
        codes: list[int] = []
        for row_idx in _HELD_MOD_ROWS:
            if row_idx < len(mapping):
                for kc in mapping[row_idx]:
                    if kc and kc not in codes:
                        codes.append(int(kc))
        return codes

    def _pressed_modifier_keycodes(self) -> list[int]:
        keymap = self._display.query_keymap()
        pressed: list[int] = []
        for kc in self._modifier_keycodes():
            byte_idx = kc >> 3
            if byte_idx < len(keymap) and (keymap[byte_idx] & (1 << (kc & 7))):
                pressed.append(kc)
        return pressed

    def modifiers_held(self) -> bool:
        with self._xlock:
            return bool(self._pressed_modifier_keycodes())

    # ------------------------------------------------------------ injection
    @contextmanager
    def _without_modifiers(self) -> Iterator[None]:
        """Temporarily release held Shift/Ctrl/Alt/Super keys so mouse events carry no modifiers."""
        held = self._pressed_modifier_keycodes()
        if held:
            for kc in held:
                xtest.fake_input(self._display, X.KeyRelease, detail=kc)
            self._display.sync()
        try:
            yield
        finally:
            if held:
                for kc in held:
                    self._ledger.record("key", kc)
                    xtest.fake_input(self._display, X.KeyPress, detail=kc)
                self._display.sync()

    def _to_root_xy(self, x: float, y: float) -> tuple[int, int]:
        ox, oy = self._origin
        return int(round(x)) + ox, int(round(y)) + oy

    def _move_if_needed(self, rx: int, ry: int) -> None:
        qp = self._root.query_pointer()
        if int(qp.root_x) != rx or int(qp.root_y) != ry:
            self._ledger.record("move", 0)
            xtest.fake_input(self._display, X.MotionNotify, x=rx, y=ry)

    def mouse(
        self,
        kind: MouseKind,
        x: float,
        y: float,
        button: Button = "left",
        clicks: int = 1,
    ) -> None:
        if button not in _BUTTON_MAP:
            raise BackendError(f"Unsupported mouse button: {button!r}")
        btn = _BUTTON_MAP[button]
        rx, ry = self._to_root_xy(x, y)
        with self._xlock, self._without_modifiers():
            if kind in ("move", "drag"):
                self._ledger.record("move", 0)
                xtest.fake_input(self._display, X.MotionNotify, x=rx, y=ry)
            elif kind == "down":
                self._move_if_needed(rx, ry)
                self._ledger.record("click", btn)
                xtest.fake_input(self._display, X.ButtonPress, detail=btn)
            elif kind == "up":
                self._move_if_needed(rx, ry)
                xtest.fake_input(self._display, X.ButtonRelease, detail=btn)
            else:
                raise BackendError(f"Unsupported mouse kind: {kind!r}")
            self._display.sync()

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        rx, ry = self._to_root_xy(x, y)
        with self._xlock, self._without_modifiers():
            self._move_if_needed(rx, ry)
            if dy != 0:
                btn = 4 if dy > 0 else 5
                for _ in range(abs(dy)):
                    self._ledger.record("scroll", btn)
                    xtest.fake_input(self._display, X.ButtonPress, detail=btn)
                    xtest.fake_input(self._display, X.ButtonRelease, detail=btn)
            if dx != 0:
                btn = 6 if dx > 0 else 7
                for _ in range(abs(dx)):
                    self._ledger.record("scroll", btn)
                    xtest.fake_input(self._display, X.ButtonPress, detail=btn)
                    xtest.fake_input(self._display, X.ButtonRelease, detail=btn)
            self._display.sync()

    def _resolve_key_to_keycode(self, name: str) -> int:
        low = name.strip().lower()
        low = MOD_ALIASES.get(low, low)
        if low == "fn":
            raise BackendError("Modifier 'fn' is not supported on X11")
        if low in _MOD_NAME_TO_KEYSYM:
            ks = XK.string_to_keysym(_MOD_NAME_TO_KEYSYM[low])
        elif low in _KEY_NAME_TO_KEYSYM:
            ks = XK.string_to_keysym(_KEY_NAME_TO_KEYSYM[low])
        elif len(name) == 1:
            ks = char_to_keysym(name)
        else:
            raise KeyError(name)
        kc = int(self._display.keysym_to_keycode(ks))
        if kc == 0:
            raise BackendError(f"Key {name!r} (keysym {ks:#x}) is not mapped on the active X11 layout")
        return kc

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        del mods  # X11 server tracks modifier state from modifier key transitions.
        with self._xlock:
            kc = self._resolve_key_to_keycode(name)
            if down:
                self._ledger.record("key", kc)
                xtest.fake_input(self._display, X.KeyPress, detail=kc)
            else:
                xtest.fake_input(self._display, X.KeyRelease, detail=kc)
            self._display.sync()

    def _find_in_keymap(
        self, keysym: int, ch: str
    ) -> tuple[int, bool, list[Any], int] | tuple[None, bool, list[Any], int]:
        """Search active X11 keyboard mapping for `keysym`.

        Returns (keycode_or_None, need_shift, full_mapping, min_keycode).
        """
        min_kc = int(self._display.display.info.min_keycode)
        max_kc = int(self._display.display.info.max_keycode)
        mapping = self._display.get_keyboard_mapping(min_kc, max_kc - min_kc + 1)

        # Pass 1: unshifted (level 0)
        for idx, row in enumerate(mapping):
            if row and int(row[0]) == keysym:
                return min_kc + idx, False, mapping, min_kc
        # Pass 2: shifted (level 1)
        for idx, row in enumerate(mapping):
            if len(row) > 1 and int(row[1]) == keysym:
                return min_kc + idx, True, mapping, min_kc
        # Pass 3: XKB implicit uppercase (row = [lower, 0, ...])
        if ch.isupper() and ch.lower() != ch:
            lower_ks = char_to_keysym(ch.lower())
            for idx, row in enumerate(mapping):
                if row and int(row[0]) == lower_ks and (len(row) == 1 or int(row[1]) == 0):
                    return min_kc + idx, True, mapping, min_kc
        return None, False, mapping, min_kc

    def _find_spare_keycode(self, mapping: list[Any], min_kc: int) -> int:
        for idx in range(len(mapping) - 1, -1, -1):
            row = mapping[idx]
            if not row or all(int(sym) == 0 for sym in row):
                return min_kc + idx
        return min_kc + len(mapping) - 1

    def _tap_keycode(self, kc: int, need_shift: bool = False) -> None:
        shift_kc = 0
        if need_shift:
            shift_kc = int(self._display.keysym_to_keycode(XK.XK_Shift_L))
            if shift_kc == 0:
                raise BackendError("Shift_L keycode not found on active X11 layout")
            self._ledger.record("key", shift_kc)
            xtest.fake_input(self._display, X.KeyPress, detail=shift_kc)
        try:
            self._ledger.record("key", kc)
            xtest.fake_input(self._display, X.KeyPress, detail=kc)
            xtest.fake_input(self._display, X.KeyRelease, detail=kc)
        finally:
            if shift_kc:
                xtest.fake_input(self._display, X.KeyRelease, detail=shift_kc)
        self._display.sync()

    def type_char(self, ch: str) -> None:
        if len(ch) != 1:
            raise ValueError(f"type_char expects a single character, got {ch!r}")
        with self._xlock:
            if ch in ("\n", "\r"):
                kc = self._resolve_key_to_keycode("return")
                self._tap_keycode(kc, need_shift=False)
                return
            if ch == "\t":
                kc = self._resolve_key_to_keycode("tab")
                self._tap_keycode(kc, need_shift=False)
                return

            keysym = char_to_keysym(ch)
            kc, need_shift, mapping, min_kc = self._find_in_keymap(keysym, ch)
            if kc is not None:
                self._tap_keycode(kc, need_shift=need_shift)
                return

            # Character is not on the active layout: temporarily remap a spare keycode
            spare_kc = self._find_spare_keycode(mapping, min_kc)
            orig_row = tuple(int(s) for s in mapping[spare_kc - min_kc])
            self._display.change_keyboard_mapping(spare_kc, [(keysym, keysym)])
            self._display.sync()
            try:
                self._tap_keycode(spare_kc, need_shift=False)
                if self._remap_settle_s > 0:
                    time.sleep(self._remap_settle_s)
            finally:
                self._display.change_keyboard_mapping(spare_kc, [orig_row])
                self._display.sync()

    # ------------------------------------------------------------ apps & notify
    def open_app(self, name: str) -> None:
        cleaned = name.strip()
        if not cleaned:
            raise BackendError("Application name must not be empty")

        found = find_desktop_file(cleaned)
        if found is not None:
            desktop_id, desktop_path = found
            gtk_launch = shutil.which("gtk-launch")
            if gtk_launch:
                try:
                    subprocess.Popen(
                        [gtk_launch, desktop_id],
                        start_new_session=True,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except OSError as exc:
                    raise BackendError(f"Failed to launch {desktop_id}: {exc}") from exc
            exec_line = _read_desktop_field(desktop_path, "Exec")
            if exec_line:
                argv = parse_desktop_exec(exec_line)
                if argv:
                    try:
                        subprocess.Popen(
                            argv,
                            start_new_session=True,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        return
                    except OSError as exc:
                        raise BackendError(f"Failed to launch {argv[0]}: {exc}") from exc

        exe = shutil.which(cleaned) or shutil.which(cleaned.lower())
        if exe:
            try:
                subprocess.Popen(
                    [exe],
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError as exc:
                raise BackendError(f"Failed to launch {exe}: {exc}") from exc

        raise BackendError(f"Application not found: {name!r}")

    def notify(self, text: str) -> None:
        notify_send = shutil.which("notify-send")
        if not notify_send:
            return
        try:
            subprocess.Popen(
                [notify_send, "--", "Computer Use", text],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
