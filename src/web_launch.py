"""Open the web UI for a default launch instead of the native window (#2007). GTK-free.

The primary keeps its window unpresented and waits (bounded) for the portal to
bind, then prints the host URL and opens the browser. If the portal never comes
up the caller presents the native window, so the user is never left without a UI.
"""
from __future__ import annotations

import os
import sys
import webbrowser
from collections.abc import Callable, Mapping
from typing import Any, TextIO

# TEMPORARY (#2007): the opt-in flag/env and the GIVE_UP_S window fallback below
# are transition scaffolding. Owner decision: delete both in the PR that removes
# GTK (end state has no opt-in flag and no automatic native-window fallback).
NATIVE_FLAGS = ("--native-window",)  # explicit opt-in to the legacy GTK window
# `--web` needs no handling: unknown flags are ignored and web is the default (packaging entries).
NATIVE_ENV = "SMOOTHCAST_NATIVE_WINDOW"

POLL_MS = 500
GIVE_UP_S = 20.0  # TEMPORARY native-window fallback; see above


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


def native_requested(args: list[str], env: Mapping[str, str] | None = None) -> bool:
    """True when the user opted into the legacy native window."""
    source = os.environ if env is None else env
    return any(arg in NATIVE_FLAGS for arg in args) or source.get(NATIVE_ENV) == "1"
