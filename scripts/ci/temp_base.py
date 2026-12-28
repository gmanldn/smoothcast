"""Disk-backed temp base for test runs and sandboxes (the RAM tmpfs /tmp filled up and stalled the queue).

``SMOOTHCAST_TMPDIR`` wins; else ``~/.cache/smoothcast/tmp`` (created 0700, per user).
CI (``CI``/``GITHUB_ACTIONS``) and a failure to create the dir leave the system temp
unchanged. ``SMOOTHCAST_TMPDIR=`` (empty) opts out.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def base(env=None) -> Path | None:
    env = os.environ if env is None else env
    if "SMOOTHCAST_TMPDIR" in env:
        raw = env["SMOOTHCAST_TMPDIR"]
        if not raw:
            return None
    elif env.get("CI") or env.get("GITHUB_ACTIONS"):
        return None
    else:
        # Explicit child environments must not create scratch directories in
        # the parent's home. Windows expanduser ignores HOME by design.
        if os.name == "nt":
            home = env.get("USERPROFILE")
            if not home and env.get("HOMEPATH"):
                home = env.get("HOMEDRIVE", "") + env["HOMEPATH"]
        else:
            home = env.get("HOME")
        raw = os.path.join(home or os.path.expanduser("~"), ".cache", "smoothcast", "tmp")
    path = Path(raw)
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if hasattr(os, "getuid") and path.stat().st_uid != os.getuid():
            return None
    except OSError:
        return None
    return path


def configured_temp() -> Path:
    """The dir test runs use: the disk base when active, else the system temp."""
    return base() or Path(tempfile.gettempdir())


def child_env(env=None) -> dict:
    """``env`` (default os.environ) with TMPDIR pointing at the disk base when one is active."""
    out = dict(os.environ if env is None else env)
    path = base(out)
    if path is not None:
        out["TMPDIR"] = str(path)
    return out


def activate() -> Path | None:
    """Point this process (and its children) at the disk base; returns it, or None if unchanged."""
    path = base()
    if path is not None:
        os.environ["TMPDIR"] = os.environ["SMOOTHCAST_TMPDIR"] = str(path)  # pin: HOME may be swapped later
        tempfile.tempdir = None  # drop the cached choice so gettempdir() re-reads TMPDIR
    return path
