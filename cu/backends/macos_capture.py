"""Fast screen capture on macOS through a small ScreenCaptureKit helper process.

macOS can stop serving in-process capture (Quartz and ScreenCaptureKit alike) to a Python
interpreter it has throttled: every call then stalls for 5 s. A separately built helper is not
affected, and ScreenCaptureKit is the supported API anyway. The helper is compiled once from
macos_capture.swift with the Xcode command line tools and cached; without them, callers fall back.
"""
from __future__ import annotations

import hashlib
import os
import select
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image as PILImage
from PIL.Image import Image

SOURCE = Path(__file__).with_name("macos_capture.swift")
CACHE = Path(os.environ.get("CU_CACHE_DIR", Path.home() / "Library" / "Caches" / "coseat"))
REPLY_TIMEOUT = 2.0  # s for the reply header; the helper normally answers in ~40 ms
FIRST_REPLY_TIMEOUT = 10.0  # s; a new helper's first ScreenCaptureKit call can be slow


class CaptureUnavailable(Exception):
    pass


def _swiftc() -> str | None:
    found = shutil.which("swiftc")
    if found:
        return found
    try:
        out = subprocess.run(["/usr/bin/xcrun", "--find", "swiftc"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    path = out.stdout.strip()
    return path if out.returncode == 0 and path else None


def build() -> Path:
    """Path to the compiled helper, compiling it on first use (takes a few seconds)."""
    source = SOURCE.read_bytes()
    binary = CACHE / f"cu-capture-{hashlib.sha256(source).hexdigest()[:16]}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    compiler = _swiftc()
    if compiler is None:
        raise CaptureUnavailable("no Swift compiler (install the Xcode command line tools)")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as work:
        built = Path(work) / "cu-capture"
        result = subprocess.run([compiler, "-O", str(SOURCE), "-o", str(built)],
                                capture_output=True, text=True, timeout=300)
        if result.returncode != 0 or not built.is_file():
            raise CaptureUnavailable(f"could not build the capture helper: {result.stderr.strip()[:300]}")
        os.replace(built, binary)  # atomic, so concurrent servers never run a half-written file
    return binary


class CaptureHelper:
    def __init__(self, binary: Path) -> None:
        self._binary = binary
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._answered = False

    def _process(self) -> subprocess.Popen[bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen([str(self._binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, bufsize=0)
            self._answered = False
        return self._proc

    def close(self) -> None:
        with self._lock:
            if self._proc is not None:
                self._proc.kill()
                self._proc = None

    def capture(self, display_id: int) -> Image:
        with self._lock:
            proc = self._process()
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(f"capture {display_id}\n".encode())
                header = self._line(proc.stdout.fileno(), REPLY_TIMEOUT if self._answered else FIRST_REPLY_TIMEOUT)
                self._answered = True
                parts = header.split()
                if parts[:1] != ["ok"] or len(parts) != 3:
                    raise CaptureUnavailable(header[4:] if header.startswith("err ") else f"bad reply {header!r}")
                width, height = int(parts[1]), int(parts[2])
                data = self._read(proc.stdout.fileno(), width * height * 4)
            except (OSError, ValueError, CaptureUnavailable):
                proc.kill()  # a half-read reply would desync the stream: start over next time
                self._proc = None
                raise
        return PILImage.frombuffer("RGB", (width, height), data, "raw", "BGRX", 0, 1)

    @staticmethod
    def _line(fd: int, timeout: float = REPLY_TIMEOUT) -> str:
        line = bytearray()
        while not line.endswith(b"\n"):
            ready, _, _ = select.select([fd], [], [], timeout)
            if not ready:
                raise CaptureUnavailable("the capture helper did not answer")
            chunk = os.read(fd, 1)
            if not chunk:
                raise CaptureUnavailable("the capture helper exited")
            line += chunk
        return line.decode(errors="replace").strip()

    @staticmethod
    def _read(fd: int, size: int) -> bytearray:
        data = bytearray(size)
        view = memoryview(data)
        got = 0
        while got < size:
            ready, _, _ = select.select([fd], [], [], REPLY_TIMEOUT)
            if not ready:
                raise CaptureUnavailable("the capture helper stalled mid-image")
            count = os.readv(fd, [view[got:]])
            if count == 0:
                raise CaptureUnavailable("the capture helper exited mid-image")
            got += count
        return data
