"""Open the web UI for a default launch instead of the native window (#2007). GTK-free.

The primary keeps its window unpresented and waits (bounded) for the portal to
bind, then prints the host URL and opens the browser. If the portal never comes
up the caller presents the native window, so the user is never left without a UI.
"""
from __future__ import annotations

import sys
import webbrowser
from collections.abc import Callable
from typing import Any, TextIO

POLL_MS = 500
GIVE_UP_S = 20.0


def host_url(portal: Any) -> str | None:
    """The host browser URL of a running portal, or None while it is not bound."""
    url = getattr(portal, "url", None)
    return url if isinstance(url, str) and url.startswith("http://") else None


def open_web_ui(url: str, *, out: TextIO | None = None,
                opener: Callable[[str], bool] = webbrowser.open) -> bool:
    """Print the URL (always) and ask the default browser to open it."""
    print(f"SmoothCast web UI: {url}", file=out or sys.stderr, flush=True)
    try:
        return bool(opener(url))
    except Exception:  # noqa: BLE001 - a missing browser must never break the launch
        return False
