"""Synthetic archive checks: no frozen process or installer is launched."""
import hashlib
from pathlib import Path
import sys
import tarfile
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import archive_frozen_artifact as packaging
sys.path.insert(0, str(Path(__file__).resolve().parent))
from traced_peak import peak_bytes


@pytest.mark.parametrize("system,folder", [("Linux", "SmoothCast"), ("Darwin", "SmoothCast.app"),
                                          ("Windows", "SmoothCast")])
def test_archive_contents_and_checksum_without_whole_file_read(tmp_path, monkeypatch, system, folder):
    package = tmp_path / folder
    package.mkdir()
    (package / "fixture.bin").write_bytes(b"smoothcast\x00fixture")
    monkeypatch.setattr(packaging.platform, "system", lambda: system)
    with monkeypatch.context() as patch:
        def forbid(_self):
            raise AssertionError("whole-file read during packaging")
        patch.setattr(Path, "read_bytes", forbid)
        result = packaging.archive(tmp_path)
    assert result.with_suffix(result.suffix + ".sha256").read_text() == (
        f"{hashlib.sha256(result.read_bytes()).hexdigest()}  {result.name}\n")
    member = f"{folder}/fixture.bin"
    if system == "Windows":
        with zipfile.ZipFile(result) as handle:
            assert handle.read(member) == b"smoothcast\x00fixture"
    else:
        with tarfile.open(result) as handle:
            assert handle.extractfile(member).read() == b"smoothcast\x00fixture"
    assert not list(tmp_path.glob(".smoothcast-archive-*"))


def test_hash_failure_preserves_previous_archive(tmp_path, monkeypatch):
    package = tmp_path / "SmoothCast"
    package.mkdir()
    (package / "fixture").write_text("new")
    old = tmp_path / "smoothcast-linux.tar.gz"
    old.write_bytes(b"old archive")
    checksum = old.with_suffix(old.suffix + ".sha256")
    checksum.write_text("old checksum")
    monkeypatch.setattr(packaging.platform, "system", lambda: "Linux")
    def fail(*_args):
        raise OSError("injected checksum failure")
    monkeypatch.setattr(packaging, "sha256_file", fail, raising=False)
    with pytest.raises(OSError, match="injected checksum failure"):
        packaging.archive(tmp_path)
    assert old.read_bytes() == b"old archive"
    assert checksum.read_text() == "old checksum"
    assert not list(tmp_path.glob(".smoothcast-archive-*"))


def test_hash_memory_bounded_for_large_file(tmp_path):
    path = tmp_path / "large"
    block = b"x" * (1024 * 1024)
    expected = hashlib.sha256()
    with path.open("wb") as stream:
        for _ in range(32):
            stream.write(block)
            expected.update(block)
    peak = peak_bytes("test_archive_frozen_artifact", "_check_hash", str(path), expected.hexdigest())
    assert peak < 4 * 1024 * 1024


def _check_hash(path: str, digest: str) -> None:
    assert packaging.sha256_file(Path(path)) == digest
