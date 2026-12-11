"""Retention for frozen HLS worker snapshots (``hls-generation-<digest>``)."""
from __future__ import annotations

from pathlib import Path
import re
import shutil

KEEP_NEWEST = 3
_NAME = re.compile(r"hls-generation-[0-9a-f]{12}")


def referenced_generations() -> set[str] | None:
    """Generation names in any live process argv, or None if /proc is unreadable."""
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    found: set[str] = set()
    for entry in proc.iterdir():
        try:
            found.update(_NAME.findall(
                (entry / "cmdline").read_bytes().decode("utf-8", "replace")))
        except OSError:
            continue  # exited or unreadable: not a worker we can name
    return found


def prune_generations(cache_root: Path, keep: Path | None = None) -> list[str]:
    """Remove stale snapshots; never the current, a live-referenced or newest KEEP_NEWEST.

    Best effort, never raises; removes nothing if live processes cannot be inspected.
    """
    try:
        live = referenced_generations()
        if live is None:
            return []
        dirs = sorted((d for d in Path(cache_root).iterdir()
                       if _NAME.fullmatch(d.name) and d.is_dir() and not d.is_symlink()),
                      key=lambda d: d.stat().st_mtime, reverse=True)
        protected = live | {d.name for d in dirs[:KEEP_NEWEST]} | {Path(keep).name if keep else ""}
        stale = [d for d in dirs if d.name not in protected]
        for d in stale:
            shutil.rmtree(d, ignore_errors=True)
        return [d.name for d in stale]
    except OSError:
        return []
