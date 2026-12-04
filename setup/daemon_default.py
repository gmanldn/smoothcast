"""Default launch = supervised headless daemon + web UI in a browser (#2007 slice 9).

GTK-free and import-light so ``launch.py`` can route here before any GUI startup.
``DEFAULT_MODE`` flips to ``"daemon"`` in the cutover PR; until then the daemon launch
is opt-in via ``SMOOTHCAST_LAUNCH=daemon`` or ``--web-daemon``. ``--boot`` explicitly starts only the service.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

DEFAULT_MODE = "native"  # cutover PR sets "daemon" (gated on tests/test_headless_e2e_fakecast.py)
MODE_ENV = "SMOOTHCAST_LAUNCH"
FLAG = "--web-daemon"
BOOT_FLAG = "--boot"
FOREGROUND_FLAG = "--foreground"  # with --boot; sc.py allows only --boot, so services use the env


def selected(args: list[str], env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    if FLAG in args or BOOT_FLAG in args:
        return True
    return (source.get(MODE_ENV) or DEFAULT_MODE) == "daemon"


def run(args: list[str], *, python: str | os.PathLike | None = None, root: Path,
        env: Mapping[str, str] | None = None, app_root: Path | None = None,
        running: Callable[[], bool] | None = None,
        start: Callable[..., int] | None = None, attach: Callable[..., int] | None = None) -> int:
    """Start (or attach to) the sc-core daemon and open the web UI. Returns an exit status."""
    src = str(root / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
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
    opener = None if quiet else browser_open.make_opener()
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
        return attach(opener=opener, quiet=quiet)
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
