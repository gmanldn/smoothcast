"""Displayed build identity after a silent no-restart apply (#1976, decision 2b).

``version.RUNNING_*`` stays frozen to the loaded code. Only this module's
display source may advance, from a receipt bound to this very process.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import version

RECEIPT = "applied-build.json"


def record(cache: Path, *, root: Path, applied: str | None, pid: int | None = None,
           proc: Path = Path("/proc")) -> bool:
    """Updater-only: ``applied`` is on disk and the manifest diff proved loaded code identical."""
    import cache_privacy
    pid = os.getpid() if pid is None else pid
    birth = version._linux_birth(pid, proc)
    if not birth or not applied or not version._SHA.fullmatch(applied):
        return False
    try:
        cache_privacy.write_private_json_atomic(cache / RECEIPT, {
            "pid": pid, "birth": birth, "root": str(root.resolve()), "revision": applied.lower()})
        return True
    except (OSError, ValueError):
        return False


def displayed_revision(cache: Path | None = None, *, root: Path | None = None,
                       pid: int | None = None, proc: Path = Path("/proc")) -> str | None:
    """Applied revision for this process if receipted, else the loaded one."""
    if cache is not None:
        # live_revision reads running-build.json; validate the applied receipt the same way.
        applied = _read(cache / RECEIPT, os.getpid() if pid is None else pid,
                        root or Path(version.__file__).resolve().parents[1], proc)
        if applied:
            return applied
    return version.RUNNING_REVISION


def _read(path: Path, pid: int, root: Path, proc: Path) -> str | None:
    birth = version._linux_birth(pid, proc)
    try:
        uid = version._owner_uid()
        if not birth or path.is_symlink():
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            st = os.fstat(stream.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_size > 4096 or st.st_mode & 0o077
                    or (uid is not None and st.st_uid != uid)):
                return None
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("pid") != pid or data.get("birth") != birth
                or data.get("root") != str(root.resolve())):
            return None
        rev = data.get("revision")
        return rev.lower() if isinstance(rev, str) and version._SHA.fullmatch(rev) else None
    except (OSError, ValueError, AttributeError):
        return None


def displayed_label(cache: Path | None = None, **kw) -> str:
    """Build label for user-facing render sites; ``version.running_label`` is loaded code only."""
    return version.build_label(displayed_revision(cache, **kw))


def confirmed_identity(app_root: Path | None = None, *, cache: Path | None = None,
                       proc: Path = Path("/proc"), allow_previous: bool = False) -> dict | None:
    """A display-only identity, requiring a live receipt and matching activation state.

    Read the selected release's actual semantic version, not the loaded
    version with a new SHA appended. Never use this for the browser protocol
    build token or any restart/ownership decision.
    """
    import re
    import commit_identity
    from update_managed import managed_snapshot

    try:
        app = Path(app_root) if app_root is not None else Path(version.__file__).resolve().parents[1]
        if app.parent.name != "releases":
            return None
        if cache is None:
            import paths
            cache = paths.cache_dir()
        install = version.installation_root(app)
        active, previous, state, target = managed_snapshot(app)
        applied = _read(Path(cache) / RECEIPT, os.getpid(), install, proc)
        if not applied or applied == version.RUNNING_REVISION:
            return None
        # A later failed or preparing transaction does not invalidate the
        # receipt for the still-selected earlier equivalent generation.
        current = (applied == active and
                   ((state == "settled" and target == active)
                    or (state in ("planned", "probed", "aborted", "rolled_back") and target != active)))
        # Display-only continuity across the short pointer/receipt gap. Never
        # treat a previous generation as the effective installed revision.
        transitioning = (allow_previous and applied == previous and active == target
                         and state in ("switched", "settled"))
        if not current and not transitioning:
            return None
        release = install / "releases" / applied
        if release.is_symlink() or version.read_checkout_revision(release) != applied:
            return None
        semantic = version.read_checkout_version(release / "src" / "version.py")
        if not isinstance(semantic, str) or not re.fullmatch(r"[0-9]{1,10}\.[0-9]{1,10}\.[0-9]{1,10}", semantic):
            return None
        if managed_snapshot(app) != (active, previous, state, target):
            return None
        label = commit_identity.display_label(
            f"v{semantic}", applied, version.read_checkout_commit_date(release, applied))
        return {"revision": applied, "version": semantic, "label": label, "applied": True}
    except (AttributeError, ImportError, OSError, TypeError, ValueError, RuntimeError):
        return None


def public_identity() -> dict:
    """UI display metadata; the loaded protocol identity stays immutable."""
    return confirmed_identity(allow_previous=True) or {"revision": version.RUNNING_REVISION,
                                    "version": version.__version__,
                                    "label": version.identity_label(), "applied": False}
