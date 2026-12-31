"""Fetch pinned model files for an optional engine: only what the host asked for, and only whole.

Runs in an engine's own child process, never in the room: ``huggingface_hub`` comes with the
speech engine's package.
"""
from __future__ import annotations

from collections.abc import Iterable
import errno
import hashlib
from pathlib import Path
import re
import shutil
import sys
from typing import NamedTuple

DISK_FULL = "smoothcast: the disk is full"  # what the parent looks for in the child's errors


class Pinned(NamedTuple):
    repository: str
    revision: str
    name: str
    sha256: str
    folder: str = ""  # below the engine's own folder


def digest(path: Path) -> str:
    total = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            total.update(block)
    return total.hexdigest()


def fetch(folder: Path, files: Iterable[Pinned]) -> None:
    """Every file at its pinned revision, kept only when its SHA-256 matches.

    A file that arrived whole is not fetched again. On a full disk the part of the one under way is
    removed: it must not keep SmoothCast from its other work."""
    folder.mkdir(parents=True, exist_ok=True)
    for file in files:
        place = folder / file.folder
        if (place / file.name).is_file() and digest(place / file.name) == file.sha256:
            continue
        for left in (place / ".cache").rglob("*.incomplete"):
            left.unlink(missing_ok=True)  # a broken-off part is never taken up again, only left behind
        try:
            fetched = _one(file, place)
        except Exception as exc:  # noqa: BLE001 - the downloader has its own error types; re-raised
            # Its fast path reports a full disk as text only (28 on Linux and macOS, 112 on Windows).
            full = re.search(r"No space left|os error (?:28|112)\b", str(exc))
            if full or getattr(exc, "errno", None) in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                shutil.rmtree(place / ".cache", ignore_errors=True)
                print(DISK_FULL, file=sys.stderr)
            raise
        if digest(fetched) != file.sha256:
            fetched.unlink(missing_ok=True)
            raise ValueError(f"{file.name} does not match its pinned SHA-256")


def _one(file: Pinned, place: Path) -> Path:
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(file.repository, file.name, revision=file.revision, local_dir=str(place)))
