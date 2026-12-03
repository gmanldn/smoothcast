"""Displayed build identity after a silent no-restart apply (#1976, decision 2b).

``version.RUNNING_*`` stays frozen to the loaded code. Only this module's
display source may advance, from a receipt bound to this very process.
"""
from __future__ import annotations

import json
import os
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
        st = path.lstat()
        uid = version._owner_uid()
        if (not birth or path.is_symlink() or st.st_mode & 0o077
                or (uid is not None and st.st_uid != uid)):
            return None
        with path.open("rb") as stream:
            data = json.loads(stream.read(4096))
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
