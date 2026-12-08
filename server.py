#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==1.30.0",
#   "pillow==13.0.0",
#   "pyobjc-core==13.1; sys_platform == 'darwin'",
#   "pyobjc-framework-Quartz==13.1; sys_platform == 'darwin'",
#   "pyobjc-framework-Cocoa==13.1; sys_platform == 'darwin'",
#   "pyobjc-framework-ApplicationServices==13.1; sys_platform == 'darwin'",
#   "python-xlib==0.33; sys_platform == 'linux'",
# ]
# ///
"""Launch the computer-use MCP server over stdio."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cu.server import main


if __name__ == "__main__":
    main()
