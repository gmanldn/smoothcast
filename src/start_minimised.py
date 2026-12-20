"""Quiet start (#2100): the updater's relaunch must not raise a browser; pure.

Since the GTK cutover (#2007) there is no window to minimise: ``--minimised`` only
stops the launch from opening the web UI. The URL is still printed.
"""
from __future__ import annotations

FLAGS = ("--minimised", "--minimized")


def requested(args: list[str]) -> bool:
    """True when the command line asks for a quiet start."""
    return any(arg in FLAGS for arg in args)
