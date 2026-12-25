"""Private HOME for scripts that run SmoothCast servers or test rigs (#9813).

Call :func:`isolate` before importing anything from ``src``: several modules fix
their config, cache and log paths at import time.
"""
from __future__ import annotations

import atexit
import os
from pathlib import Path
import shutil
import site
import sys
import tempfile


def environment(root: Path) -> dict[str, str]:
    """Variables that keep SmoothCast's config, cache, data and logs under ``root``."""
    home = Path(root)
    env = {"HOME": str(home), "USERPROFILE": str(home),
           "APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local"),
           "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(home / ".cache"),
           "XDG_DATA_HOME": str(home / ".local" / "share"), "XDG_STATE_HOME": str(home / ".local" / "state"),
           "XDG_RUNTIME_DIR": str(home / "run")}
    Path(env["XDG_RUNTIME_DIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    return env


def _keep_installed_tools() -> None:
    """Child processes still need the user's packages and Playwright browsers."""
    os.environ.setdefault("PYTHONUSERBASE", site.getuserbase())
    if sys.platform == "win32":
        cache = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
    elif sys.platform == "darwin":
        cache = os.path.expanduser("~/Library/Caches")
    else:
        cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    browsers = os.path.join(cache, "ms-playwright")
    if os.path.isdir(browsers):
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", browsers)


def isolate() -> Path:
    """Point this process (and its children) at a temporary HOME, removed at exit."""
    _keep_installed_tools()
    root = Path(tempfile.mkdtemp(prefix="smoothcast-script-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    os.environ.update(environment(root))
    return root
