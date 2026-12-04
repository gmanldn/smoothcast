"""Default launch = supervised headless daemon + web UI in a browser (#2007 slice 9).

GTK-free and import-light so ``launch.py`` routes here before anything else. Since the
cutover this is the only launch: there is no native window, no ``--gtk`` opt-in and no
fallback (owner ruling, #2007). ``--web-daemon``/``--web`` and ``SMOOTHCAST_LAUNCH`` from
older entries and scripts are accepted and ignored.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

DEFAULT_MODE = "daemon"
MODE_ENV = "SMOOTHCAST_LAUNCH"  # legacy; ignored since the cutover
FLAG = "--web-daemon"


def selected(args: list[str], env: Mapping[str, str] | None = None) -> bool:
    """Always True: the daemon is the only launch since the GTK cutover (#2007)."""
    return True


def run(args: list[str], *, python: str | os.PathLike | None = None, root: Path,
        env: Mapping[str, str] | None = None, running: Callable[[], bool] | None = None,
        start: Callable[..., int] | None = None, attach: Callable[..., int] | None = None) -> int:
    """Start (or attach to) the sc-core daemon and open the web UI. Returns an exit status."""
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    import browser_open
    import daemon_launch

    command = [str(python or sys.executable), str(root / "src" / "sc_core_daemon.py")]
    return daemon_launch.main(args, root=root, command=command, env=env,
                              opener=browser_open.make_opener(), running=running,
                              start_daemon=start, attach_daemon=attach)
