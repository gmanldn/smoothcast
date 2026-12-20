"""Lossless, idempotent copy of the historical HLS cache into its new root (#701).

Nothing is deleted: the legacy root stays readable until a later slice retires
it after a successful startup. This module only builds and verifies a complete
target tree, then publishes it with one atomic rename.

Copy-only (no same-device rename) keeps an in-flight playlist readable at the
legacy path for the whole compatibility window. Symlinks/junctions are refused
rather than followed, and the target is verified byte-for-byte before use.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

SCHEMA = 1
MARKER = ".hls-cache-migration.json"
_CHUNK = 1024 * 1024


def _entries(root: Path):
    """Yield (relative path, kind) for a tree, sorted and symlink-free."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in sorted(dirnames):
            if (base / name).is_symlink():
                raise ValueError("symlink in cache tree")
            yield (base / name).relative_to(root), "dir"
        for name in sorted(filenames):
            path = base / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("non-regular cache entry")
            yield path.relative_to(root), "file"


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for rel, kind in _entries(root):
        digest.update(kind.encode("ascii"))
        digest.update(str(rel).encode("utf-8", "surrogateescape"))
        if kind == "file":
            size = (root / rel).stat().st_size
            digest.update(str(size).encode("ascii"))
            with (root / rel).open("rb") as handle:
                while chunk := handle.read(_CHUNK):
                    digest.update(chunk)
    return digest.hexdigest()


def _copy_tree(source: Path, target: Path) -> None:
    target.mkdir(mode=0o700, exist_ok=True)
    for rel, kind in _entries(source):
        destination = target / rel
        if kind == "dir":
            destination.mkdir(mode=0o700, exist_ok=True)
            continue
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as out, (source / rel).open("rb") as inp:
            while chunk := inp.read(_CHUNK):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def migrate(source: Path | str, target: Path | str, *, clock=time.time) -> dict:
    """Copy and verify ``source`` into ``target``; never raises, never deletes source."""
    source, target = Path(source), Path(target)
    try:
        if source.is_symlink() or target.is_symlink():
            return {"status": "refused", "reason": "symlink"}
        if not source.is_dir():
            return {"status": "no-source"}
        if source.resolve() == target.resolve():
            return {"status": "refused", "reason": "same-path"}
        marker_path = target / MARKER
        if marker_path.is_file():
            try:
                return {"status": "already-migrated",
                        "marker": json.loads(marker_path.read_text(encoding="utf-8"))}
            except (OSError, ValueError, RecursionError):
                return {"status": "already-migrated", "marker": None}
        if target.exists() and any(target.iterdir()):
            return {"status": "refused", "reason": "target-not-empty"}

        target.parent.mkdir(parents=True, exist_ok=True)
        for stale in target.parent.glob(f".{glob.escape(target.name)}.migrate-*"):
            shutil.rmtree(stale, ignore_errors=True)

        digest = _tree_digest(source)
        temporary = Path(tempfile.mkdtemp(
            prefix=f".{target.name}.migrate-", dir=target.parent))
        try:
            _copy_tree(source, temporary)
            if _tree_digest(temporary) != digest:
                raise ValueError("copy verification failed")
            marker = {"schema": SCHEMA, "source": str(source),
                      "completed_at": clock(), "digest": digest,
                      "files": sum(1 for _rel, kind in _entries(temporary) if kind == "file")}
            marker_file = temporary / MARKER
            fd = os.open(marker_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(marker, out, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
            _fsync_directory(temporary)
            if target.exists():
                target.rmdir()
            os.replace(temporary, target)
            _fsync_directory(target.parent)
            return {"status": "migrated", **marker}
        except Exception as exc:  # noqa: BLE001 - report a safe failure, source untouched
            shutil.rmtree(temporary, ignore_errors=True)
            return {"status": "failed", "reason": type(exc).__name__}
    except OSError as exc:
        return {"status": "failed", "reason": type(exc).__name__}
    except ValueError as exc:
        return {"status": "refused", "reason": str(exc)}