"""
Console configuration and encoding utilities for Edge Tools.
"""

import sys


def setup_utf8_console() -> None:
    """Ensure stdin, stdout, and stderr use UTF-8 on Windows consoles."""
    if sys.platform != "win32":
        return
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
