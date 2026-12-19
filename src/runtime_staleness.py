"""Running build versus the code on disk, for the web header (#3394).

Web replacement for the GTK ``_show_stale_runtime_notice`` (#2007): after a
checkout or installed tree changes under a live process, the loaded modules
are still the old ones until an orderly quit and relaunch. GUI-free, no Git
subprocess, no network, no writes; any unreadable identity is "not stale",
never a guessed warning.
"""
from __future__ import annotations

from pathlib import Path

import version

_ROOT = Path(__file__).resolve().parent.parent


def status(root: Path | None = None, *, running_version: str | None = None,
           running_revision: str | None = None) -> dict:
    """``{"stale": False}`` or the stale identity plus one plain-language notice."""
    root = _ROOT if root is None else Path(root)
    running_version = version.__version__ if running_version is None else running_version
    running_revision = version.RUNNING_REVISION if running_revision is None else running_revision
    disk = version.read_checkout_version(root / "src" / "version.py")
    disk_revision = version.read_checkout_revision(root)
    if disk is not None and disk != running_version:
        return {"stale": True, "kind": "version", "running": running_version, "disk": disk,
                "headline": f"SmoothCast v{disk} is installed; this process is still running "
                            f"v{running_version}.",
                "detail": "Finish playback, then quit and reopen SmoothCast on its computer "
                          "to load the new build."}
    if running_revision and disk_revision and disk_revision != running_revision:
        return {"stale": True, "kind": "revision", "running": running_revision[:8],
                "disk": disk_revision[:8],
                "headline": f"The installed build changed to {disk_revision[:8]}; this process "
                            f"started at {running_revision[:8]}.",
                "detail": "Finish playback, then quit and reopen SmoothCast on its computer "
                          "to load the new code."}
    return {"stale": False}
