"""The capture helper's pipe protocol, against stand-in helper scripts."""
from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from cu.backends import macos_capture
from cu.backends.macos_capture import CaptureHelper, CaptureUnavailable

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses select on pipes")


def helper(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "helper.py"
    script.write_text(f"import sys\nout = sys.stdout.buffer\n{body}\n")
    path = tmp_path / "helper"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n')  # shebangs cannot hold spaces
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


GOOD = '''
for line in sys.stdin:
    out.write(b"ok 2 1\\n" + bytes([1, 2, 3, 0, 4, 5, 6, 0]))  # BGRX
    out.flush()
'''


def test_capture_decodes_bgrx_pixels_and_reuses_the_process(tmp_path):
    capture = CaptureHelper(helper(tmp_path, GOOD))
    for _ in range(2):
        image = capture.capture(1)
        assert image.size == (2, 1) and image.mode == "RGB"
        assert [image.getpixel((0, 0)), image.getpixel((1, 0))] == [(3, 2, 1), (6, 5, 4)]
    first = capture._proc
    capture.capture(1)
    assert capture._proc is first
    capture.close()


def test_error_reply_raises_and_restarts_the_helper(tmp_path):
    capture = CaptureHelper(helper(tmp_path, '''
for line in sys.stdin:
    out.write(b"err no display 7\\n"); out.flush()
'''))
    with pytest.raises(CaptureUnavailable, match="no display 7"):
        capture.capture(7)
    assert capture._proc is None


def test_a_silent_or_dead_helper_does_not_hang(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_capture, "REPLY_TIMEOUT", 0.3)
    silent = CaptureHelper(helper(tmp_path, "import time\ntime.sleep(30)"))
    with pytest.raises(CaptureUnavailable, match="did not answer"):
        silent.capture(1)
    dead = CaptureHelper(helper(tmp_path, "sys.exit(0)"))
    with pytest.raises((CaptureUnavailable, OSError)):
        dead.capture(1)


def test_short_image_is_an_error_not_a_garbled_frame(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_capture, "REPLY_TIMEOUT", 0.3)
    capture = CaptureHelper(helper(tmp_path, '''
sys.stdin.readline()
out.write(b"ok 2 1\\n" + bytes(4)); out.flush()
import time; time.sleep(30)
'''))
    with pytest.raises(CaptureUnavailable, match="mid-image"):
        capture.capture(1)


def test_build_without_a_compiler_reports_why(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_capture, "CACHE", tmp_path)
    monkeypatch.setattr(macos_capture, "_swiftc", lambda: None)
    with pytest.raises(CaptureUnavailable, match="Xcode command line tools"):
        macos_capture.build()


def test_build_reuses_the_cached_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_capture, "CACHE", tmp_path)
    monkeypatch.setattr(macos_capture, "_swiftc", lambda: pytest.fail("should not compile"))
    import hashlib
    digest = hashlib.sha256(macos_capture.SOURCE.read_bytes()).hexdigest()[:16]
    cached = helper(tmp_path, GOOD).rename(tmp_path / f"cu-capture-{digest}")
    assert macos_capture.build() == cached
