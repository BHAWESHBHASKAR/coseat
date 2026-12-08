"""End to end on Linux X11: the MCP tool layer (all co-presence guards) driving the real backend.

Runs inside docker/linux-x11/run_tests.sh (Xvfb + openbox). Skipped elsewhere.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

if not os.environ.get("DISPLAY"):
    pytest.skip("DISPLAY is not set", allow_module_level=True)
pytest.importorskip("Xlib")

from cu.backends.linux_x11 import LinuxX11Backend  # noqa: E402
from cu.server import ComputerTools  # noqa: E402

TK_APP = Path(__file__).resolve().parents[2] / "docker" / "linux-x11" / "tk_entry_app.py"


def _until(pred, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def tk(tmp_path):
    out, events, ready = tmp_path / "out.txt", tmp_path / "ev.jsonl", tmp_path / "ready"
    proc = subprocess.Popen([sys.executable, str(TK_APP), "--out", str(out),
                             "--events", str(events), "--ready", str(ready)])
    assert _until(ready.exists), "Tk app did not start"
    yield out
    proc.terminate()
    proc.wait(timeout=5)


@pytest.fixture
def tools():
    backend = LinuxX11Backend()
    t = ComputerTools(backend)
    t.start()
    assert _until(backend.input_monitor_alive, 5), "input monitor did not come up"
    yield t
    t.stop()
    backend.close()


def _text(result):
    return result[-1] if isinstance(result, list) else result


def test_tools_drive_x11_with_guards(tools, tk):
    shot = _text(tools.screenshot())
    assert shot.startswith("image "), shot
    # click into the Tk entry through the guarded coordinate path (window at 60,60 480x160)
    frame = tools.state.frame
    sx = frame.size[0] / frame.display.width
    r = tools.click(int(300 * sx), int(140 * sx))
    assert r.startswith("done"), r
    assert tools.get_context().startswith("front:")
    sample = "Guarded é €"
    r = tools.type_text(sample)
    assert r.startswith("done"), r
    assert _until(lambda: tk.exists() and tk.read_text(encoding="utf-8") == sample), tk.read_text(encoding="utf-8")
    # the agent's own injected input must not be counted as the user's
    assert "USER input" not in tools.get_context()


def test_wrong_expect_app_is_refused(tools, tk):
    tools.get_context()
    r = tools.key("ctrl+w", expect_app="Definitely Not This App")
    assert r.startswith("NOT DONE") and "Expected" in r


def test_click_without_screenshot_is_refused(tools, tk):
    tools.state.frame = None
    r = tools.click(10, 10)
    assert r.startswith("NOT DONE")
