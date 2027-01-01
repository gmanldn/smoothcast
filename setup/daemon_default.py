"""Default launch = supervised headless daemon + web UI in a browser (#2007 slice 9).

GTK-free and import-light so ``launch.py`` can route here before any GUI startup.
Since the cutover this is the only launch: no native window, no ``--gtk``, no fallback
(owner ruling, #2007). ``--web-daemon``/``--web`` and ``SMOOTHCAST_LAUNCH`` are accepted and
ignored. ``--boot`` starts only the service, with no browser.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

DEFAULT_MODE = "daemon"
MODE_ENV = "SMOOTHCAST_LAUNCH"  # legacy; ignored since the cutover
FLAG = "--web-daemon"
BOOT_FLAG = "--boot"
FOREGROUND_FLAG = "--foreground"  # with --boot; SMOOTHCAST_BOOT_FOREGROUND=1 still works


def selected(args: list[str], env: Mapping[str, str] | None = None) -> bool:
    """Always True: the daemon is the only launch since the GTK cutover (#2007)."""
    return True


def run(args: list[str], *, python: str | os.PathLike | None = None, root: Path,
        env: Mapping[str, str] | None = None, app_root: Path | None = None,
        running: Callable[[], bool] | None = None,
        start: Callable[..., int] | None = None, attach: Callable[..., int] | None = None) -> int:
    """Start (or attach to) the sc-core daemon and open the web UI. Returns an exit status."""
    # ``src`` is importable here: the root ``sc.py`` entry wires it (#690).
    import browser_open
    import daemon_launch
    import daemon_service

    running = running or daemon_launch.core_running
    start = start or daemon_launch.start
    attach = attach or daemon_launch.attach
    import start_minimised
    # The updater's quiet restart (--minimised) must not raise a browser over the user's
    # work (#2100): the URL is still printed and the daemon serves as usual.
    quiet = (BOOT_FLAG in args or start_minimised.requested(args)
             or bool((os.environ if env is None else env).get(daemon_launch.BROWSER_FREE_ENV)))
    opener = None if quiet else browser_open.launch_opener()
    environment = dict(os.environ if env is None else env)
    # Foreground: an OS service manager owns this process. The marker never reaches the child.
    foreground = (BOOT_FLAG in args and (FOREGROUND_FLAG in args or bool(
        environment.pop(daemon_service.FOREGROUND_ENV, ""))))
    environment.pop(daemon_service.FOREGROUND_ENV, None)
    if running():
        if foreground:  # never wait on a daemon this service did not spawn
            print("SmoothCast: a daemon already owns this profile; the service has nothing to "
                  "supervise.", file=sys.stderr, flush=True)
            return daemon_launch.ALREADY_RUNNING
        extra = {}
        if python and not Path("/proc").is_dir() and importlib.util.find_spec("psutil") is None:
            # This Python cannot tell whose process the daemon is; SmoothCast's own can.
            import core_process
            info = core_process.runtime_process_info(python, environment)
            extra["verify"] = lambda pid: core_process.is_core_process(pid, process_info=info)
        return attach(opener=opener, quiet=quiet, **extra)
    # Preserve the actual owner mode across updater children, even before the
    # global GTK cutover. Boot must not turn back into a local window on restart.
    environment[MODE_ENV] = "daemon"
    if BOOT_FLAG in args:
        environment[daemon_launch.BROWSER_FREE_ENV] = "1"
    source_root = app_root or root
    command = [str(python or sys.executable), str(source_root / "src" / "sc_core_daemon.py")]
    if foreground:
        return daemon_service.run_foreground(start, command, cwd=source_root, env=environment,
                                            opener=opener, quiet=quiet)
    return start(command, cwd=source_root, env=environment, opener=opener, quiet=quiet)
