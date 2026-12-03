"""What a launch does with the window (#2100, #2007); pure. Default: web UI."""
from __future__ import annotations

from collections.abc import Mapping

import web_launch

FLAGS = ("--minimised", "--minimized")


def requested(args: list[str]) -> bool:
    """True when the command line asks for a quiet, minimised start."""
    return any(arg in FLAGS for arg in args)


def intent(args: list[str], *, window_exists: bool,
           env: Mapping[str, str] | None = None) -> str:
    """Return what a launch should do with the window.

    ``web``      leave the window unpresented, open the web UI (ordinary launch);
    ``show``     present and focus it (``--native-window`` opt-in);
    ``minimise`` build it and leave it minimised (first quiet launch);
    ``keep``     quiet relaunch of a primary with a window: leave it as is.
    """
    if requested(args):
        return "keep" if window_exists else "minimise"
    return "show" if web_launch.native_requested(args, env) else "web"
