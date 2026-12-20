"""Open the web UI in the user's browser (#2007). GTK-free.

Launchers print the host URL and open the browser once the daemon's portal is bound.
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any, TextIO

POLL_MS = 500


def host_url(portal: Any) -> str | None:
    """The host browser URL of a running portal, or None while it is not bound."""
    url = getattr(portal, "url", None)
    return url if isinstance(url, str) and url.startswith("http://") else None


def open_web_ui(url: str, *, out: TextIO | None = None,
                opener: Callable[[str], bool] | None = None) -> bool:
    """Print the URL (always) and ask the default browser to open it."""
    print(f"SmoothCast web UI: {url}", file=out or sys.stderr, flush=True)
    try:
        if opener is None:
            # Every caller, including direct daemon attach/start, shares the lease.
            from browser_open import launch_opener
            opener = launch_opener()
        return bool(opener(url))
    except Exception:  # noqa: BLE001 - a missing browser must never break the launch
        return False
