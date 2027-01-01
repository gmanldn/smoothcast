"""Exercise actual Debian package/index tools without touching host APT state."""
from datetime import datetime, timezone
import gzip
import shutil
import subprocess

import pytest

from scripts.ci.build_apt_index import sha256, stage

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("dpkg-deb", "dpkg-scanpackages")),
    reason="native Debian packaging tools unavailable",
)
NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


@pytest.fixture
def package(tmp_path):
    control = tmp_path / "payload/DEBIAN"
    control.mkdir(parents=True)
    (control / "control").write_text(
        "Package: smoothcast\nVersion: 2.8.0\nArchitecture: amd64\n"
        "Maintainer: Fixture <fixture@example.invalid>\nDescription: Synthetic test\n",
        encoding="ascii")
    artifact = tmp_path / "smoothcast_2.8.0_amd64.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(control.parent),
                    str(artifact)], check=True, capture_output=True)
    return artifact


def make(package, root, **kwargs):
    options = dict(version="2.8.0", digest=sha256(package), suite="test", now=NOW)
    options.update(kwargs)
    return stage(package, root, **options)


def test_indexes_bind_package_and_are_repeatable(package, tmp_path):
    a = make(package, tmp_path / "a")
    b = make(package, tmp_path / "b")
    assert a.read_bytes() == b.read_bytes()
    index = a.parent / "main/binary-amd64/Packages"
    compressed = index.with_name("Packages.gz")
    assert compressed.read_bytes() == (b.parent / "main/binary-amd64/Packages.gz").read_bytes()
    assert gzip.decompress(compressed.read_bytes()) == index.read_bytes()
    assert f"SHA256: {sha256(package)}" in index.read_text(encoding="utf-8")
    assert f"Size: {package.stat().st_size}" in index.read_text(encoding="utf-8")
    assert "Filename: pool/main/s/smoothcast/smoothcast_2.8.0_amd64.deb" in index.read_text(encoding="utf-8")
    for path in (index, compressed):
        assert f" {sha256(path)} {path.stat().st_size} {path.relative_to(a.parent).as_posix()}" in a.read_text(encoding="ascii")
    assert "Valid-Until: Wed, 16 Dec 2026 12:00:00 GMT" in a.read_text(encoding="ascii")
    assert sha256(tmp_path / "a/pool/main/s/smoothcast" / package.name) == sha256(package)


def test_wrong_digest_leaves_no_tree(package, tmp_path):
    root = tmp_path / "repo"
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        make(package, root, digest="0" * 64)
    assert not root.exists()


def test_existing_tree_is_never_modified(package, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    marker = root / "keep"
    marker.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        make(package, root)
    assert marker.read_bytes() == b"old"


@pytest.mark.parametrize("overrides", [{"suite": "../stable"}, {"version": "2.08.0"},
                                       {"digest": "bad"}, {"now": datetime(2026, 12, 9)}])
def test_refuses_invalid_inputs(package, tmp_path, overrides):
    root = tmp_path / "repo"
    with pytest.raises(ValueError):
        make(package, root, **overrides)
    assert not root.exists()


def test_filename_does_not_prove_version(package, tmp_path):
    renamed = package.with_name("smoothcast_2.8.1_amd64.deb")
    package.rename(renamed)
    root = tmp_path / "repo"
    with pytest.raises(ValueError, match="Version mismatch"):
        make(renamed, root, version="2.8.1")
    assert not root.exists()


@pytest.mark.skipif(not shutil.which("gpg") or not shutil.which("gpgv"),
                    reason="OpenPGP tools unavailable")
def test_disposable_key_signature_rejects_modified_release(package, tmp_path, short_ipc_path):
    release = make(package, tmp_path / "repo")
    home = short_ipc_path / "gnupg"  # gpg-agent listens under it, and a socket path has a length limit
    home.mkdir(mode=0o700)
    key = "SmoothCast fixture <fixture@example.invalid>"
    gpg = ["gpg", "--homedir", str(home), "--batch", "--no-tty"]
    try:
        subprocess.run([*gpg, "--pinentry-mode", "loopback", "--passphrase", "",
                        "--quick-generate-key", key, "ed25519", "sign", "1d"],
                       check=True, capture_output=True, timeout=30)
        keyring = tmp_path / "fixture.gpg"
        keyring.write_bytes(subprocess.check_output([*gpg, "--export", key], timeout=10))
        signed = release.with_name("InRelease")
        subprocess.run([*gpg, "--output", str(signed), "--clearsign", str(release)],
                       check=True, capture_output=True, timeout=10)
        verify = ["gpgv", "--keyring", str(keyring), str(signed)]
        subprocess.run(verify, check=True, capture_output=True, timeout=10)
        original = signed.read_bytes()
        assert b"Suite: test" in original
        signed.write_bytes(original.replace(b"Suite: test", b"Suite: stable"))
        assert subprocess.run(verify, capture_output=True, timeout=10).returncode != 0
    finally:
        if shutil.which("gpgconf"):
            subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
                           check=False, capture_output=True, timeout=10)
