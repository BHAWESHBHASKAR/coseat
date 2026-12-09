"""Quartz and AppKit implementation of the desktop backend."""
from __future__ import annotations

import ctypes as c
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast

import AppKit
import Quartz as q
import objc
from Foundation import NSDate, NSRunLoop
from PIL import Image as PILImage
from PIL.Image import Image

from cu.backends.ax import AXTree, ObservedAccessibility
from cu.backends.base import (
    AXAction, BackendError, Button, Capabilities, Display, Element, InputKind, MouseKind, OnInput, Rect,
)
from cu.backends.macos_ax import MacAccessibility, NativeTarget
from cu.backends.macos_capture import CaptureHelper, CaptureUnavailable, build as build_capture_helper

MAGIC_BASE = LEGACY_MAGIC = 0x0C1A0DE
TAG = (MAGIC_BASE << 24) | (os.getpid() & 0xFFFFFF)
QUARTZ_SLOW = 1.0  # s; slower than this means macOS is throttling the Quartz capture API
QUARTZ_RETRY = 300.0  # s before trying the Quartz capture API again
CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
MODS = {
    "cmd": (55, q.kCGEventFlagMaskCommand), "shift": (56, q.kCGEventFlagMaskShift),
    "alt": (58, q.kCGEventFlagMaskAlternate), "ctrl": (59, q.kCGEventFlagMaskControl),
    "fn": (63, q.kCGEventFlagMaskSecondaryFn),
}
PAUSE_FLAGS = MODS["ctrl"][1] | MODS["alt"][1] | MODS["cmd"][1]
HELD_FLAGS = PAUSE_FLAGS | MODS["shift"][1]
US_KEYS = {
    **dict(zip("asdfhgzxcvb", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11))),
    **dict(zip("qweryt123465", range(12, 24))),
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44,
    "n": 45, "m": 46, ".": 47, "`": 50,
}
US_SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))
NAMED_KEYS = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51, "esc": 53,
    "escape": 53, "fwd-delete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    **{f"f{i}": code for i, code in enumerate(
        (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90), 1
    )},
}
MOUSE_EVENTS = {
    "left": (q.kCGMouseButtonLeft, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGEventLeftMouseDragged),
    "right": (q.kCGMouseButtonRight, q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGEventRightMouseDragged),
    "middle": (q.kCGMouseButtonCenter, q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGEventOtherMouseDragged),
}
INPUT_KINDS: dict[int, InputKind] = {
    **{codes[1]: "click" for codes in MOUSE_EVENTS.values()},
    **{codes[3]: "move" for codes in MOUSE_EVENTS.values()},
    q.kCGEventMouseMoved: "move", q.kCGEventKeyDown: "key", q.kCGEventFlagsChanged: "key",
    q.kCGEventScrollWheel: "scroll",
}
BITMAP_FLAGS = q.kCGBitmapByteOrder32Little | q.kCGImageAlphaPremultipliedFirst


def classify(userdata: int, own_tag: int = TAG) -> Literal["self", "other-agent", "user"]:
    if userdata == own_tag:
        return "self"
    if userdata == LEGACY_MAGIC or userdata >> 24 == MAGIC_BASE:
        return "other-agent"
    return "user"


def is_pause_hotkey(
    event_type: int, userdata: int, pid: int, source_state: int, flags: int,
    keycode: int, pause_code: int, autorepeat: bool,
) -> bool:
    return (
        event_type == q.kCGEventKeyDown and classify(userdata) == "user"
        and pid == 0 and source_state != q.kCGEventSourceStatePrivate
        and flags & (HELD_FLAGS | MODS["fn"][1]) == PAUSE_FLAGS
        and keycode == pause_code and not autorepeat
    )


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def notify_argv(text: str) -> list[str]:
    return ["/usr/bin/osascript", "-e", "on run argv",
            "-e", 'display notification (item 1 of argv) with title "Claude computer use"',
            "-e", "end run", text]


def image_to_pil(image: q.CGImageRef) -> Image:
    width, height = q.CGImageGetWidth(image), q.CGImageGetHeight(image)
    if (q.CGImageGetBitmapInfo(image) != BITMAP_FLAGS
            or q.CGImageGetBitsPerComponent(image) != 8 or q.CGImageGetBitsPerPixel(image) != 32):
        context = q.CGBitmapContextCreate(
            None, width, height, 8, width * 4, q.CGColorSpaceCreateDeviceRGB(), BITMAP_FLAGS,
        )
        if context is None:
            raise BackendError("Could not convert the screen capture to RGB.")
        q.CGContextDrawImage(context, ((0, 0), (width, height)), image)
        image = q.CGBitmapContextCreateImage(context)
    data = q.CGDataProviderCopyData(q.CGImageGetDataProvider(image))
    stride = q.CGImageGetBytesPerRow(image)
    return PILImage.frombytes("RGBA", (width, height), bytes(data), "raw", "BGRA", stride, 1).convert("RGB")


