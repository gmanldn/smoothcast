"""How the daemon child is spawned: detached, or attached to a supervising service.

A leaf module so ``daemon_launch`` (which spawns) and ``daemon_service`` (which
supervises and calls ``daemon_launch``) need not import each other.
"""
from __future__ import annotations

import os

_attached: list | None = None  # set by run_foreground: spawn keeps the child instead of detaching


def attach(children: list | None) -> None:
    """Collect spawned children into *children* (None restores detaching)."""
    global _attached
    _attached = children


def is_windows() -> bool:
    return os.name == "nt"


def spawn_options(windows: bool, sp) -> tuple[dict, list | None]:
    """Popen options and the attached-children list (None = detach as before)."""
    attached = _attached
    if windows:
        # Attached: no DETACHED_PROCESS, so the child shares the console and Ctrl+Break works.
        flags = 0 if attached is not None else getattr(sp, "DETACHED_PROCESS", 0)
        return {"creationflags": flags | getattr(sp, "CREATE_NEW_PROCESS_GROUP", 0)}, attached
    return ({} if attached is not None else {"start_new_session": True}), attached
