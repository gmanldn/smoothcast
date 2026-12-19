"""house_fetch.evict must survive a hostile or racing cache folder (#424).

It runs right after a successful fetch (mesh_library), so an OSError here would
turn a good download into a failure. Links and special entries are never
counted or removed as if they were cache files.
"""
from __future__ import annotations

import os
import pathlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import house_fetch

posix_only = pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                reason="needs POSIX permissions as a non-root user")


def test_symlinks_are_not_counted_or_removed_as_cache_files(tmp_path):
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x" * 5000)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "old.mp4").write_bytes(b"y" * 100)
    os.utime(cache / "old.mp4", (1, 1))
    os.symlink(outside, cache / "link.mp4")
    os.symlink(cache / "gone", cache / "dangling.mp4")
    os.symlink("loop", cache / "loop")
    removed = house_fetch.evict(cache, 50)
    assert removed == ["old.mp4"]
    assert outside.exists() and (cache / "link.mp4").is_symlink()


def test_file_vanishing_mid_scan_does_not_raise(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    for index in range(3):
        (cache / f"f{index}%[é.mp4").write_bytes(b"z" * 100)
    real_is_file = pathlib.Path.is_file

    def racing_is_file(self, *args, **kwargs):
        result = real_is_file(self, *args, **kwargs)
        if self.name.startswith("f1"):
            self.unlink()     # a concurrent cleanup removes it after the listing
        return result
    monkeypatch.setattr(pathlib.Path, "is_file", racing_is_file)
    house_fetch.evict(cache, 150)    # must not raise FileNotFoundError


@posix_only
def test_unremovable_file_does_not_raise(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "a.mp4").write_bytes(b"x" * 100)
    os.chmod(cache, 0o500)
    try:
        assert house_fetch.evict(cache, 10) == []
    finally:
        os.chmod(cache, 0o700)