@lru_cache(maxsize=1)
def _secure_event_input() -> Callable[[], bool]:
    query = c.cdll.LoadLibrary(CARBON).IsSecureEventInputEnabled
    query.argtypes = []
    query.restype = c.c_bool
    return query


class KeyboardLayout:
    """Resolve physical keys with the current TIS Unicode keyboard layout."""

    def __init__(self) -> None:
        carbon = c.cdll.LoadLibrary(CARBON)
        cf = c.cdll.LoadLibrary(CORE_FOUNDATION)
        self._copy_source = carbon.TISCopyCurrentKeyboardLayoutInputSource
        self._copy_source.argtypes = []
        self._copy_source.restype = c.c_void_p
        self._property = carbon.TISGetInputSourceProperty
        self._property.argtypes = [c.c_void_p, c.c_void_p]
        self._property.restype = c.c_void_p
        self._layout_property = c.c_void_p.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData")
        self._keyboard_type = carbon.LMGetKbdType
        self._keyboard_type.argtypes = []
        self._keyboard_type.restype = c.c_uint8
        self._translate = carbon.UCKeyTranslate
        self._translate.argtypes = [
            c.c_void_p, c.c_uint16, c.c_uint16, c.c_uint32, c.c_uint32, c.c_uint32,
            c.POINTER(c.c_uint32), c.c_ulong, c.POINTER(c.c_ulong), c.POINTER(c.c_uint16),
        ]
        self._translate.restype = c.c_int32
        self._length = cf.CFDataGetLength
        self._length.argtypes = [c.c_void_p]
        self._length.restype = c.c_long
        self._bytes = cf.CFDataGetBytePtr
        self._bytes.argtypes = [c.c_void_p]
        self._bytes.restype = c.c_void_p
        self._release = cf.CFRelease
        self._release.argtypes = [c.c_void_p]
        self._release.restype = None
        self._cached_keys = lru_cache(maxsize=4)(self._build_keys)

    def keys(self) -> dict[str, tuple[int, int]] | None:
        source = self._copy_source()
        if not source:
            return None
        try:
            layout = self._property(source, self._layout_property)
            if not layout:
                return None
            data = c.string_at(self._bytes(layout), self._length(layout))
            return self._cached_keys(data, self._keyboard_type())
        finally:
            self._release(source)

    def _build_keys(self, data: bytes, keyboard_type: int) -> dict[str, tuple[int, int]]:
        layout = c.create_string_buffer(data)
        output = (c.c_uint16 * 8)()
        keys: dict[str, tuple[int, int]] = {}
        # Carbon uses bits 9 and 11 for shift and option, then shifts the modifier word by 8.
        for modifiers, flags in (
            (0, 0), (2, MODS["shift"][1]), (8, MODS["alt"][1]), (10, MODS["shift"][1] | MODS["alt"][1]),
        ):
            for code in range(128):
                dead, length = c.c_uint32(), c.c_ulong()
                status = self._translate(layout, code, 0, modifiers, keyboard_type, 1, dead, len(output), length, output)
                if status == 0 and length.value:
                    char = bytes(output)[:2 * length.value].decode("utf-16-le", errors="ignore")
                    if len(char) == 1 and char.isprintable():
                        keys.setdefault(char, (code, flags))
        return keys


def resolve_key(
    name: str, layout: Callable[[], dict[str, tuple[int, int]] | None],
) -> tuple[int, int]:
    if name in MODS:
        return MODS[name][0], 0
    if name in NAMED_KEYS:
        return NAMED_KEYS[name], 0
    keys = layout()
    if keys is None:
        if name in US_SHIFTED:
            return US_KEYS[US_SHIFTED[name]], MODS["shift"][1]
        keys = {char: (code, 0) for char, code in US_KEYS.items()}
    if name not in keys:
        raise BackendError(f"unknown key {name!r} on the current keyboard layout")
    return keys[name]


