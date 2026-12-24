"""A delayed cleanup cannot delete another retirement of the same revision."""
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_retire as mr

OLD, CURRENT = "a" * 40, "b" * 40


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "install"
    for commit in (OLD, CURRENT):
        generation = root / "releases" / commit
        generation.mkdir(parents=True)
        (generation / "f").write_text(commit)
        os.utime(generation, (1000, 1000))
    (root / "active.json").write_text(json.dumps({
        "current": CURRENT, "previous": None, "seq": 1, "runtime": None}))
    return root


def test_delayed_cleanup_cannot_delete_new_retirement_of_same_commit(root, monkeypatch):
    releases = root / "releases"
    delete = mr.shutil.rmtree
    calls = []
    new = []

    def overlap(path, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            # Another pass cleans the first tombstone before this delayed call.
            assert mr.retire_generations(root, keep=0, live=set()) == []
            fresh = releases / OLD
            fresh.mkdir()
            (fresh / "f").write_text("new generation")
            os.utime(fresh, (1000, 1000))
            assert mr.retire_generations(root, keep=0, live=set()) == [OLD]
            new.extend(releases.glob(".retired-*"))
            assert len(new) == 1
            # The original cleanup resumes after the second retirement.
            delete(path, **kwargs)
        elif len(calls) == 2:
            delete(path, **kwargs)
        # Third call simulates a crash after rename, before recursive deletion.

    monkeypatch.setattr(mr.shutil, "rmtree", overlap)
    assert mr.retire_generations(root, keep=0, live=set()) == [OLD]
    assert (new[0] / "f").read_text() == "new generation"
    assert calls[0] != calls[2]


def test_legacy_residue_moves_to_unique_cleanup_name_before_delete(root, monkeypatch):
    releases = root / "releases"
    legacy = releases / (".retired-" + OLD)
    legacy.mkdir()
    (legacy / "f").write_text("old residue")
    calls = []
    delete = mr.shutil.rmtree

    def observe(path, **kwargs):
        calls.append(path)
        assert path != legacy and not legacy.exists()
        assert (path / "f").read_text() == "old residue"
        delete(path, **kwargs)

    monkeypatch.setattr(mr.shutil, "rmtree", observe)
    assert mr.retire_generations(root, keep=0, live=set()) == []
    assert len(calls) == 1 and (releases / OLD / "f").is_file()


@pytest.mark.parametrize("protected", [True, False])
def test_unique_crash_residue_respects_generation_liveness(root, protected):
    releases = root / "releases"
    residue = releases / (".retired-" + OLD + "-" + "1" * 32)
    (releases / OLD).rename(residue)
    assert mr.retire_generations(root, keep=0, live={OLD} if protected else set()) == []
    assert residue.exists() is protected


@pytest.mark.parametrize("sha", ["a" * 40, "a" * 64])
def test_proc_reference_to_unique_retirement_preserves_commit_identity(root, tmp_path, sha):
    proc = tmp_path / "proc"
    entry = proc / "42"
    entry.mkdir(parents=True)
    path = root / "releases" / (".retired-" + sha + "-" + "1" * 32) / "worker.py"
    (entry / "cmdline").write_bytes(b"python\0" + os.fsencode(path) + b"\0")
    assert mr.live_generations(root, proc) == {sha}
