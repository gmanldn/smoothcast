"""Exercise real APT trust and download against a disposable file repository.

No installation, system APT configuration, privileged commands or network.
"""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import os
import shutil
import subprocess

import pytest

from scripts.ci.build_apt_index import sha256, stage

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in (
        "apt-get", "dpkg-deb", "dpkg-scanpackages", "gpg", "gpgconf")),
    reason="native APT and OpenPGP tools unavailable",
)


def run(command, *, cwd=None, env=None, check=True):
    return subprocess.run(command, cwd=cwd, env=env, check=check,
                          capture_output=True, text=True, timeout=40)


@pytest.fixture
def signed_repo(tmp_path, short_ipc_path):
    control = tmp_path / "payload/DEBIAN"
    control.mkdir(parents=True)
    (control / "control").write_text(
        "Package: smoothcast\nVersion: 2.8.0\nArchitecture: amd64\n"
        "Maintainer: Fixture <fixture@example.invalid>\nDescription: Synthetic APT fixture\n",
        encoding="ascii",
    )
    package = tmp_path / "smoothcast_2.8.0_amd64.deb"
    run(["dpkg-deb", "--root-owner-group", "--build", str(control.parent), str(package)])
    repo = tmp_path / "repo"
    release = stage(package, repo, version="2.8.0", digest=sha256(package),
                    suite="test", now=datetime.now(timezone.utc))
    home = short_ipc_path / "gnupg"  # gpg-agent listens under it, and a socket path has a length limit
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--no-tty"]
    key = "SmoothCast test <fixture@example.invalid>"
    try:
        run([*gpg, "--pinentry-mode", "loopback", "--passphrase", "",
             "--quick-generate-key", key, "ed25519", "sign", "1d"])
        keyring = tmp_path / "fixture.gpg"
        keyring.write_bytes(subprocess.check_output([*gpg, "--export", key], timeout=10))
        yield repo, release, package, keyring, gpg
    finally:
        run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=False)


def sign(release, gpg):
    run([*gpg, "--yes", "--output", str(release.with_name("InRelease")),
         "--clearsign", str(release)])


def client(tmp_path, repo, keyring):
    root = tmp_path / "client"
    for rel in ("etc/parts", "etc/sources.list.d", "etc/trusted.gpg.d",
                "state/lists/partial", "cache/archives/partial", "log", "download"):
        (root / rel).mkdir(parents=True)
    (root / "state/status").write_text("", encoding="ascii")
    (root / "etc/sources.list").write_text(
        f"deb [arch=amd64 signed-by={keyring}] {repo.as_uri()} test main\n", encoding="ascii")
    config = root / "apt.conf"
    config.write_text(f'''Dir "{root}";
Dir::Etc "{root}/etc";
Dir::Etc::main "/dev/null";
Dir::Etc::parts "{root}/etc/parts";
Dir::Etc::sourcelist "{root}/etc/sources.list";
Dir::Etc::sourceparts "{root}/etc/sources.list.d";
Dir::Etc::trusted "{root}/etc/trusted.gpg";
Dir::Etc::trustedparts "{root}/etc/trusted.gpg.d";
Dir::State "{root}/state";
Dir::State::status "{root}/state/status";
Dir::Cache "{root}/cache";
Dir::Log "{root}/log";
APT::Architecture "amd64";
APT::Architectures {{ "amd64"; }};
Acquire::Languages "none";
Acquire::Retries "0";
Acquire::Check-Valid-Until "true";
APT::Update::Error-Mode "any";
''', encoding="ascii")
    # This is a file-only fixture in a private temp tree, not a system update.
    # The current account must read the fixture even when pytest runs as root.
    env = {**os.environ, "APT_CONFIG": str(config), "LC_ALL": "C", "HOME": str(root)}
    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    args = ["apt-get", "-o", f"APT::Sandbox::User={user}"]
    return lambda *cmd, check=True: run([*args, *cmd], cwd=root / "download", env=env, check=check), root


def test_real_apt_accepts_signed_index_and_exact_download(tmp_path, signed_repo):
    repo, release, package, keyring, gpg = signed_repo
    sign(release, gpg)
    apt, root = client(tmp_path, repo, keyring)
    apt("update")
    apt("download", "smoothcast=2.8.0")
    downloaded = root / "download" / package.name
    assert sha256(downloaded) == sha256(package)
    assert not (root / "state/status").read_bytes()


@pytest.mark.parametrize("failure", ["unsigned", "tampered", "expired", "wrong-key"])
def test_real_apt_rejects_untrusted_metadata(tmp_path, signed_repo, failure):
    repo, release, _, keyring, gpg = signed_repo
    if failure == "expired":
        lines = release.read_text(encoding="ascii").splitlines()
        expired = format_datetime(datetime.now(timezone.utc) - timedelta(days=1), usegmt=True)
        release.write_text("\n".join(f"Valid-Until: {expired}" if line.startswith("Valid-Until:")
                                     else line for line in lines) + "\n", encoding="ascii")
    if failure != "unsigned":
        sign(release, gpg)
    if failure == "tampered":
        signed = release.with_name("InRelease")
        signed.write_bytes(signed.read_bytes().replace(b"Suite: test", b"Suite: stable"))
    if failure == "wrong-key":
        other = "Other fixture <other@example.invalid>"
        run([*gpg, "--pinentry-mode", "loopback", "--passphrase", "",
             "--quick-generate-key", other, "ed25519", "sign", "1d"])
        keyring.write_bytes(subprocess.check_output([*gpg, "--export", other], timeout=10))
    apt, root = client(tmp_path, repo, keyring)
    result = apt("update", check=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert apt("download", "smoothcast=2.8.0", check=False).returncode != 0
    assert not list((root / "download").glob("*.deb"))


def test_real_apt_rejects_tampered_package(tmp_path, signed_repo):
    repo, release, package, keyring, gpg = signed_repo
    sign(release, gpg)
    apt, root = client(tmp_path, repo, keyring)
    apt("update")
    artifact = repo / "pool/main/s/smoothcast" / package.name
    original = artifact.read_bytes()
    artifact.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    result = apt("download", "smoothcast=2.8.0", check=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Hash Sum mismatch" in result.stdout + result.stderr
    assert not (root / "download" / package.name).exists()
