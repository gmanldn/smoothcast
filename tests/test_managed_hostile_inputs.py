"""Hostile or malformed input to the managed updater fails closed with its own error type (#580)."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import random
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import managed_archive as ma  # noqa: E402
import managed_fetch as mf  # noqa: E402
import managed_generations as mg  # noqa: E402
import managed_retire as mr  # noqa: E402

TIP = "a" * 40
DATE = {"committer": {"date": "2026-01-01T00:00:00Z"}}


class Reply(io.BytesIO):
    headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener(body):
    return lambda request, timeout=0: Reply(json.dumps(body).encode())


@pytest.mark.parametrize("commit", ["text", ["x"], 7, {"committer": "z"},
                                    {"committer": {"date": 5}},
                                    {"committer": {"date": "x"}, "verification": "bad"},
                                    {**DATE, "verification": {"reason": ["invalid"]}}])
def test_fetch_stage_malformed_commit_object_is_fetch_error(tmp_path, commit):
    with pytest.raises(mf.FetchError):
        mf.fetch_stage(tmp_path / "stage", TIP, opener({"sha": TIP, "commit": commit}))


def test_fetch_stage_unusable_stage_root_is_fetch_error(tmp_path):
    (tmp_path / "file").write_text("x")
    with pytest.raises(mf.FetchError):
        mf.fetch_stage(tmp_path / "file" / "stage", TIP, opener({"sha": TIP, "commit": DATE}))


def test_corrupt_xz_tail_is_stage_error_and_leaves_no_tree(tmp_path):
    rnd = random.Random(1)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        for n in range(3):
            data = rnd.randbytes(200_000)
            info = tarfile.TarInfo(f"a{n}.bin")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = bytearray(buffer.getvalue())
    start = len(raw) * 3 // 4
    for k in range(start, start + 30):
        raw[k] ^= 0xFF
    archive = tmp_path / "a.tar.xz"
    archive.write_bytes(bytes(raw))
    with pytest.raises(mg.StageError):
        ma.unpack_archive(archive, tmp_path / "tree")
    assert not (tmp_path / "tree").exists()


def test_retire_with_corrupt_active_reference_removes_nothing(tmp_path):
    root = tmp_path / "install"
    commit = "1" * 40
    (root / "releases" / commit).mkdir(parents=True)
    (root / "active.json").write_text("{not json")
    assert mr.retire_generations(root, live=set(), keep=0) == []
    assert (root / "releases" / commit).is_dir()


def test_retire_refuses_a_symlinked_releases_directory(tmp_path):
    outside = tmp_path / "outside"
    commit = "2" * 40
    (outside / commit).mkdir(parents=True)
    root = tmp_path / "install"
    root.mkdir()
    os.symlink(outside, root / "releases")
    (root / "active.json").write_text(json.dumps(
        {"current": None, "previous": None, "seq": 1, "runtime": None}))
    assert mr.retire_generations(root, live=set(), keep=0) == []
    assert (outside / commit).is_dir()
