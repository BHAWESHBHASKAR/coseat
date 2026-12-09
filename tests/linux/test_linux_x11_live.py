"""Live integration tests for LinuxX11Backend against a real Xvfb + openbox + dbus session.

Run inside docker/linux-x11/run_tests.sh. Skipped automatically when DISPLAY is unset or
python-xlib is unavailable.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

if not os.environ.get("DISPLAY"):
    pytest.skip("DISPLAY is not set; skipping live X11 tests", allow_module_level=True)

pytest.importorskip("Xlib")

from cu.backends.base import Backend  # noqa: E402
from cu.backends.linux_x11 import LinuxX11Backend  # noqa: E402

TK_APP = Path(__file__).resolve().parents[2] / "docker" / "linux-x11" / "tk_entry_app.py"


def _wait_until(pred: Any, timeout: float = 5.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return False


@pytest.fixture
def backend() -> LinuxX11Backend:
    b = LinuxX11Backend()
    yield b
    b.close()


def test_displays_and_capture_match_screen_size(backend: LinuxX11Backend) -> None:
    assert isinstance(backend, Backend)
    disps = backend.displays()
    assert len(disps) >= 1
    main = next(d for d in disps if d.main)
    assert (main.x, main.y) == (0, 0)
    # Compare with the X server's own root window size (1280x720 under the test Xvfb, other sizes on
    # a real desktop) through a separate connection, so the backend is not checked against itself.
    from Xlib import display as xdisplay

    probe = xdisplay.Display()
    try:
        screen = probe.screen()
        assert (main.width, main.height) == (screen.width_in_pixels, screen.height_in_pixels)
    finally:
        probe.close()

    img = backend.capture()
    assert img.mode == "RGB"
    assert img.size == (main.width, main.height)


def test_tk_entry_front_injection_and_modifier_suppression(
    backend: LinuxX11Backend, tmp_path: Path
) -> None:
    out_file = tmp_path / "tk_text.txt"
    events_file = tmp_path / "tk_events.jsonl"
    ready_file = tmp_path / "tk_ready"

    proc = subprocess.Popen(
        [
            sys.executable,
            str(TK_APP),
            "--out",
            str(out_file),
            "--events",
            str(events_file),
            "--ready",
            str(ready_file),
        ]
    )
    try:
        assert _wait_until(ready_file.exists, timeout=6.0), "Tk app did not become ready"

        # Click inside the Tk window (geometry 480x160+60+60 -> center ~300, 140)
        backend.mouse("move", 300, 140)
        backend.mouse("down", 300, 140, button="left")
        backend.mouse("up", 300, 140, button="left")

        assert _wait_until(
            lambda: "cu_tk_test" in backend.front_verified().lower()
            or "tk" in backend.front_verified().lower()
            or "cu tk entry" in backend.front()[1].lower(),
            timeout=5.0,
        ), f"front() did not identify Tk window: {backend.front()!r}"

        app, title = backend.front()
        verified = backend.front_verified()
        assert app == verified
        assert "CU Tk Entry" in title or "cu_tk_test" in app.lower()

        # Type ASCII + shifted + layout-unmapped Unicode character ('€')
        sample = "Hello X11! €"
        for ch in sample:
            backend.type_char(ch)

        assert _wait_until(
            lambda: out_file.exists() and out_file.read_text(encoding="utf-8") == sample,
            timeout=5.0,
        ), f"Expected {sample!r} in Tk entry, got {out_file.read_text(encoding='utf-8')!r}"

        # Mouse events must NOT carry held modifiers (hold Shift, click, verify state bit 0x1 is 0)
        events_file.write_text("", encoding="utf-8")
        backend.key("shift", True, frozenset({"shift"}))
        try:
            assert backend.modifiers_held() is True
            backend.mouse("down", 300, 140, button="left")
            backend.mouse("up", 300, 140, button="left")
        finally:
            backend.key("shift", False, frozenset())
        assert backend.modifiers_held() is False

        assert _wait_until(
            lambda: events_file.exists() and bool(events_file.read_text(encoding="utf-8").strip()),
            timeout=3.0,
        )
        first_ev = json.loads(events_file.read_text(encoding="utf-8").splitlines()[0])
        assert (first_ev["state"] & 0x1) == 0, f"Shift leaked into mouse event: {first_ev}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_self_vs_other_agent_classification(backend: LinuxX11Backend) -> None:
    received: list[tuple[str, str, tuple[int, int] | None]] = []
    lock = threading.Lock()

    def on_input(who: str, kind: str, pos: tuple[int, int] | None) -> None:
        with lock:
            received.append((who, kind, pos))

    backend.start(on_input)
    assert backend.input_monitor_alive() is True

    # 1. Inject our own events -> MUST be classified "self" and NEVER forwarded to on_input
    backend.mouse("move", 200, 200)
    backend.mouse("down", 200, 200, button="left")
    backend.mouse("up", 200, 200, button="left")
    backend.scroll(200, 200, dx=0, dy=-2)
    backend.key("a", True, frozenset())
    backend.key("a", False, frozenset())
    time.sleep(0.35)
    with lock:
        assert received == [], f"Self-injected events leaked into on_input: {received}"

    # 2. A second process injects XTEST events -> MUST be classified "other-agent"
    other_code = (
        "from Xlib import X, XK, display; "
        "from Xlib.ext import xtest; "
        "d = display.Display(); "
        "kc = d.keysym_to_keycode(XK.XK_b); "
        "xtest.fake_input(d, X.KeyPress, detail=kc); "
        "xtest.fake_input(d, X.KeyRelease, detail=kc); "
        "xtest.fake_input(d, X.ButtonPress, detail=1); "
        "xtest.fake_input(d, X.ButtonRelease, detail=1); "
        "d.sync(); "
        "d.close()"
    )
    subprocess.run([sys.executable, "-c", other_code], check=True, timeout=5.0)

    def saw_other_agent() -> bool:
        with lock:
            kinds = {(w, k) for w, k, _ in received}
            return ("other-agent", "key") in kinds and ("other-agent", "click") in kinds

    assert _wait_until(saw_other_agent, timeout=3.0), f"Did not see other-agent events: {received}"
    with lock:
        assert all(w == "other-agent" for w, _, _ in received), f"Unexpected classification: {received}"


def test_clipboard_counter_increments_on_xclip(backend: LinuxX11Backend) -> None:
    backend.start(lambda w, k, p: None)
    assert backend.input_monitor_alive() is True

    before = backend.clipboard_change_count()
    # xclip forks into the background to serve the selection; close pipes so run() doesn't hang
    p = subprocess.Popen(
        ["xclip", "-selection", "clipboard", "-i"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    assert p.stdin is not None
    p.stdin.write(b"clipboard-test-1")
    p.stdin.close()
    p.wait(timeout=3.0)

    assert _wait_until(
        lambda: backend.clipboard_change_count() > before,
        timeout=3.0,
    ), f"clipboard_change_count did not increment (stayed {before})"

    # PRIMARY selection must NOT increment the CLIPBOARD counter
    after_clip = backend.clipboard_change_count()
    p2 = subprocess.Popen(
        ["xclip", "-selection", "primary", "-i"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    assert p2.stdin is not None
    p2.stdin.write(b"primary-selection-only")
    p2.stdin.close()
    p2.wait(timeout=3.0)
    time.sleep(0.25)
    assert backend.clipboard_change_count() == after_clip


def test_secure_input_detects_active_keyboard_grab(backend: LinuxX11Backend, tmp_path: Path) -> None:
    assert backend.secure_input() is False
    grabbed_file = tmp_path / "grabbed"
    release_file = tmp_path / "release"
    grabber = (
        "import time; from pathlib import Path; "
        "from Xlib import X, display; "
        "d = display.Display(); root = d.screen().root; "
        "st = root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime); "
        "d.sync(); "
        f"Path({str(grabbed_file)!r}).write_text(str(st)); "
        f"end = time.time() + 5.0\n"
        f"while time.time() < end and not Path({str(release_file)!r}).exists(): time.sleep(0.05)\n"
        "d.ungrab_keyboard(X.CurrentTime); d.sync(); d.close()"
    )
    proc = subprocess.Popen([sys.executable, "-c", grabber])
    try:
        assert _wait_until(grabbed_file.exists, timeout=3.0)
        assert backend.secure_input() is True
    finally:
        release_file.write_text("go")
        proc.wait(timeout=3.0)
    assert backend.secure_input() is False


def test_notify_argv_safety(
    backend: LinuxX11Backend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record_file = tmp_path / "notify_argv.json"
    pwned_file = tmp_path / "pwned"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_notify = fake_bin / "notify-send"
    fake_notify.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(record_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    fake_notify.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ.get('PATH', '')}")

    payload = f"--expire-time=0; $(touch {pwned_file}) 'single' \"double\""
    backend.notify(payload)

    assert _wait_until(record_file.exists, timeout=3.0)
    recorded = json.loads(record_file.read_text(encoding="utf-8"))
    assert recorded == ["--", "Computer Use", payload]
    assert not pwned_file.exists()
