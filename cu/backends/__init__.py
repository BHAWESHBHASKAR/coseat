"""Select a desktop backend without importing native libraries on other platforms."""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from importlib import import_module

from cu.backends.base import Backend, BackendError


def get_backend(*, on_pause: Callable[[str], None] | None = None) -> Backend:
    if sys.platform == "darwin":
        module, class_name = "macos", "MacOSBackend"
    elif sys.platform == "win32":
        module, class_name = "windows", "WindowsBackend"
    elif sys.platform.startswith("linux"):
        if not os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            raise BackendError("Linux requires an X11 session (DISPLAY set, WAYLAND_DISPLAY unset).")
        module, class_name = "linux_x11", "LinuxX11Backend"
    else:
        raise BackendError(f"No computer-use backend supports platform {sys.platform!r}.")
    try:
        factory = getattr(import_module(f".{module}", __name__), class_name)
    except (ImportError, AttributeError) as exc:
        raise BackendError(f"The {module} backend is unavailable: {exc}") from exc

    return factory(on_pause=on_pause) if module == "macos" else factory()
