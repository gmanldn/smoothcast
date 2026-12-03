"""Decide what a launch does with the native window (#2100, #2007).

The web UI is the primary interface: an ordinary launch keeps the GTK window
unpresented and opens the web UI in the browser. ``--native-window`` (or
``SMOOTHCAST_NATIVE_WINDOW=1``) opts back into the legacy visible window while
the GTK GUI is retired. An automated relaunch (update, bounce) passes
``--minimised`` so it returns quietly. The decision is pure so it can be tested
without GTK.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

FLAGS = ("--minimised", "--minimized")
NATIVE_FLAGS = ("--native-window",)
NATIVE_ENV = "SMOOTHCAST_NATIVE_WINDOW"


def native_requested(args: list[str], env: Mapping[str, str] | None = None) -> bool:
    """True when the user opted into the legacy native window."""
    source = os.environ if env is None else env
    return any(arg in NATIVE_FLAGS for arg in args) or source.get(NATIVE_ENV) == "1"


def requested(args: list[str]) -> bool:
    """True when the command line asks for a quiet, minimised start."""
    return any(arg in FLAGS for arg in args)


def intent(args: list[str], *, window_exists: bool,
           env: Mapping[str, str] | None = None) -> str:
    """Return what a launch should do with the window.

    ``web``      leave the window unpresented, open the web UI (ordinary launch);
    ``show``     present and focus it (``--native-window`` opt-in);
    ``minimise`` build it and leave it minimised (first quiet launch);
    ``keep``     a quiet relaunch reached a primary that already has a window:
                 leave it exactly as the user has it.
    """
    if requested(args):
        return "keep" if window_exists else "minimise"
    return "show" if native_requested(args, env) else "web"
