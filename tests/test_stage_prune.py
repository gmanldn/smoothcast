"""#3002: the staging cache prunes itself (refs #2985, #1695)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as A

NOW = 2_000_000_000.0


def sha(i: int) -> str:
    return f"{i:012x}" + "0" * 28


def make_stage(root: Path, i: int, age_s: float, size: int = 10) -> Path:
    d = root / sha(i)[:12]
    d.mkdir()
    (d / "blob").write_bytes(b"x" * size)
    os.utime(d, (NOW - age_s, NOW - age_s))
    return d


def names(root: Path) -> set[str]:
    return {p.name for p in root.iterdir() if p.is_dir()}


def test_150_stale_stages_keep_only_newest_two(tmp_path):
    root = tmp_path / "cache" / "staged-develop"
    root.mkdir(parents=True)
    for i in range(150):
        make_stage(root, i + 1, age_s=60 * (150 - i))   # all recent, i=149 newest
    A.prune(root, now=NOW)
    assert names(root) == {sha(150)[:12], sha(149)[:12]}


def test_referenced_stages_survive_age_and_size_bounds(tmp_path):
    cache = tmp_path / "cache"
    root = cache / "staged-develop"
    root.mkdir(parents=True)
    installed = tmp_path / "install"
    installed.mkdir()
    old = 30 * 86400
    for i in range(1, 8):
        make_stage(root, i, age_s=old + i, size=1000)
    (root / "staged.json").write_text(json.dumps({"commit": sha(1)}))
    (cache / "running-build.json").write_text(json.dumps({"revision": sha(2)}))
    (installed / "active.json").write_text(json.dumps(
        {"current": sha(3), "previous": sha(4), "seq": 1, "runtime": None}))
    A.prune(root, installed=installed, max_bytes=1, now=NOW)
    kept = names(root)
    assert {sha(i)[:12] for i in (1, 2, 3, 4)} <= kept
    # the newest two by mtime are i=1,2 here; 5..7 are unreferenced and over both bounds
    assert not ({sha(i)[:12] for i in (5, 6, 7)} & kept)


def test_age_and_byte_bounds_apply_beyond_the_newest_two(tmp_path):
    root = tmp_path / "staged-develop"
    root.mkdir()
    for i in (1, 2):
        make_stage(root, i, age_s=30 * 86400)           # newest two: kept however old
    A.prune(root, now=NOW)
    assert len(names(root)) == 2
    for i in (3, 4, 5, 6):
        make_stage(root, i, age_s=30 * 86400 + 3600 * (10 - i), size=600)
        os.utime(root / sha(i)[:12], (NOW - 3600 * i - 86400, NOW - 3600 * i - 86400))
    # keep=6 widens the count rule so only the age bound can remove 3..6 (all within 7 days)
    A.prune(root, now=NOW, keep=6, max_bytes=1500)
    assert len(names(root)) < 6                          # byte bound removed the oldest
    A.prune(root, now=NOW, keep=6, max_bytes=10**9, max_age=3600)
    assert names(root) == {sha(3)[:12], sha(4)[:12]}     # age bound left only the newest two


def test_orphan_scratch_removed_only_when_old(tmp_path):
    root = tmp_path / "staged-develop"
    root.mkdir()
    old = root / ".fetch-old"
    fresh = root / ".fetch-fresh"
    for d, age in ((old, 7200), (fresh, 60)):
        d.mkdir()
        (d / "source.tar.gz").write_bytes(b"x")
        os.utime(d, (NOW - age, NOW - age))
    (root / ".cache.git").mkdir()
    A.prune(root, now=NOW)
    assert not old.exists() and fresh.exists() and (root / ".cache.git").exists()


def test_symlinks_are_never_followed_or_deleted_through(tmp_path):
    root = tmp_path / "staged-develop"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("precious")
    link = root / sha(1)[:12]
    link.symlink_to(outside, target_is_directory=True)
    for i in range(2, 6):
        make_stage(root, i, age_s=9 * 86400)
    inner = root / sha(9)[:12]
    inner.mkdir()
    (inner / "escape").symlink_to(outside, target_is_directory=True)
    os.utime(inner, (NOW - 9 * 86400, NOW - 9 * 86400))
    A.prune(root, now=NOW, keep=0)
    assert (outside / "keep.txt").read_text() == "precious"
    assert link.is_symlink()
    assert not inner.exists()


def test_prune_never_raises(tmp_path, monkeypatch):
    A.prune(tmp_path / "missing")
    root = tmp_path / "s"
    root.mkdir()
    make_stage(root, 1, age_s=1)
    monkeypatch.setattr(A, "_tree_bytes", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    A.prune(root, now=NOW)


def test_entry_bound_limits_work(tmp_path, monkeypatch):
    root = tmp_path / "s"
    root.mkdir()
    for i in range(1, 11):
        make_stage(root, i, age_s=30 * 86400)
    monkeypatch.setattr(A, "PRUNE_MAX_ENTRIES", 4)
    A.prune(root, now=NOW, keep=0)
    assert len(names(root)) == 6        # only the first 4 scanned entries could be removed


def test_stage_installed_records_candidate_and_prunes(tmp_path, monkeypatch):
    import managed_fetch
    root = tmp_path / "staged-develop"
    root.mkdir()
    for i in range(1, 30):
        make_stage(root, i, age_s=60 * (40 - i))
    tip = sha(99)

    def fake_fetch(stage_root, t, opener=None):
        d = Path(stage_root) / t[:12]
        d.mkdir()
        return d
    monkeypatch.setattr(managed_fetch, "fetch_stage", fake_fetch)
    stage = A.stage_installed(root, tip)
    assert stage.exists()
    assert json.loads((root / "staged.json").read_text())["commit"] == tip
    assert len(names(root)) == A.KEEP_STAGED + 1   # newest two plus the recorded candidate


def test_retire_old_releases_is_noop_for_flat_install(tmp_path):
    assert A.retire_old_releases(tmp_path) == []


def test_every_update_cycle_retires_old_releases_even_when_the_build_is_current(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(A, "retire_old_releases", lambda installed: calls.append(installed) or [])
    running = "b" * 40
    action = A.run_once(tmp_path, stage_root=tmp_path / "stage", facts=lambda i: {"running_commit": running},
                        flip=lambda s, t: True, apply=lambda s, t: True, tip_fn=lambda: running,
                        stage_fn=lambda r, t: r / t[:12], log=lambda m: None)
    assert action == "none" and calls == [tmp_path]
