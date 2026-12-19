"""Lossless HLS cache migration contract (#701)."""
from __future__ import annotations

import json
import os
import stat

import pytest

import hls_cache_migration as mig


def _seed(root):
    root.mkdir(parents=True)
    (root / "movie-abc.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    (root / "segment-abc-00000.ts").write_bytes(b"\x47" * 4096)
    nested = root / "nested"
    nested.mkdir()
    (nested / "café.json").write_text('{"ok": true}', encoding="utf-8")


def test_missing_source_is_a_noop(tmp_path):
    assert mig.migrate(tmp_path / "legacy", tmp_path / "target")["status"] == "no-source"


def test_copy_is_lossless_idempotent_and_keeps_the_source(tmp_path):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    result = mig.migrate(source, target, clock=lambda: 12.5)
    assert result["status"] == "migrated" and result["files"] == 3

    assert (target / "movie-abc.m3u8").read_text(encoding="utf-8") == "#EXTM3U\n"
    assert (target / "segment-abc-00000.ts").read_bytes() == b"\x47" * 4096
    assert (target / "nested" / "café.json").is_file()
    assert source.is_dir() and (source / "movie-abc.m3u8").is_file()

    marker = json.loads((target / mig.MARKER).read_text(encoding="utf-8"))
    assert marker["schema"] == mig.SCHEMA and marker["completed_at"] == 12.5
    assert marker["source"] == str(source) and len(marker["digest"]) == 64

    again = mig.migrate(source, target)
    assert again["status"] == "already-migrated" and again["marker"]["digest"] == marker["digest"]


def test_non_empty_target_is_refused_without_touching_either_tree(tmp_path):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    target.mkdir()
    (target / "someone-else").write_text("keep", encoding="utf-8")
    result = mig.migrate(source, target)
    assert result == {"status": "refused", "reason": "target-not-empty"}
    assert not (target / mig.MARKER).exists()
    assert (target / "someone-else").read_text(encoding="utf-8") == "keep"


def test_empty_existing_target_is_allowed(tmp_path):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    target.mkdir()
    assert mig.migrate(source, target)["status"] == "migrated"


def test_symlinks_at_or_inside_the_root_are_refused(tmp_path):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    (source / "link.ts").symlink_to(source / "segment-abc-00000.ts")
    assert mig.migrate(source, target)["status"] == "refused"
    assert not target.exists()

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "legacy-link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert mig.migrate(link, target) == {"status": "refused", "reason": "symlink"}


def test_same_path_is_refused(tmp_path):
    _seed(tmp_path / "root")
    assert mig.migrate(tmp_path / "root", tmp_path / "root")["status"] == "refused"


def test_interrupted_copy_leaves_no_target_and_no_temp(tmp_path, monkeypatch):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)

    def explode(_source, temporary):
        (temporary / "partial.ts").write_bytes(b"x")
        raise OSError("disk full")

    monkeypatch.setattr(mig, "_copy_tree", explode)
    assert mig.migrate(source, target) == {"status": "failed", "reason": "OSError"}
    assert not target.exists()
    assert list(tmp_path.glob(f".{target.name}.migrate-*")) == []
    assert (source / "segment-abc-00000.ts").is_file()


def test_verification_mismatch_discards_the_copy(tmp_path, monkeypatch):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    original = mig._copy_tree

    def corrupt(source_root, temporary):
        original(source_root, temporary)
        (temporary / "extra.ts").write_bytes(b"unexpected")

    monkeypatch.setattr(mig, "_copy_tree", corrupt)
    assert mig.migrate(source, target) == {"status": "failed", "reason": "ValueError"}
    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_copied_files_and_marker_are_owner_only(tmp_path):
    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    assert mig.migrate(source, target)["status"] == "migrated"
    for path in (target / "movie-abc.m3u8", target / mig.MARKER):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

def test_copy_opens_destinations_in_binary_mode(tmp_path, monkeypatch):
    # Windows text-mode fds would rewrite 0x0A/0x1A bytes in copied segments (#2400).
    flags = []
    real_open = os.open
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)

    def spy(path, flag, *args, **kwargs):
        flags.append(flag)
        return real_open(path, flag & ~0x8000, *args, **kwargs)

    source, target = tmp_path / "legacy", tmp_path / "target"
    _seed(source)
    monkeypatch.setattr(mig.os, "open", spy)
    mig.migrate(source, target)
    assert any(f & 0x8000 and f & os.O_EXCL for f in flags)
