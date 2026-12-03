"""Dispatch cold-start checks through the installed remote updater (#1695)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

# Launcher-injected state that must never reach the installed updater. The
# invoking checkout contributes its import path (`PYTHONPATH`/`PYTHONHOME`/
# `VIRTUAL_ENV`) and a launch-source hint; the launcher also passes one-use
# activation/handoff markers and an announced develop tip. Dropping all of
# them keeps installed candidate selection and update success independent of
# whatever checkout (or injected environment) started this process: the
# installed updater resolves and qualifies its own candidate from the official
# remote. `GIT_*` is filtered separately so a surrounding repository's
# configuration can never leak in.
_DROPPED_ENV = frozenset({
    "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV",
    "SMOOTHCAST_LAUNCH_SOURCE", "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED",
    "SMOOTHCAST_LATEST_DEVELOP_TIP", "SMOOTHCAST_ACTIVATION_READY",
})


def _installed_env(setup: Path, source: Path) -> dict:
    """Minimal environment for the installed updater: no invoking-checkout state."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in _DROPPED_ENV}
    env["PYTHONPATH"] = os.pathsep.join((str(setup), str(source)))
    return env


def _keep_current(reason: str) -> int:
    """Fail safe: report why no update ran, point at the fix, keep the running build."""
    print(f"SmoothCast: {reason}; keeping the installed build. Update later from the "
          "official release (rerun the SmoothCast installer or `sc.py --update`); "
          "no local checkout is used.", file=sys.stderr, flush=True)
    return 0


def refresh(installed: Path, target: str, running) -> int:
    """Run the installed updater; never let the invoking checkout source an update."""
    os.environ.pop("SMOOTHCAST_LAUNCH_SOURCE", None)
    if target != "linux" or not Path("/proc/self/cmdline").is_file():
        return 0
    try:
        if running():
            return 0
        installed = Path(installed).resolve()
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return _keep_current(f"update precheck failed ({type(exc).__name__})")
    setup, source = installed / "setup", installed / "src"
    updater = setup / "auto_update.py"
    python = next((path for path in (installed / ".venv/bin/python",
                                     installed / ".venv/bin/python3")
                   if path.is_file()), None)
    try:
        unavailable = updater.is_symlink() or not updater.is_file() or python is None
    except (OSError, ValueError):
        unavailable = True
    if unavailable:
        return _keep_current("installed remote updater unavailable")

    env = _installed_env(setup, source)
    try:
        result = subprocess.run(
            [str(python), str(updater), "--run", "--installed", str(installed)],
            env=env, stdin=subprocess.DEVNULL, timeout=1800, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _keep_current(f"remote update check unavailable ({type(exc).__name__})")
    if result.returncode:
        return _keep_current(f"remote updater exited {result.returncode}")
    return 0
