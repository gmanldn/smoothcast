"""Retention for frozen HLS worker snapshots (``hls-generation-<digest>``)."""
from __future__ import annotations

from pathlib import Path
import re
import shutil

KEEP_NEWEST = 3
_NAME = re.compile(r"hls-generation-[0-9a-f]{12}")


def referenced_generations(proc: Path = Path("/proc")) -> set[str] | None:
    """Observed generation names, or None if process inspection is incomplete."""
    found: set[str] = set()
    try:
        for entry in proc.iterdir():
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            try:
                found.update(_NAME.findall(
                    (entry / "cmdline").read_bytes().decode("utf-8", "replace")))
            except (FileNotFoundError, ProcessLookupError):
                # Only a vanished PID is benign. A live PID with unavailable
                # cmdline is not evidence that its generation is unused.
                try:
                    entry.stat()
                except FileNotFoundError:
                    continue
                return None
    except OSError:
        return None
    return found


def prune_generations(cache_root: Path, keep: Path | None = None) -> list[str]:
    """Remove stale snapshots; never the current, a live-referenced or newest KEEP_NEWEST.

    Best effort, never raises; removes nothing if live processes cannot be inspected.
    Process inspection alone cannot fence a pending worker launch.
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
    except OSError:
        return []
    removed = []
    for d in stale:
        try:
            shutil.rmtree(d)
        except OSError:
            continue
        removed.append(d.name)
    return removed
