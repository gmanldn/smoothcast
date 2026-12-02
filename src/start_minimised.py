"""Decide whether a launch should leave the window minimised (#2100).

An ordinary user launch must end with a visible, focused window. An automated
relaunch (update, bounce) passes ``--minimised`` so it returns quietly. The
decision is pure so it can be tested without GTK.
"""
from __future__ import annotations

FLAGS = ("--minimised", "--minimized")


def requested(args: list[str]) -> bool:
    """True when the command line asks for a quiet, minimised start."""
    return any(arg in FLAGS for arg in args)


def intent(args: list[str], *, window_exists: bool) -> str:
    """Return what a launch should do with the window.

    ``show``     present and focus it (every ordinary launch);
    ``minimise`` build it and leave it minimised (first quiet launch);
    ``keep``     a quiet relaunch reached a primary that already has a window:
                 leave it exactly as the user has it.
    """
    if not requested(args):
        return "show"
    return "keep" if window_exists else "minimise"
