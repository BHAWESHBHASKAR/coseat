"""Win32 backend for an interactive Windows 10 (1703+) or Windows 11 desktop."""

from __future__ import annotations

import ctypes as c
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from queue import Empty, SimpleQueue
from typing import Literal

from PIL import Image

from .base import (
    AccessibilityUnavailable,
    MOD_ALIASES, MODIFIERS, BackendError, Button, Capabilities, Display,
    InputKind, MouseKind, OnInput, Who,
)

# Win32 LONG/DWORD are 32 bits even when the host's C long is 64 bits.
WORD, DWORD, LONG = c.c_uint16, c.c_uint32, c.c_int32
HANDLE, WPARAM, LPARAM = c.c_void_p, c.c_size_t, c.c_ssize_t
BOOL, UINT = c.c_int32, c.c_uint32
P, WSTR = c.POINTER, c.c_wchar_p
CALLBACK = getattr(c, "WINFUNCTYPE", c.CFUNCTYPE)

KEYUP, UNICODE, EXTENDED = 0x0002, 0x0004, 0x0001
MOVE, ABSOLUTE, VIRTUALDESK = 0x0001, 0x8000, 0x4000
WHEEL, HWHEEL = 0x0800, 0x1000
BUTTON_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
MOD_VK = {"ctrl": 0xA2, "alt": 0xA4, "shift": 0xA0, "cmd": 0x5B}
RIGHT_MOD_VKS = (0xA3, 0xA5, 0xA1, 0x5C)
VK = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x08, "fwd-delete": 0x2E, "escape": 0x1B, "esc": 0x1B,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28,
    **{f"f{i}": 0x6F + i for i in range(1, 21)},
    **MOD_VK,
}
EXTENDED_VKS = {VK[key] for key in ("fwd-delete", "home", "end", "pageup", "pagedown",
                                   "left", "right", "up", "down", "cmd")}
MOUSE_MESSAGES: dict[int, InputKind] = {
    0x0200: "move", 0x0201: "click", 0x0202: "click",
    0x0204: "click", 0x0205: "click", 0x0207: "click", 0x0208: "click",
    0x020A: "scroll", 0x020B: "click", 0x020C: "click", 0x020E: "scroll",
}
WM_INPUT, WM_TIMER = 0x00FF, 0x0113
RIDEV_INPUTSINK, RIDEV_REMOVE, RID_INPUT = 0x100, 1, 0x10000003
PMV2 = HANDLE(-4)
TAG_MAGIC, PID_MASK = 0xC1A00000, 0xFFFFF
HEARTBEAT_TIMEOUT = 1.0


