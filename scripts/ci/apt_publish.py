"""Publish a staged, already-signed APT tree atomically and keep the last known good (#5167).

Layout under ``live``: ``releases/<n>/`` immutable trees and ``current`` -> the live one.
A candidate is admitted against the live tree first, copied beside it, and made live with
one ``os.replace`` of a symlink, so readers see the old or the new tree, never a mix. A
failure before that swap leaves ``current`` untouched and removes the partial tree.
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil

from scripts.ci.apt_admission import admit


def _read(root: Path, suite: str) -> tuple[str, str]:
    base = root / "dists" / suite
    return ((base / "Release").read_text(encoding="ascii"),
            (base / "Packages").read_text(encoding="ascii"))


def publish(staged: Path, live: Path, suite: str, *, now: datetime, keep: int = 2) -> Path:
    """Admit and publish ``staged``; return the new release directory."""
    if keep < 2:
        raise ValueError("keep at least the live release and one last known good")
    releases, current = live / "releases", live / "current"
    releases.mkdir(parents=True, exist_ok=True)
    previous = _read(current, suite) if current.is_symlink() else None
    admit(previous, _read(staged, suite), now=now)
    serial = max((int(p.name) for p in releases.iterdir() if p.name.isdigit()), default=0) + 1
    target, link = releases / f"{serial:08d}", live / ".current.tmp"
    try:
        shutil.copytree(staged, target, symlinks=False)
        link.unlink(missing_ok=True)
        link.symlink_to(target.relative_to(live))
        os.replace(link, current)
    except BaseException:
        link.unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)
        raise
    for old in sorted((p for p in releases.iterdir() if p.name.isdigit()), key=lambda p: p.name)[:-keep]:
        shutil.rmtree(old, ignore_errors=True)
    return target
