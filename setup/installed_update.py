"""Dispatch cold-start checks through the installed remote updater (#1695)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def refresh(installed: Path, target: str, running) -> int:
    """Run the installed updater; never let the invoking checkout source an update."""
    os.environ.pop("SMOOTHCAST_LAUNCH_SOURCE", None)
    if (target != "linux" or not Path("/proc/self/cmdline").is_file() or running()):
        return 0
    installed = Path(installed).resolve()
    setup, source = installed / "setup", installed / "src"
    updater = setup / "auto_update.py"
    python = next((path for path in (installed / ".venv/bin/python",
                                     installed / ".venv/bin/python3")
                   if path.is_file()), None)
    if updater.is_symlink() or not updater.is_file() or python is None:
        print("SmoothCast: installed remote updater unavailable; loading installed build.",
              file=sys.stderr, flush=True)
        return 0

    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in {
               "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "SMOOTHCAST_LAUNCH_SOURCE"}}
    env["PYTHONPATH"] = os.pathsep.join((str(setup), str(source)))
    try:
        result = subprocess.run(
            [str(python), str(updater), "--run", "--installed", str(installed)],
            env=env, stdin=subprocess.DEVNULL, timeout=1800, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast: remote update check unavailable ({type(exc).__name__}); "
              "loading installed build.", file=sys.stderr, flush=True)
        return 0
    if result.returncode:
        print(f"SmoothCast: remote updater exited {result.returncode}; loading installed build.",
              file=sys.stderr, flush=True)
    return 0