class _Point(c.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class _Rect(c.Structure):
    _fields_ = [(name, LONG) for name in ("left", "top", "right", "bottom")]


class _MouseInput(c.Structure):
    _fields_ = [
        ("dx", LONG), ("dy", LONG), ("mouseData", DWORD), ("dwFlags", DWORD),
        ("time", DWORD), ("dwExtraInfo", WPARAM),
    ]


class _KeyboardInput(c.Structure):
    _fields_ = [
        ("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", WPARAM),
    ]


class _InputData(c.Union):
    # MOUSEINPUT is the largest arm and imposes the native union's alignment.
    _fields_ = [("mi", _MouseInput), ("ki", _KeyboardInput)]


class _Input(c.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", DWORD), ("data", _InputData)]


class _RawInputDevice(c.Structure):
    _fields_ = [("page", WORD), ("usage", WORD), ("flags", DWORD), ("target", HANDLE)]


class _RawHeader(c.Structure):
    _fields_ = [("type", DWORD), ("size", DWORD), ("device", HANDLE), ("wParam", WPARAM)]


class _RawMouse(c.Structure):
    _fields_ = [
        ("flags", WORD), ("buttons", DWORD), ("raw_buttons", DWORD),
        ("x", LONG), ("y", LONG), ("extra", DWORD),
    ]


class _RawKeyboard(c.Structure):
    _fields_ = [
        ("scan", WORD), ("flags", WORD), ("reserved", WORD), ("vk", WORD),
        ("message", UINT), ("extra", DWORD),
    ]


class _RawData(c.Union):
    _fields_ = [("mouse", _RawMouse), ("keyboard", _RawKeyboard)]


class _RawInput(c.Structure):
    _fields_ = [("header", _RawHeader), ("data", _RawData)]


class _LLKeyboard(c.Structure):
    _fields_ = [("vk", DWORD), ("scan", DWORD), ("flags", DWORD), ("time", DWORD), ("extra", WPARAM)]


class _LLMouse(c.Structure):
    _fields_ = [
        ("point", _Point), ("data", DWORD), ("flags", DWORD), ("time", DWORD), ("extra", WPARAM),
    ]


class _Msg(c.Structure):
    _fields_ = [
        ("hwnd", HANDLE), ("message", UINT), ("wParam", WPARAM), ("lParam", LPARAM),
        ("time", DWORD), ("point", _Point), ("private", DWORD),
    ]


_WndProc = CALLBACK(LPARAM, HANDLE, UINT, WPARAM, LPARAM)
_HookProc = CALLBACK(LPARAM, c.c_int, WPARAM, LPARAM)
_MonitorProc = CALLBACK(BOOL, HANDLE, HANDLE, P(_Rect), LPARAM)


class _WndClass(c.Structure):
    _fields_ = [
        ("style", UINT), ("proc", _WndProc), ("class_extra", c.c_int),
        ("window_extra", c.c_int), ("instance", HANDLE), ("icon", HANDLE),
        ("cursor", HANDLE), ("background", HANDLE), ("menu", WSTR), ("name", WSTR),
    ]


class _MonitorInfo(c.Structure):
    _fields_ = [
        ("size", DWORD), ("monitor", _Rect), ("work", _Rect), ("flags", DWORD),
        ("device", c.c_wchar * 32),
    ]


class _BitmapHeader(c.Structure):
    _fields_ = [
        ("size", DWORD), ("width", LONG), ("height", LONG), ("planes", WORD),
        ("bpp", WORD), ("compression", DWORD), ("image_size", DWORD),
        ("x_resolution", LONG), ("y_resolution", LONG), ("colors", DWORD), ("important", DWORD),
    ]


class _GuiThreadInfo(c.Structure):
    _fields_ = [
        ("size", DWORD), ("flags", DWORD), ("active", HANDLE), ("focus", HANDLE),
        ("capture", HANDLE), ("menu", HANDLE), ("move_size", HANDLE), ("caret", HANDLE),
        ("caret_rect", _Rect),
    ]


class _TokenLabel(c.Structure):
    _fields_ = [("sid", HANDLE), ("attributes", DWORD)]


class _SessionLevel1(c.Structure):
    _fields_ = [
        ("session", DWORD), ("state", LONG), ("flags", LONG), ("station", WORD * 33),
        ("user", WORD * 21), ("domain", WORD * 18),
        ("times", c.c_int64 * 5), ("counters", DWORD * 6),
    ]


class _SessionInfo(c.Structure):
    _fields_ = [("level", DWORD), ("data", _SessionLevel1)]


def _tag(pid: int) -> int:
    # Keep the stamp intact in Raw Input's 32-bit ExtraInformation and in WOW64 hooks.
    return TAG_MAGIC | (pid & PID_MASK)


def _classify(tag: int, own_tag: int) -> Who | Literal["self"]:
    if tag == own_tag:
        return "self"
    return "other-agent" if tag & ~PID_MASK == TAG_MAGIC else "user"


def _utf16_units(ch: str) -> tuple[int, ...]:
    if len(ch) != 1:
        raise BackendError("Expected one Unicode character")
    try:
        data = ch.encode("utf-16-le")
    except UnicodeEncodeError as exc:
        raise BackendError("Cannot type an unpaired surrogate") from exc
    return tuple(int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2))


def _normalize_absolute(value: int, start: int, size: int) -> int:
    if size <= 0:
        raise BackendError("The virtual desktop has no usable area")
    offset = max(0, min(value - start, size - 1))
    # Choose the first 16-bit value in the pixel's bucket (Windows divides by 65536).
    return min(65535, (offset * 65536 + size - 1) // size)


def _resolve_key(name: str, mods: frozenset[str], lookup: Callable[[str], int]) -> tuple[int, frozenset[str]]:
    mods = frozenset(MOD_ALIASES.get(mod, mod) for mod in mods)
    if mods - MOD_VK.keys():
        raise BackendError(f"Unsupported Windows modifiers: {', '.join(sorted(mods - MOD_VK.keys()))}")
    if name in VK:
        return VK[name], mods
    if len(name) == 1 and name.isprintable() and ord(name) <= 0xFFFF:
        result = lookup(name)
        if result >= 0 and 0 < (result & 0xFF) < 0xFF and result >> 8 <= 7:
            extra = frozenset(mod for bit, mod in enumerate(("shift", "ctrl", "alt")) if result & (0x100 << bit))
            return result & 0xFF, mods | extra
    raise BackendError(f"No Windows virtual key for {name!r} on the active layout")


def _key_input(code: int, down: bool, tag: int, *, scan: int = 0) -> _Input:
    flags = UNICODE if code == 0 else EXTENDED if code in EXTENDED_VKS else 0
    return _Input(1, _InputData(ki=_KeyboardInput(code, scan, flags | (0 if down else KEYUP), 0, tag)))


def _mouse_input(x: int, y: int, flags: int, tag: int, data: int = 0) -> _Input:
    return _Input(0, _InputData(mi=_MouseInput(x, y, data, flags, 0, tag)))


@dataclass(frozen=True)
class _Monitor:
    id: str
    left: int
    top: int
    right: int
    bottom: int
    scale: float
    main: bool


@dataclass(frozen=True)
class _Screen:
    monitor: _Monitor
    display: Display


def _axis_origins(intervals: Sequence[tuple[int, int, float]]) -> dict[int, int]:
    """Convert physical edges to point origins without letting monitor rectangles overlap."""
    edges = sorted({0, *(edge for lo, hi, _ in intervals for edge in (lo, hi))})
    offsets = {edges[0]: 0}
    for left, right in zip(edges, edges[1:]):
        scale = min((s for lo, hi, s in intervals if lo <= left < hi), default=1.0)
        offsets[right] = offsets[left] + math.ceil((right - left) / scale)
    return {k: v - offsets[0] for k, v in offsets.items()}


def _layout(monitors: Sequence[_Monitor]) -> list[_Screen]:
    xs = _axis_origins([(m.left, m.right, m.scale) for m in monitors])
    ys = _axis_origins([(m.top, m.bottom, m.scale) for m in monitors])
    return [
        _Screen(m, Display(m.id, xs[m.left], ys[m.top], math.ceil((m.right - m.left) / m.scale),
                           math.ceil((m.bottom - m.top) / m.scale), m.scale, m.main))
        for m in monitors
    ]


def _to_physical(screens: Sequence[_Screen], x: float, y: float) -> tuple[int, int]:
    for m, d in ((screen.monitor, screen.display) for screen in screens):
        if d.x <= x < d.x + d.width and d.y <= y < d.y + d.height:
            return (min(m.right - 1, m.left + round((x - d.x) * d.scale)),
                    min(m.bottom - 1, m.top + round((y - d.y) * d.scale)))
    raise BackendError("Point is outside the displays")


def _to_points(screens: Sequence[_Screen], x: int, y: int) -> tuple[float, float]:
    for m, d in ((screen.monitor, screen.display) for screen in screens):
        if m.left <= x < m.right and m.top <= y < m.bottom:
            return d.x + (x - m.left) / d.scale, d.y + (y - m.top) / d.scale
    raise BackendError("Pointer is outside the displays")


def _bind(dll: c.WinDLL, name: str, restype: type | None, *argtypes: type) -> None:
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, argtypes


class _Win32:
    def __init__(self) -> None:
        self.user = u = c.WinDLL("user32", use_last_error=True)
        self.kernel = k = c.WinDLL("kernel32", use_last_error=True)
        self.gdi = g = c.WinDLL("gdi32", use_last_error=True)
        self.advapi = a = c.WinDLL("advapi32", use_last_error=True)
        self.shcore = d = c.WinDLL("shcore", use_last_error=True)
        self.wts = w = c.WinDLL("wtsapi32", use_last_error=True)
        self.shell = s = c.WinDLL("shell32", use_last_error=True)

        for name, result, *args in (
            ("SetProcessDpiAwarenessContext", BOOL, HANDLE),
            ("SetThreadDpiAwarenessContext", HANDLE, HANDLE),
            ("EnumDisplayMonitors", BOOL, HANDLE, P(_Rect), _MonitorProc, LPARAM),
            ("GetMonitorInfoW", BOOL, HANDLE, P(_MonitorInfo)),
            ("GetPhysicalCursorPos", BOOL, P(_Point)),
            ("GetDC", HANDLE, HANDLE),
            ("ReleaseDC", c.c_int, HANDLE, HANDLE),
            ("GetForegroundWindow", HANDLE),
            ("GetWindowThreadProcessId", DWORD, HANDLE, P(DWORD)),
            ("GetWindowTextW", c.c_int, HANDLE, WSTR, c.c_int),
            ("GetWindowTextLengthW", c.c_int, HANDLE),
            ("GetClipboardSequenceNumber", DWORD),
            ("OpenInputDesktop", HANDLE, DWORD, BOOL, DWORD),
            ("CloseDesktop", BOOL, HANDLE),
            ("GetThreadDesktop", HANDLE, DWORD),
            ("GetUserObjectInformationW", BOOL, HANDLE, c.c_int, HANDLE, DWORD, P(DWORD)),
            ("GetGUIThreadInfo", BOOL, DWORD, P(_GuiThreadInfo)),
            ("GetWindowLongW", LONG, HANDLE, c.c_int),
            ("GetClassNameW", c.c_int, HANDLE, WSTR, c.c_int),
            ("RealGetWindowClassW", UINT, HANDLE, WSTR, UINT),
            ("GetAsyncKeyState", c.c_int16, c.c_int),
            ("GetKeyboardLayout", HANDLE, DWORD),
            ("VkKeyScanExW", c.c_int16, c.c_wchar, HANDLE),
            ("SendInput", UINT, UINT, P(_Input), c.c_int),
            ("RegisterClassW", WORD, P(_WndClass)),
            ("UnregisterClassW", BOOL, WSTR, HANDLE),
            ("CreateWindowExW", HANDLE, DWORD, WSTR, WSTR, DWORD, c.c_int, c.c_int, c.c_int,
             c.c_int, HANDLE, HANDLE, HANDLE, HANDLE),
            ("DefWindowProcW", LPARAM, HANDLE, UINT, WPARAM, LPARAM),
            ("DestroyWindow", BOOL, HANDLE),
            ("RegisterRawInputDevices", BOOL, P(_RawInputDevice), UINT, UINT),
            ("GetRegisteredRawInputDevices", UINT, P(_RawInputDevice), P(UINT), UINT),
            ("GetRawInputData", UINT, HANDLE, UINT, HANDLE, P(UINT), UINT),
            ("SetWindowsHookExW", HANDLE, c.c_int, _HookProc, HANDLE, DWORD),
            ("UnhookWindowsHookEx", BOOL, HANDLE),
            ("CallNextHookEx", LPARAM, HANDLE, c.c_int, WPARAM, LPARAM),
            ("GetMessageW", BOOL, P(_Msg), HANDLE, UINT, UINT),
            ("DispatchMessageW", LPARAM, P(_Msg)),
            ("PostQuitMessage", None, c.c_int),
            ("SetTimer", WPARAM, HANDLE, WPARAM, UINT, HANDLE),
        ):
            _bind(u, name, result, *args)
        for name, result, *args in (
            ("GetModuleHandleW", HANDLE, WSTR),
            ("GetCurrentProcess", HANDLE),
            ("GetCurrentThreadId", DWORD),
            ("OpenProcess", HANDLE, DWORD, BOOL, DWORD),
            ("CloseHandle", BOOL, HANDLE),
            ("QueryFullProcessImageNameW", BOOL, HANDLE, DWORD, WSTR, P(DWORD)),
            ("GetSystemDirectoryW", UINT, WSTR, UINT),
        ):
            _bind(k, name, result, *args)
        for name, result, *args in (
            ("CreateCompatibleDC", HANDLE, HANDLE),
            ("CreateCompatibleBitmap", HANDLE, HANDLE, c.c_int, c.c_int),
            ("SelectObject", HANDLE, HANDLE, HANDLE),
            ("BitBlt", BOOL, HANDLE, c.c_int, c.c_int, c.c_int, c.c_int, HANDLE, c.c_int, c.c_int, DWORD),
            ("GetDIBits", c.c_int, HANDLE, HANDLE, UINT, UINT, HANDLE, P(_BitmapHeader), UINT),
            ("DeleteObject", BOOL, HANDLE),
            ("DeleteDC", BOOL, HANDLE),
        ):
            _bind(g, name, result, *args)
        _bind(a, "OpenProcessToken", BOOL, HANDLE, DWORD, P(HANDLE))
        _bind(a, "GetTokenInformation", BOOL, HANDLE, c.c_int, HANDLE, DWORD, P(DWORD))
        _bind(a, "GetSidSubAuthorityCount", P(c.c_ubyte), HANDLE)
        _bind(a, "GetSidSubAuthority", P(DWORD), HANDLE, DWORD)
        _bind(d, "GetDpiForMonitor", LONG, HANDLE, c.c_int, P(UINT), P(UINT))
        _bind(w, "WTSQuerySessionInformationW", BOOL, HANDLE, DWORD, c.c_int, P(HANDLE), P(DWORD))
        _bind(w, "WTSFreeMemory", None, HANDLE)
        _bind(s, "ShellExecuteW", HANDLE, HANDLE, WSTR, WSTR, WSTR, WSTR, c.c_int)
        # Embedded Python hosts may already have set process awareness. Screen operations
        # also explicitly set PMv2 for their calling thread.
        u.SetProcessDpiAwarenessContext(PMV2)


def _error(operation: str) -> BackendError:
    return BackendError(f"{operation} failed (Win32 error {c.get_last_error()})")


def _desktop_name(api: _Win32, desktop: int) -> str | None:
    name = c.create_unicode_buffer(256)
    if api.user.GetUserObjectInformationW(desktop, 2, name, c.sizeof(name), None):  # UOI_NAME
        return name.value
    return None


_Event = tuple[Who, InputKind, tuple[int, int] | None]


class _InputMonitor:
    def __init__(self, api: _Win32, tag: int, deliver: Callable[[_Event], None]) -> None:
        self._api, self._tag, self._deliver = api, tag, deliver
        self._events: SimpleQueue[tuple[float, _Event] | None] = SimpleQueue()
        self._pump_tick = self._dispatch_tick = -math.inf
        self._ready = threading.Event()
        self._seen_self = [0, 0]
        self.error: str | None = None

    def start(self) -> None:
        self._dispatch_tick = time.monotonic()
        threading.Thread(target=self._dispatch, name="windows-input-dispatch", daemon=True).start()
        threading.Thread(target=self._pump, name="windows-raw-input", daemon=True).start()

    def alive(self) -> bool:
        return (self._ready.is_set() and self.error is None
                and time.monotonic() - min(self._pump_tick, self._dispatch_tick) < HEARTBEAT_TIMEOUT)

    def _dispatch(self) -> None:
        while True:
            try:
                entry = self._events.get(timeout=0.2)
            except Empty:
                self._dispatch_tick = time.monotonic()
                continue
            if entry is None:
                return
            self._dispatch_tick, event = entry
            try:
                self._deliver(event)
            except Exception:
                self.error = "Input callback failed"
                return

    def _raw_input(self, handle: int) -> None:
        packet = _RawInput()
        size = UINT(c.sizeof(packet))
        read = self._api.user.GetRawInputData(handle, RID_INPUT, c.byref(packet), c.byref(size), c.sizeof(_RawHeader))
        typ = packet.header.type
        if typ not in (0, 1) or read < c.sizeof(_RawHeader) + c.sizeof(
            _RawMouse if typ == 0 else _RawKeyboard
        ) or read > c.sizeof(packet):
            raise BackendError("Could not read a keyboard or mouse Raw Input packet")
        if typ == 1:
            extra = packet.data.keyboard.extra
            kinds: tuple[InputKind, ...] = ("key",)
            position = None
        else:
            mouse = packet.data.mouse
            extra = mouse.extra
            kinds = ()
            if mouse.buttons & 0x03FF:
                kinds += ("click",)
            if mouse.buttons & 0x0C00:
                kinds += ("scroll",)
            if mouse.x or mouse.y or mouse.flags & 1:
                kinds += ("move",)
            p = _Point()
            position = (p.x, p.y) if kinds and self._api.user.GetPhysicalCursorPos(c.byref(p)) else None

        # A null hDevice can also mean a precision touchpad. Retain unknown input.
        # Tagged injections are reported through the low-level hooks, once per event.
        if not packet.header.device and _classify(extra, self._tag) != "user":
            return
        for kind in kinds:
            self._events.put((time.monotonic(), ("user", kind, position)))

    def _low_level(self, keyboard: bool) -> _HookProc:
        user = self._api.user
        struct = _LLKeyboard if keyboard else _LLMouse
        injected_flag = 0x10 if keyboard else 0x01

        @_HookProc
        def callback(code: int, message: int, address: int) -> int:
            # Hooks run synchronously in the input path, including for physical events.
            # Only attribute injected input here. Never call application code in a hook.
            if code == 0:
                data = c.cast(address, P(struct)).contents
                if data.flags & injected_flag:
                    who = _classify(data.extra, self._tag)
                    if who == "self":
                        self._seen_self[int(keyboard)] += 1
                    elif keyboard:
                        self._events.put((time.monotonic(), (who, "key", None)))
                    elif message in MOUSE_MESSAGES:
                        event = who, MOUSE_MESSAGES[message], (data.point.x, data.point.y)
                        self._events.put((time.monotonic(), event))
            return user.CallNextHookEx(None, code, message, address)

        return callback

    def _registration_intact(self, hwnd: int) -> bool:
        count = UINT()
        size = c.sizeof(_RawInputDevice)
        c.set_last_error(0)
        result = self._api.user.GetRegisteredRawInputDevices(None, c.byref(count), size)
        if result == 0xFFFFFFFF and c.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
            return False
        devices = (_RawInputDevice * count.value)()
        if self._api.user.GetRegisteredRawInputDevices(devices, c.byref(count), size) != len(devices):
            return False
        return {d.usage for d in devices if d.page == 1 and d.target == hwnd and d.flags & RIDEV_INPUTSINK} >= {2, 6}

    def _pump(self) -> None:
        u, k = self._api.user, self._api.kernel
        instance = k.GetModuleHandleW(None)
        class_name = f"ComputerUseRawInput_{id(self):x}"
        hwnd = None
        registered = False
        hooks = []
        mouse_hook, keyboard_hook = self._low_level(False), self._low_level(True)

        @_WndProc
        def window_proc(window: int, message: int, wparam: int, lparam: int) -> int:
            try:
                if message == WM_INPUT:
                    self._raw_input(lparam)
                elif message == WM_TIMER:
                    if self.error:
                        u.PostQuitMessage(1)
                    elif time.monotonic() - self._dispatch_tick >= HEARTBEAT_TIMEOUT:
                        raise BackendError("Input event delivery stalled")
                    elif not self._registration_intact(window):
                        raise BackendError("Raw Input registration was lost")
            except Exception as exc:
                self.error = str(exc)
                u.PostQuitMessage(1)
            return u.DefWindowProcW(window, message, wparam, lparam)

        try:
            if _desktop_name(self._api, u.GetThreadDesktop(k.GetCurrentThreadId())) != "Default":
                raise BackendError("The input thread is outside the Default desktop")
            cls = _WndClass(proc=window_proc, instance=instance, name=class_name)
            if not u.RegisterClassW(c.byref(cls)):
                raise _error("RegisterClassW")
            registered = True
            hwnd = u.CreateWindowExW(0, class_name, None, 0, 0, 0, 0, 0, HANDLE(-3), None, instance, None)
            if not hwnd:
                raise _error("CreateWindowExW")
            devices = (_RawInputDevice * 2)(
                _RawInputDevice(1, 2, RIDEV_INPUTSINK, hwnd), _RawInputDevice(1, 6, RIDEV_INPUTSINK, hwnd),
            )
            if not u.RegisterRawInputDevices(devices, len(devices), c.sizeof(_RawInputDevice)):
                raise _error("RegisterRawInputDevices")
            for kind, proc in ((14, mouse_hook), (13, keyboard_hook)):
                hook = u.SetWindowsHookExW(kind, proc, instance, 0)
                if not hook:
                    raise _error("SetWindowsHookExW")
                hooks.append(hook)
            if not u.SetTimer(hwnd, 1, 200, None):
                raise _error("SetTimer")
            self._pump_tick = time.monotonic()
            self._ready.set()
            msg = _Msg()
            while (result := u.GetMessageW(c.byref(msg), None, 0, 0)) > 0:
                u.DispatchMessageW(c.byref(msg))
                self._pump_tick = time.monotonic()
            if result == -1:
                raise _error("GetMessageW")
        except Exception as exc:
            self.error = str(exc)
        finally:
            self._ready.clear()
            self._events.put(None)
            for hook in hooks:
                u.UnhookWindowsHookEx(hook)
            if hwnd:
                if self._registration_intact(hwnd):
                    removal = (_RawInputDevice * 2)(
                        _RawInputDevice(1, 2, RIDEV_REMOVE, None), _RawInputDevice(1, 6, RIDEV_REMOVE, None),
                    )
                    u.RegisterRawInputDevices(removal, len(removal), c.sizeof(_RawInputDevice))
                u.DestroyWindow(hwnd)
            if registered:
                u.UnregisterClassW(class_name, instance)


class WindowsBackend(AccessibilityUnavailable):
    """Backend implementation; DLLs are loaded lazily on Windows."""

    name = "windows"

    def __init__(self) -> None:
        self._api: _Win32 | None = None
        self._api_lock = threading.Lock()
        self._monitor: _InputMonitor | None = None
        self._start_lock = threading.Lock()
        self._tag = _tag(os.getpid())
        self._input_lock = threading.RLock()
        self._explicit_mods: set[str] = set()
        self._keys: dict[str, tuple[int, frozenset[str]]] = {}
        self._buttons: set[Button] = set()

    def _win32(self) -> _Win32:
        if sys.platform != "win32":
            raise BackendError("The Windows backend requires Windows")
        with self._api_lock:
            if self._api is None:
                try:
                    self._api = _Win32()
                except (OSError, AttributeError) as exc:
                    raise BackendError("The required Win32 APIs are unavailable") from exc
            return self._api

    def start(self, on_input: OnInput) -> None:
        with self._start_lock:
            if self._monitor is not None:
                return
            screens: list[_Screen] = []
            refresh_at = 0.0

            def deliver(event: _Event) -> None:
                nonlocal screens, refresh_at
                who, kind, physical = event
                position = None
                if physical is not None:
                    try:
                        if time.monotonic() >= refresh_at:
                            with self._physical_dpi():
                                screens = self._screens()
                            refresh_at = time.monotonic() + 0.25
                        x, y = _to_points(screens, *physical)
                        position = math.floor(x), math.floor(y)
                    except BackendError:
                        # A monitor may disappear between receiving the event and mapping it.
                        # The user's activity still counts even if we cannot locate it.
                        refresh_at = 0.0
                on_input(who, kind, position)

            monitor = _InputMonitor(self._win32(), self._tag, deliver)
            self._monitor = monitor
            monitor.start()

    def capabilities(self) -> Capabilities:
        if sys.platform != "win32":
            return Capabilities(notes=["The Windows backend requires Windows."])
        alive = self.input_monitor_alive()
        notes = [
            "Password detection covers native Edit and RichEdit controls via ES_PASSWORD, including superclassed ones (WinForms, MFC, VCL).",
            "NOT DETECTED YET: password fields inside browsers, Electron, WPF and UWP apps (needs UI Automation IsPassword).",
            "Attribution hooks add a synchronous callback to Windows input. Windows can remove a timed-out hook silently.",
        ]
        if self._monitor and self._monitor.error:
            notes.append(self._monitor.error)
        return Capabilities(observe_user_input=alive, detect_other_agents=alive,
                            detect_secure_input=True, detect_lock=True, multi_display=True, notes=notes)

    def input_monitor_alive(self) -> bool:
        return self._monitor is not None and self._monitor.alive()

    def run_main_loop(self, keep_running: Callable[[], bool]) -> None:
        while keep_running():
            time.sleep(0.1)

    @contextmanager
    def _physical_dpi(self) -> Iterator[None]:
        u = self._win32().user
        previous = u.SetThreadDpiAwarenessContext(PMV2)
        if not previous:
            raise _error("SetThreadDpiAwarenessContext")
        try:
            yield
        finally:
            u.SetThreadDpiAwarenessContext(previous)

    def _screens(self) -> list[_Screen]:
        api = self._win32()
        monitors: list[_Monitor] = []
        errors: list[BackendError] = []

        @_MonitorProc
        def collect(handle: int, dc: int, rect: P(_Rect), data: int) -> int:
            info = _MonitorInfo(size=c.sizeof(_MonitorInfo))
            if not api.user.GetMonitorInfoW(handle, c.byref(info)):
                errors.append(_error("GetMonitorInfoW"))
                return 0
            dpi_x, dpi_y = UINT(), UINT()
            result = api.shcore.GetDpiForMonitor(handle, 0, c.byref(dpi_x), c.byref(dpi_y))
            if result != 0 or not dpi_x.value:
                errors.append(BackendError(f"GetDpiForMonitor failed (HRESULT 0x{result & 0xffffffff:08x})"))
                return 0
            r = info.monitor
            monitors.append(_Monitor(info.device, r.left, r.top, r.right, r.bottom,
                                     dpi_x.value / 96, bool(info.flags & 1)))
            return 1

        if not api.user.EnumDisplayMonitors(None, None, collect, 0) or not monitors:
            raise errors[0] if errors else _error("EnumDisplayMonitors")
        return _layout(monitors)

    def displays(self) -> list[Display]:
        with self._physical_dpi():
            return [screen.display for screen in self._screens()]

    def pointer(self) -> tuple[float, float]:
        with self._physical_dpi():
            p = _Point()
            if not self._win32().user.GetPhysicalCursorPos(c.byref(p)):
                raise _error("GetPhysicalCursorPos")
            return _to_points(self._screens(), p.x, p.y)

    def capture(self, display_id: str | None = None) -> Image.Image:
        with self._physical_dpi():
            for screen in self._screens():
                if screen.display.id == display_id or (display_id is None and screen.display.main):
                    return self._capture_monitor(screen.monitor)
        raise BackendError(f"No display matching {display_id!r}")

    def _capture_monitor(self, monitor: _Monitor) -> Image.Image:
        api = self._win32()
        g = api.gdi
        width, height = monitor.right - monitor.left, monitor.bottom - monitor.top
        desktop = api.user.GetDC(None)
        if not desktop:
            raise _error("GetDC")
        memory = bitmap = previous = None
        try:
            memory = g.CreateCompatibleDC(desktop)
            if not memory:
                raise _error("CreateCompatibleDC")
            bitmap = g.CreateCompatibleBitmap(desktop, width, height)
            if not bitmap:
                raise _error("CreateCompatibleBitmap")
            previous = g.SelectObject(memory, bitmap)
            if not previous:
                raise _error("SelectObject")
            if not g.BitBlt(memory, 0, 0, width, height, desktop, monitor.left, monitor.top, 0x40CC0020):
                raise _error("BitBlt")  # SRCCOPY | CAPTUREBLT
            # GetDIBits requires the bitmap to be deselected. Negative height gives top-down rows.
            if not g.SelectObject(memory, previous):
                raise _error("SelectObject")
            previous = None
            header = _BitmapHeader(c.sizeof(_BitmapHeader), width, -height, 1, 32)
            pixels = c.create_string_buffer(width * height * 4)
            if g.GetDIBits(desktop, bitmap, 0, height, pixels, c.byref(header), 0) != height:
                raise _error("GetDIBits")
            return Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)
        finally:
            if previous:
                g.SelectObject(memory, previous)
            if memory:
                g.DeleteDC(memory)
            if bitmap:
                g.DeleteObject(bitmap)
            api.user.ReleaseDC(None, desktop)

    def _window_identity(self, hwnd: int | None) -> tuple[int, int]:
        pid = DWORD()
        thread = self._win32().user.GetWindowThreadProcessId(hwnd, c.byref(pid)) if hwnd else 0
        return thread, pid.value

    def _process_name(self, pid: int) -> str:
        k = self._win32().kernel
        handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            path = c.create_unicode_buffer(32768)
            size = DWORD(len(path))
            return PureWindowsPath(path.value).name if k.QueryFullProcessImageNameW(handle, 0, path, c.byref(size)) else ""
        finally:
            k.CloseHandle(handle)

    def front(self) -> tuple[str, str]:
        u = self._win32().user
        window = u.GetForegroundWindow()
        if not window:
            return "", ""
        _, pid = self._window_identity(window)
        length = u.GetWindowTextLengthW(window) + 1
        title = c.create_unicode_buffer(length)
        u.GetWindowTextW(window, title, length)
        app = self._process_name(pid) if pid else ""
        return (app, title.value) if u.GetForegroundWindow() == window else ("", "")

    def front_verified(self) -> str:
        u = self._win32().user
        window = u.GetForegroundWindow()
        _, pid = self._window_identity(window)
        app = self._process_name(pid) if pid else ""
        return app if u.GetForegroundWindow() == window else ""

    def clipboard_change_count(self) -> int:
        return self._win32().user.GetClipboardSequenceNumber()

    def _input_desktop_name(self) -> str | None:
        api = self._win32()
        handle = api.user.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
        if not handle:
            return None
        try:
            return _desktop_name(api, handle)
        finally:
            api.user.CloseDesktop(handle)

    def _integrity(self, process: int) -> int | None:
        api = self._win32()
        a = api.advapi
        token = HANDLE()
        if not a.OpenProcessToken(process, 0x0008, c.byref(token)):  # TOKEN_QUERY
            return None
        try:
            size = DWORD()
            a.GetTokenInformation(token, 25, None, 0, c.byref(size))  # TokenIntegrityLevel
            if size.value < c.sizeof(_TokenLabel):
                return None
            data = c.create_string_buffer(size.value)
            if not a.GetTokenInformation(token, 25, data, size, c.byref(size)):
                return None
            sid = _TokenLabel.from_buffer(data).sid
            count = a.GetSidSubAuthorityCount(sid) if sid else None
            return a.GetSidSubAuthority(sid, count[0] - 1)[0] if count and count[0] else None
        finally:
            api.kernel.CloseHandle(token)

    def _can_access(self, pid: int, own_integrity: int) -> bool:
        k = self._win32().kernel
        process = k.OpenProcess(0x1000, False, pid)
        if not process:
            return False
        try:
            integrity = self._integrity(process)
            return integrity is not None and integrity <= own_integrity
        finally:
            k.CloseHandle(process)

    def _focus(self, thread: int) -> int | None:
        info = _GuiThreadInfo(size=c.sizeof(_GuiThreadInfo))
        if self._win32().user.GetGUIThreadInfo(thread, c.byref(info)):
            return info.focus
        return None

    def secure_input(self) -> bool:
        if sys.platform != "win32":
            return True
        try:
            api = self._win32()
        except BackendError:
            return True
        if self._input_desktop_name() != "Default":
            return True
        u = api.user
        window = u.GetForegroundWindow()
        thread, pid = self._window_identity(window)
        if not thread or not pid:
            return True
        own = self._integrity(api.kernel.GetCurrentProcess())
        if own is None or not self._can_access(pid, own):
            return True
        focus = self._focus(thread)
        _, focus_pid = self._window_identity(focus)
        if not focus_pid or (focus_pid != pid and not self._can_access(focus_pid, own)):
            return True
        # The base class, not the registered one: WinForms, MFC, VCL and other frameworks
        # superclass Edit under their own names (e.g. "WindowsForms10.EDIT.app.0.*").
        class_name = c.create_unicode_buffer(256)
        if not u.RealGetWindowClassW(focus, class_name, len(class_name)):
            return True
        control = class_name.value.casefold()
        if control == "edit" or control.startswith("richedit"):
            c.set_last_error(0)
            style = u.GetWindowLongW(focus, -16)  # GWL_STYLE
            if style & 0x0020 or (style == 0 and c.get_last_error()):  # ES_PASSWORD
                return True
        # Other control classes (browsers, Electron, WPF, UWP) draw their own fields; a password
        # field inside them is not visible to Win32. Treating them all as secure would block every
        # modern app, so they count as not secure and capabilities() says so. TODO: UIA IsPassword.
        return (u.GetForegroundWindow() != window or self._focus(thread) != focus
                or self._input_desktop_name() != "Default")

    def locked(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            wts = self._win32().wts
        except BackendError:
            return False
        # UAC can switch desktops in an unlocked session. secure_input covers those switches.
        buffer, size = HANDLE(), DWORD()
        if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, c.byref(buffer), c.byref(size)):
            return False
        try:
            if not buffer or size.value < c.sizeof(_SessionInfo):
                return False
            info = c.cast(buffer, P(_SessionInfo)).contents
            return info.level == 1 and info.data.flags == 0
        finally:
            wts.WTSFreeMemory(buffer)

    def _agent_mods(self) -> set[str]:
        return self._explicit_mods.union(*(mods for _, mods in self._keys.values()))

    def _mods_down(self, exclude: set[str]) -> bool:
        u = self._win32().user
        codes = [code for mod, code in MOD_VK.items() if mod not in exclude]
        return any(u.GetAsyncKeyState(vk) < 0 for vk in (*codes, *RIGHT_MOD_VKS))

    def modifiers_held(self) -> bool:
        with self._input_lock:
            return self._mods_down(self._agent_mods())

    def _send(self, events: Sequence[_Input]) -> None:
        send_input = self._win32().user.SendInput
        c.set_last_error(0)
        count = send_input(len(events), (_Input * len(events))(*events), c.sizeof(_Input))
        if count == len(events):
            return
        error = c.get_last_error()
        if events[0].type == 1 and all(event.ki.dwFlags & KEYUP for event in events):
            # Retrying the suffix of a release batch can finish an interrupted shortcut.
            rest = events[count:]
            if send_input(len(rest), (_Input * len(rest))(*rest), c.sizeof(_Input)) == len(rest):
                return
        elif count and events[0].type == 1:
            # Unwind key-downs that were accepted without their matching key-up.
            pending: dict[tuple[int, int], _Input] = {}
            for event in events[:count]:
                key = event.ki.wVk, event.ki.wScan
                if event.ki.dwFlags & KEYUP:
                    pending.pop(key, None)
                else:
                    pending[key] = _key_input(key[0], False, self._tag, scan=key[1])
            if pending:
                send_input(len(pending), (_Input * len(pending))(*reversed(pending.values())), c.sizeof(_Input))
        raise BackendError(f"SendInput accepted {count}/{len(events)} events (Win32 error {error})")

    def _absolute(self, x: float, y: float) -> tuple[int, int]:
        with self._physical_dpi():
            screens = self._screens()
            px, py = _to_physical(screens, x, y)
        left = min(screen.monitor.left for screen in screens)
        top = min(screen.monitor.top for screen in screens)
        width = max(screen.monitor.right for screen in screens) - left
        height = max(screen.monitor.bottom for screen in screens) - top
        return _normalize_absolute(px, left, width), _normalize_absolute(py, top, height)

    def mouse(self, kind: MouseKind, x: float, y: float, button: Button = "left", clicks: int = 1) -> None:
        if button not in BUTTON_FLAGS or kind not in ("move", "down", "up", "drag"):
            raise BackendError("Unknown mouse operation")
        down_flag, up_flag = BUTTON_FLAGS[button]
        transition = {"down": down_flag, "up": up_flag}.get(kind, 0)
        with self._input_lock:
            releasing = kind == "up" and button in self._buttons
            try:
                ax, ay = self._absolute(x, y)
                self._check_mouse_modifiers()
                event = _mouse_input(ax, ay, MOVE | ABSOLUTE | VIRTUALDESK | transition, self._tag)
            except BackendError:
                if not releasing:
                    raise
                # Cleanup still releases our button if the user is holding a modifier
                # or the target display disappeared. It leaves the pointer where it is.
                event = _mouse_input(0, 0, up_flag, self._tag)
            # Windows derives click counts from timing and position across transitions.
            self._send([event])
            if kind == "down":
                self._buttons.add(button)
            elif releasing:
                self._buttons.discard(button)

    def _check_mouse_modifiers(self) -> None:
        # MOUSEINPUT has no modifier mask. Refuse a regular action if any are down
        # rather than synthesizing releases of keys that may belong to the user.
        if self._agent_mods() or self._mods_down(set()):
            raise BackendError("A keyboard modifier is held")

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        if not dx and not dy:
            return
        with self._input_lock:
            ax, ay = self._absolute(x, y)
            events = [_mouse_input(ax, ay, MOVE | ABSOLUTE | VIRTUALDESK, self._tag)]
            for flag, lines in ((WHEEL, dy), (HWHEEL, -dx)):
                if lines:
                    delta = lines * 120
                    if not -32768 <= delta <= 32767:
                        raise BackendError("Scroll delta exceeds the Windows wheel event range")
                    events.append(_mouse_input(0, 0, flag, self._tag, delta))
            self._check_mouse_modifiers()
            self._send(events)

    def _lookup_key(self, char: str) -> int:
        u = self._win32().user
        thread, _ = self._window_identity(u.GetForegroundWindow())
        if not thread:
            raise BackendError("Could not determine the foreground keyboard layout")
        layout = u.GetKeyboardLayout(thread)
        if not layout:
            raise _error("GetKeyboardLayout")
        return u.VkKeyScanExW(char, layout)

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        name = MOD_ALIASES.get(name, name)
        with self._input_lock:
            before = self._agent_mods()
            explicit, keys = self._explicit_mods.copy(), self._keys.copy()
            main = []
            if name in MODIFIERS:
                _resolve_key(name, mods, self._lookup_key)
                if down:
                    explicit.add(name)
                elif name in explicit:
                    explicit.remove(name)
                else:
                    return
            elif down:
                code, needed = keys[name] if name in keys else _resolve_key(name, mods, self._lookup_key)
                keys[name] = code, needed
                main.append(_key_input(code, True, self._tag))
            elif name in keys:
                code, _ = keys.pop(name)
                main.append(_key_input(code, False, self._tag))
            else:
                return
            after = explicit.union(*(needed for _, needed in keys.values()))
            press = [_key_input(code, True, self._tag) for mod, code in MOD_VK.items() if mod in after - before]
            release = [_key_input(code, False, self._tag) for mod, code in reversed(MOD_VK.items()) if mod in before - after]
            if press or main or release:
                self._send([*press, *main, *release])
            self._explicit_mods, self._keys = explicit, keys

    def type_char(self, ch: str) -> None:
        units = _utf16_units(ch)
        events = [
            _key_input(VK["return"], down, self._tag) if ch == "\n" else _key_input(0, down, self._tag, scan=unit)
            for unit in units for down in (True, False)
        ]
        with self._input_lock:
            self._send(events)

    def open_app(self, name: str) -> None:
        name = name.strip()
        if not name or any(char in name for char in ("/", "\\", ":", "\0")) or name in (".", ".."):
            raise BackendError("Expected an application name")
        run = self._win32().shell.ShellExecuteW
        # Find desktop shortcuts by name before falling back to Shell's App Paths/EXE lookup.
        stem = PureWindowsPath(name).stem if name.lower().endswith(".lnk") else name
        for root in (os.environ.get("APPDATA"), os.environ.get("ProgramData")):
            if root:
                programs = Path(root) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                for shortcut in programs.rglob("*.lnk"):
                    if shortcut.stem.casefold() == stem.casefold():
                        code = run(None, "open", str(shortcut), None, None, 1)
                        if (code or 0) > 32:
                            return
                        raise BackendError(f"Could not open {name!r} (ShellExecuteW error {code or 0})")
        target = name if name.lower().endswith(".exe") else f"{name}.exe"
        code = run(None, "open", target, None, None, 1)
        if (code or 0) <= 32:
            raise BackendError(f"Could not open {name!r} (ShellExecuteW error {code or 0})")

    def notify(self, text: str) -> None:
        k = self._win32().kernel
        system = c.create_unicode_buffer(32768)
        if not 0 < k.GetSystemDirectoryW(system, len(system)) < len(system):
            raise _error("GetSystemDirectoryW")
        powershell = Path(system.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        env = dict(os.environ, COMPUTER_USE_NOTIFICATION=text.replace("\0", "\ufffd"))
        try:
            subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-STA", "-Command", _BALLOON_SCRIPT],
                             env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise BackendError("Could not start PowerShell for notification") from exc


_BALLOON_SCRIPT = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$icon = New-Object System.Windows.Forms.NotifyIcon
try {
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.Visible = $true
    $icon.BalloonTipTitle = 'Computer use'
    $icon.BalloonTipText = $env:COMPUTER_USE_NOTIFICATION
    $icon.ShowBalloonTip(5000)
    Start-Sleep -Seconds 6
} finally {
    $icon.Dispose()
}
"""
