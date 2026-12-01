"""Keep a staged generation bytecode-free so its own launcher still boots it (#1883).

The updater stages each build under ``releases/<commit>`` and verifies that tree
before running it. Running the build compiles its modules, so CPython writes
``__pycache__`` back **into** the release. A launcher whose verification predates
bytecode tolerance reads those files as unexpected ("dirty source"), refuses the
generation and falls back to the flat install — so the app keeps opening a stale
build even though a newer one is staged, acknowledged and unused. The launcher
is the copy that shipped with the installation and cannot be fixed by the build
it refuses, so the fix belongs in the process that writes the offending bytes.

Two steps, both only for a process running from ``releases/<commit>``:

* :func:`prune` deletes bytecode an earlier launch already wrote, which is what
  lets an old launcher accept the generation again.
* :func:`redirect` moves this process's cache outside the release, so caching
  keeps working at full speed without ever dirtying the staged tree.

``install`` runs both once at startup. A flat install has no release root, so
none of this touches a normal checkout.
"""
from __future__ import annotations

import sys
from pathlib import Path

CACHE_DIR = "__pycache__"
CACHE_SUFFIXES = (".pyc", ".pyo")
RELEASES_DIR = "releases"
_COMMIT_CHARS = frozenset("0123456789abcdef")
_COMMIT_LENGTH = 40


def release_root(app_file: str | Path) -> Path | None:
    """The staged generation ``app_file`` runs from, or None for a flat install.

    Recognised only as ``<install>/releases/<40 hex>/<src>/<app>``: anything else
    (a source checkout, the flat install, an odd name) is not a generation and
    must keep ordinary bytecode behaviour.
    """
    try:
        source = Path(app_file).resolve()
    except OSError:
        return None
    release = source.parent.parent
    if release.parent.name != RELEASES_DIR or len(release.name) != _COMMIT_LENGTH:
        return None
    return release if set(release.name) <= _COMMIT_CHARS else None


def prune(release: Path) -> int:
    """Delete bytecode written into *release*; returns how many files went.

    Only ``.pyc``/``.pyo`` files directly inside a real ``__pycache__`` directory
    are removed, and the directory itself only when it is then empty. Sources,
    the manifest and any other file are never touched.
    """
    removed = 0
    try:
        caches = [path for path in Path(release).rglob(CACHE_DIR)
                  if path.is_dir() and not path.is_symlink()]
    except OSError:
        return 0
    for cache in caches:
        try:
            entries = list(cache.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.name.endswith(CACHE_SUFFIXES):
                continue
            try:
                entry.unlink()
            except OSError:
                continue
            removed += 1
        try:
            cache.rmdir()
        except OSError:
            pass
    return removed


def redirect(cache_root: Path, release: Path) -> bool:
    """Send this process's bytecode to ``<cache_root>/bytecode/<commit>``."""
    prefix = Path(cache_root) / "bytecode" / Path(release).name
    try:
        prefix.mkdir(parents=True, exist_ok=True)
        sys.pycache_prefix = str(prefix)
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    return True


def install(app_file: str | Path, cache_root: Path) -> bool:
    """Clean and de-dirty the generation this process runs from, once at startup.

    Returns True when the process runs from a staged generation and its cache was
    redirected. Every step is best-effort: a read-only or unusable cache location
    returns False and leaves the app running, because a stale release is never a
    reason to refuse to start.
    """
    release = release_root(app_file)
    if release is None:
        return False
    prune(release)
    return redirect(cache_root, release)
