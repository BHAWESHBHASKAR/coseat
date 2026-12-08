"""Win32 integration tests for a Windows CI runner with an interactive desktop.

Run in a dedicated logged-in session with Notepad installed and no concurrent desktop use.
"""

from __future__ import annotations

import ctypes as c
import subprocess
import sys
import time
from collections.abc import Callable
from queue import SimpleQueue

import pytest

from cu.backends import windows as win

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires an interactive Windows desktop")


def _wait_for(condition: Callable[[], bool], description: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    pytest.fail(f"Timed out waiting for {description}")


def test_capture_main_display_at_native_resolution():
    backend = win.WindowsBackend()
    user = backend._win32().user
    user.GetSystemMetrics.argtypes = [c.c_int]
    user.GetSystemMetrics.restype = c.c_int
    with backend._physical_dpi():
        size = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    assert min(size) > 0
    image = backend.capture()
    assert image.mode == "RGB"
    assert image.size == size
    main = next(display for display in backend.displays() if display.main)
    assert (main.x, main.y) == (0, 0)


def _read_edit(user: c.WinDLL, hwnd: int) -> str:
    text = c.create_unicode_buffer(1024)
    result = win.WPARAM()
    ok = user.SendMessageTimeoutW(hwnd, 0x000D, len(text), c.addressof(text), 0x0002, 1000, c.byref(result))
    assert ok, "WM_GETTEXT failed"
    return text.value.replace("\r\n", "\n")


def test_notepad_text_and_injected_event_attribution(tmp_path):
    path = tmp_path / f"cu-windows-{tmp_path.name}.txt"
    path.touch()
    backend = win.WindowsBackend()
    user = backend._win32().user
    win._bind(user, "SendMessageTimeoutW", win.LPARAM, win.HANDLE, win.UINT, win.WPARAM, win.LPARAM,
              win.UINT, win.UINT, win.P(win.WPARAM))
    win._bind(user, "PostMessageW", win.BOOL, win.HANDLE, win.UINT, win.WPARAM, win.LPARAM)

    events = SimpleQueue()
    backend.start(lambda *event: events.put(event))
    monitor = backend._monitor
    assert monitor is not None
    _wait_for(lambda: monitor.alive() or monitor.error is not None, "Raw Input and both attribution hooks")
    assert monitor.alive(), monitor.error

    process = subprocess.Popen(["notepad.exe", str(path)])
    window = focus = pointer = None
    try:
        def edit_ready() -> bool:
            nonlocal window, focus
            app, title = backend.front()
            if app.casefold() != "notepad.exe" or path.stem not in title:
                return False
            hwnd = user.GetForegroundWindow()
            thread, _ = backend._window_identity(hwnd)
            control = backend._focus(thread)
            if not control:
                return False
            name = c.create_unicode_buffer(256)
            user.GetClassNameW(control, name, len(name))
            if not name.value.casefold().startswith(("edit", "richedit")):
                return False
            window, focus = hwnd, control
            return True

        _wait_for(edit_ready, f"the edit control for {path.name}", timeout=15.0)
        assert backend.front_verified().casefold() == "notepad.exe"
        assert not backend.locked()
        assert not backend.secure_input()
        assert not backend.modifiers_held()

        text = "AΩ🙂\nZ"
        before_mouse, before_keyboard = monitor._seen_self
        pointer = backend.pointer()
        main = next(display for display in backend.displays() if display.main)
        center = main.width // 2, main.height // 2
        target = (center[0] + 1, center[1]) if pointer == center else center
        backend.mouse("move", *target)
        for char in text:
            backend.type_char(char)

        _wait_for(lambda: _read_edit(user, focus) == text, "the injected Unicode text")
        _wait_for(lambda: monitor._seen_self[0] > before_mouse and monitor._seen_self[1] > before_keyboard,
                  "both hooks to recognize their own injected events")

        # A different process stamp exercises the reporting side of the same native hook.
        other_tag = win._tag(backend._tag ^ 1)
        backend._send([win._key_input(0, down, other_tag, scan=ord("!")) for down in (True, False)])
        _wait_for(lambda: _read_edit(user, focus) == text + "!", "the second agent's input")
        assert events.get(timeout=5) == ("other-agent", "key", None)
        assert events.get(timeout=5) == ("other-agent", "key", None)
        assert events.empty(), "The backend reported its own input"
        assert backend.input_monitor_alive()
    finally:
        if pointer is not None:
            backend.mouse("move", *pointer)
        if window and focus and user.GetForegroundWindow() == window and path.stem in backend.front()[1]:
            # The dedicated test window should close without a save prompt.
            result = win.WPARAM()
            user.SendMessageTimeoutW(focus, 0x00B9, 0, 0, 0x0002, 1000, c.byref(result))  # EM_SETMODIFY
            user.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
        if process.poll() is None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=3)