class MacOSBackend(ObservedAccessibility):
    name = "macos"

    def __init__(self, *, on_pause: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self._source = q.CGEventSourceCreate(q.kCGEventSourceStatePrivate)
        if self._source is None:
            raise BackendError("Could not create a private macOS event source.")
        self._workspace = AppKit.NSWorkspace.sharedWorkspace()
        self._accessibility = MacAccessibility(self._front_pid)
        self._on_pause = on_pause
        self._tap = None
        try:
            self._layout: KeyboardLayout | None = KeyboardLayout()
        except (AttributeError, OSError):
            self._layout = None
        self._layout_snapshot: dict[str, tuple[int, int]] | None = None
        self._pressed_keys: dict[str, tuple[int, int]] = {}

    def start(self, on_input: OnInput) -> None:
        threading.Thread(target=self._run_tap, args=(on_input,), daemon=True, name="tap").start()
        threading.Thread(target=self._probe_quartz_capture, daemon=True, name="capture-probe").start()
        threading.Thread(target=self._start_capture_helper, daemon=True, name="capture-helper").start()

    def _start_capture_helper(self) -> None:
        """Build (once) and warm up the ScreenCaptureKit helper off the request path."""
        try:
            helper = CaptureHelper(build_capture_helper())
            started = time.monotonic()
            helper.capture(int(q.CGMainDisplayID()))
            if time.monotonic() - started < QUARTZ_SLOW * 3:  # first call includes process start-up
                self._capture_helper = helper
            else:
                helper.close()
        except (OSError, CaptureUnavailable, subprocess.SubprocessError, ValueError):
            pass  # screenshots keep using Quartz or screencapture

    def _probe_quartz_capture(self) -> None:
        """Find out off the request path whether macOS still serves the fast capture API."""
        self._quartz_capture_retry_at = math.inf  # screenshots use screencapture meanwhile
        started = time.monotonic()
        try:
            ok = q.CGDisplayCreateImage(q.CGMainDisplayID()) is not None
        except Exception:
            ok = False
        fast = ok and time.monotonic() - started < QUARTZ_SLOW
        self._quartz_capture_retry_at = 0.0 if fast else time.monotonic() + QUARTZ_RETRY

    def _run_tap(self, on_input: OnInput) -> None:
        def callback(proxy: object, kind: int, event: q.CGEventRef, ref: object) -> q.CGEventRef:
            if kind in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
                q.CGEventTapEnable(tap, True)
            else:
                self._handle_input(kind, event, on_input)
            return event

        mask = sum(1 << kind for kind in INPUT_KINDS)
        tap = q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGTailAppendEventTap,
                                 q.kCGEventTapOptionListenOnly, mask, callback, None)
        if tap is None:
            return
        source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
        if source is None:
            return
        q.CFRunLoopAddSource(q.CFRunLoopGetCurrent(), source, q.kCFRunLoopCommonModes)
        q.CGEventTapEnable(tap, True)
        self._tap = tap
        try:
            q.CFRunLoopRun()
        finally:
            self._tap = None

    def _handle_input(self, kind: int, event: q.CGEventRef, on_input: OnInput) -> None:
        userdata = q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData)
        who = classify(userdata)
        if who == "self" or kind not in INPUT_KINDS:
            return
        input_kind = INPUT_KINDS[kind]
        position = None
        if input_kind in ("click", "move", "scroll"):
            point = q.CGEventGetLocation(event)
            position = (math.floor(point.x), math.floor(point.y))
        on_input(who, input_kind, position)
        if kind == q.kCGEventKeyDown and self._on_pause is not None:
            self._handle_hotkey(event, userdata)

    def _handle_hotkey(self, event: q.CGEventRef, userdata: int) -> None:
        flags = q.CGEventGetFlags(event)
        if flags & PAUSE_FLAGS != PAUSE_FLAGS or self._on_pause is None:
            return
        try:
            pause_code, _ = resolve_key("p", self._layout_keys)
        except BackendError:
            pause_code = US_KEYS["p"]
        field = q.CGEventGetIntegerValueField
        if is_pause_hotkey(q.kCGEventKeyDown, userdata, field(event, q.kCGEventSourceUnixProcessID),
                           field(event, q.kCGEventSourceStateID), flags, field(event, q.kCGKeyboardEventKeycode),
                           pause_code, bool(field(event, q.kCGKeyboardEventAutorepeat))):
            self._on_pause("hotkey")

    def _layout_keys(self) -> dict[str, tuple[int, int]] | None:
        return self._layout_snapshot

    def capabilities(self) -> Capabilities:
        alive = self.input_monitor_alive()
        try:
            _secure_event_input()
            secure_detection = True
        except (AttributeError, OSError):
            secure_detection = False
        return Capabilities(
            observe_user_input=alive, detect_other_agents=alive, detect_secure_input=secure_detection,
            detect_lock=True, multi_display=True, accessibility=self._accessibility.available(),
            notes=["Pause or resume with Ctrl+Alt+Cmd+P or the top-left corner."],
        )

    def input_monitor_alive(self) -> bool:
        tap = self._tap
        return tap is not None and bool(q.CGEventTapIsEnabled(tap))

    def run_main_loop(self, keep_running: Callable[[], bool]) -> None:
        loop = NSRunLoop.mainRunLoop()
        while keep_running():
            with objc.autorelease_pool():
                # TIS is main-thread only. Workers use the published snapshot.
                if self._layout is not None:
                    self._layout_snapshot = self._layout.keys() or None
                loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))

    def displays(self) -> list[Display]:
        limit = 8
        while True:
            status, ids, count = q.CGGetActiveDisplayList(limit, None, None)
            if status or not ids:
                raise BackendError("Could not enumerate active macOS displays.")
            if count < limit:
                break
            limit *= 2
        results = []
        main = q.CGMainDisplayID()
        for display_id in ids:
            bounds = q.CGDisplayBounds(display_id)
            width, height = int(bounds.size.width), int(bounds.size.height)
            mode = q.CGDisplayCopyDisplayMode(display_id)
            pixels = q.CGDisplayModeGetPixelWidth(mode) if mode else q.CGDisplayPixelsWide(display_id)
            if width > 0 and height > 0:
                results.append(Display(str(display_id), int(bounds.origin.x), int(bounds.origin.y),
                                       width, height, pixels / width if pixels else 1.0, display_id == main))
        return results

    def capture(self, display_id: str | None = None) -> Image:
        selected = next((d for d in self.displays() if d.id == display_id or (display_id is None and d.main)), None)
        if selected is None:
            raise BackendError(f"Display {display_id!r} is not available.")
        helper = getattr(self, "_capture_helper", None)
        if helper is not None:
            try:
                return helper.capture(int(selected.id))
            except (OSError, CaptureUnavailable, ValueError):
                pass  # the helper restarts on the next call; this one falls through
        now = time.monotonic()
        if now >= getattr(self, "_quartz_capture_retry_at", 0.0):
            started = now
            try:
                image = q.CGDisplayCreateImage(int(selected.id))
            except Exception:
                image = None
            if image is not None and time.monotonic() - started < QUARTZ_SLOW:
                return image_to_pil(image)
            # macOS can stop serving the deprecated Quartz capture API to a process (it then
            # times out after ~5 s and returns nothing). Use screencapture for a while.
            self._quartz_capture_retry_at = time.monotonic() + QUARTZ_RETRY
            if image is not None:
                return image_to_pil(image)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "screen.png"
            region = f"{selected.x},{selected.y},{selected.width},{selected.height}"
            args = ["/usr/sbin/screencapture", "-x", "-m" if selected.main else f"-R{region}", str(path)]
            try:
                subprocess.run(args, check=True, capture_output=True, timeout=3)
                with PILImage.open(path) as captured:
                    return captured.convert("RGB")
            except (OSError, subprocess.SubprocessError) as exc:
                raise BackendError(f"Could not capture display {selected.id}. Check Screen Recording permission.") from exc

    def pointer(self) -> tuple[float, float]:
        point = q.CGEventGetLocation(q.CGEventCreate(None))
        return point.x, point.y

    def _front_pid(self) -> int | None:
        with objc.autorelease_pool():
            app = self._workspace.frontmostApplication()
            return None if app is None else int(app.processIdentifier())

    def _ax_available(self) -> bool:
        return self._accessibility.available()

    def _ax_read(self, max_nodes: int) -> AXTree:
        with objc.autorelease_pool():
            return self._accessibility.tree(max_nodes)

    def _ax_read_window(self, max_nodes: int, title: str) -> AXTree:
        with objc.autorelease_pool():
            return self._accessibility.tree(max_nodes, title)

    def _ax_live(self, target: object, pointer: bool) -> Element | None:
        with objc.autorelease_pool():
            return self._accessibility.resolve(cast(NativeTarget, target), pointer)

    def _ax_live_background(self, target: object) -> Element | None:
        with objc.autorelease_pool():
            return self._accessibility.resolve_background(cast(NativeTarget, target))

    def _ax_send(self, target: object, action: AXAction, before_dispatch: Callable[[], None] | None) -> None:
        with objc.autorelease_pool():
            self._accessibility.perform(cast(NativeTarget, target), action, before_dispatch)

    def secure_regions(self, display_id: str) -> list[Rect]:
        display = next((display for display in self.displays() if display.id == display_id), None)
        if display is None:
            raise BackendError(f"Display {display_id!r} is not available")
        with objc.autorelease_pool():
            return self._accessibility.secure_regions(display)

    def front(self) -> tuple[str, str]:
        with objc.autorelease_pool():
            app = self._workspace.frontmostApplication()
            if app is None:
                return "", "(no window)"
            name, pid = str(app.localizedName() or ""), app.processIdentifier()
            windows = q.CGWindowListCopyWindowInfo(
                q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID,
            ) or []
            for window in windows:
                if window.get("kCGWindowLayer") == 0 and window.get("kCGWindowOwnerPID") == pid:
                    return name, str(window.get("kCGWindowName") or "")
            return name, "(no window)"

    def front_verified(self) -> str:
        try:
            front = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=2)
            if front.returncode == 0 and front.stdout.strip():
                info = subprocess.run(
                    ["/usr/bin/lsappinfo", "info", "-only", "name", front.stdout.strip()],
                    capture_output=True, text=True, timeout=2,
                )
                name = re.search(r'"LSDisplayName"="([^"]*)"', info.stdout) or re.search(r'"([^"]+)"', info.stdout)
                if info.returncode == 0 and name:
                    return name.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
        return self.front()[0]

    def clipboard_change_count(self) -> int:
        with objc.autorelease_pool():
            return AppKit.NSPasteboard.generalPasteboard().changeCount()

    def secure_input(self) -> bool:
        try:
            if _secure_event_input()():
                return True
        except (AttributeError, OSError):
            return True
        with objc.autorelease_pool():
            return self._accessibility.focused_secure()

    def locked(self) -> bool:
        session = q.CGSessionCopyCurrentDictionary() or {}
        return bool(session.get("CGSSessionScreenIsLocked"))

    def modifiers_held(self) -> bool:
        return bool(q.CGEventSourceFlagsState(q.kCGEventSourceStateHIDSystemState) & HELD_FLAGS)

    def _post(self, event: q.CGEventRef) -> None:
        q.CGEventSetIntegerValueField(event, q.kCGEventSourceUserData, TAG)
        q.CGEventPost(q.kCGHIDEventTap, event)

    def mouse(self, kind: MouseKind, x: float, y: float, button: Button = "left", clicks: int = 1) -> None:
        native, down, up, drag = MOUSE_EVENTS[button]
        event_type = {"move": q.kCGEventMouseMoved, "down": down, "up": up, "drag": drag}[kind]
        event = q.CGEventCreateMouseEvent(self._source, event_type, (x, y), native)
        if event is None:
            raise BackendError("Could not create a mouse event.")
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, clicks)
        q.CGEventSetFlags(event, 0)
        self._post(event)

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        event = q.CGEventCreateScrollWheelEvent(self._source, q.kCGScrollEventUnitLine, 2, dy, dx)
        if event is None:
            raise BackendError("Could not create a scroll event.")
        q.CGEventSetLocation(event, (x, y))
        q.CGEventSetFlags(event, 0)
        self._post(event)

    def _keyboard_event(self, code: int, down: bool, flags: int = 0, char: str | None = None) -> None:
        event = q.CGEventCreateKeyboardEvent(self._source, code, down)
        if event is None:
            raise BackendError("Could not create a keyboard event.")
        q.CGEventSetFlags(event, flags)
        if char is not None:
            q.CGEventKeyboardSetUnicodeString(event, utf16_length(char), char)
        self._post(event)

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        native = self._pressed_keys.get(name) if not down else None
        code, layout_flags = native if native is not None else resolve_key(name, self._layout_keys)
        flags = layout_flags
        for mod in mods:
            flags |= MODS[mod][1]
        self._keyboard_event(code, down, flags)
        if down:
            self._pressed_keys[name] = (code, layout_flags)
        else:
            self._pressed_keys.pop(name, None)

    def type_char(self, ch: str) -> None:
        if ch == "\n":
            self._keyboard_event(NAMED_KEYS["return"], True)
            self._keyboard_event(NAMED_KEYS["return"], False)
        else:
            self._keyboard_event(0, True, char=ch)
            self._keyboard_event(0, False, char=ch)

    def open_app(self, name: str) -> None:
        try:
            result = subprocess.run(["/usr/bin/open", "-a", name], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            raise BackendError(f"open failed: {exc}") from exc
        if result.returncode:
            raise BackendError(f"open failed: {result.stderr.strip()}")

    def notify(self, text: str) -> None:
        try:
            subprocess.Popen(notify_argv(text))
        except OSError as exc:
            raise BackendError(f"Could not show notification: {exc}") from exc
