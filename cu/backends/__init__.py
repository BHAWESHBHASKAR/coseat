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
        if os.environ.get("WAYLAND_DISPLAY"):
            raise BackendError(
                "This is a Wayland session, which is not supported yet. Log in with an X11 "
                "(\"Xorg\") session instead.")
        if not os.environ.get("DISPLAY"):
            raise BackendError(
                "DISPLAY is not set, so no X11 display can be reached. Some MCP clients do not "
                "pass it through: add \"env\": {\"DISPLAY\": \":0\"} (your display) to this "
                "server's MCP config.")
        module, class_name = "linux_x11", "LinuxX11Backend"
    else:
        raise BackendError(f"No computer-use backend supports platform {sys.platform!r}.")
    try:
        factory = getattr(import_module(f".{module}", __name__), class_name)
    except (ImportError, AttributeError) as exc:
        raise BackendError(f"The {module} backend is unavailable: {exc}") from exc

    return factory(on_pause=on_pause) if module == "macos" else factory()
