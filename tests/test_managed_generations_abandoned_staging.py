"""A killed stage leaves scratch that the next stage reclaims (#6033)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_generations as mg
from test_managed_generations import COMMIT, sample


def _scratch(root: Path, name: str, age: float) -> Path:
    (root / "releases").mkdir(mode=0o700, exist_ok=True)
    path = root / "releases" / name
    path.mkdir()
    (path / "partial.bin").write_bytes(b"x" * 64)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def test_old_abandoned_staging_is_swept_but_recent_and_published_are_kept(tmp_path):
    source, root, files = sample(tmp_path)
    old = _scratch(root, ".staging-dead", 7200)
    future = _scratch(root, ".staging-future", -10 * 365 * 86400)
    recent = _scratch(root, ".staging-live", 30)
    published = _scratch(root, "b" * 40, 7200)
    mg.stage_local_snapshot(root, source, COMMIT, files)
    assert not old.exists()
    assert not future.exists()
    assert recent.exists()
    assert published.exists()
    assert (root / "releases" / COMMIT).is_dir()
