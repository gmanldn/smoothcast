"""Opt-in native dpkg lifecycle in a disposable Debian 13 amd64 container.

Only synthetic packages, no maintainer scripts, no host installation, and a
fresh alternate root, package database and log for every test. No GUI/network.
"""
from pathlib import Path
import os
import platform
import shutil
import subprocess

import pytest

from scripts.ci.build_debian_deb import build

pytestmark = pytest.mark.skipif(
    os.environ.get("SMOOTHCAST_DEB_LIFECYCLE") != "1"
    or platform.system() != "Linux" or platform.machine() != "x86_64"
    or not hasattr(os, "geteuid") or os.geteuid() != 0
    or not all(shutil.which(tool) for tool in ("dpkg", "dpkg-deb", "dpkg-query"))
    or not Path("/etc/os-release").is_file()
    or 'VERSION_ID="13"' not in Path("/etc/os-release").read_text(encoding="utf-8")
    or "ID=debian" not in Path("/etc/os-release").read_text(encoding="utf-8").splitlines(),
    reason="explicit opt-in: disposable root Debian 13 amd64 container",
)


def run(args, *, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=30)


@pytest.fixture
def isolated_packages(tmp_path):
    root = tmp_path / "target"
    admin = root / "var/lib/dpkg"
    admin.mkdir(parents=True)
    (admin / "status").write_text("", encoding="ascii")
    log = root / "var/log/dpkg.log"
    log.parent.mkdir(parents=True)
    dpkg = ["dpkg", f"--root={root}", f"--admindir={admin}", f"--log={log}"]
    query = ["dpkg-query", f"--admindir={admin}"]
    control = tmp_path / "dependency/DEBIAN"
    control.mkdir(parents=True)
    (control / "control").write_text(
        "Package: smoothcast-fixture-dependency\nVersion: 1\nArchitecture: all\n"
        "Maintainer: Fixture <fixture@example.invalid>\nDescription: Synthetic dependency\n",
        encoding="ascii")
    dependency = tmp_path / "dependency.deb"
    run(["dpkg-deb", "--root-owner-group", "--build", str(control.parent), str(dependency)])
    return root, dpkg, query, dependency


def package(tmp_path, version, *, obsolete=False):
    payload = tmp_path / f"payload-{version}"
    payload.mkdir()
    for name in ("SmoothCast", "SmoothCastCLI"):
        entry = payload / name
        entry.write_text(f"#!/bin/sh\n# {version}\nexit 0\n", encoding="ascii")
        entry.chmod(0o755)
    if obsolete:
        (payload / "old-resource").write_text("old", encoding="ascii")
    notice = tmp_path / "copyright"
    notice.write_text("Synthetic test only\n", encoding="ascii")
    return build(payload, tmp_path / "packages", version=version,
                 dependencies="smoothcast-fixture-dependency", copyright_notice=notice,
                 maintainer="Fixture <fixture@example.invalid>")


def installed(query, version):
    result = run([*query, "-W", "-f=${Status}\n${Version}", "smoothcast"])
    assert result.stdout == f"install ok installed\n{version}"


def test_native_install_upgrade_reinstall_remove_purge_preserve_user_data(tmp_path, isolated_packages):
    root, dpkg, query, dependency = isolated_packages
    first = package(tmp_path, "2.8.0", obsolete=True)
    second = package(tmp_path, "2.8.1")
    config = root / "home/guest/.config/smoothcast/config.json"
    media = root / "home/guest/Videos/movie.mkv"
    for path, data in ((config, b'{"room":"fixture"}'), (media, b"fixture media")):
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
    run([*dpkg, "--install", str(dependency), str(first)])
    installed(query, "2.8.0")
    application = root / "usr/lib/smoothcast"
    launcher = root / "usr/bin/smoothcast"
    assert launcher.is_file() and (application / "old-resource").is_file()
    run([*dpkg, "--install", str(second)])
    installed(query, "2.8.1")
    assert not (application / "old-resource").exists()
    binary = application / "SmoothCast"
    expected = binary.read_bytes()
    assert b"# 2.8.1" in expected
    binary.write_bytes(b"corrupted fixture")
    run([*dpkg, "--install", str(second)])
    assert binary.read_bytes() == expected
    installed(query, "2.8.1")
    run([*dpkg, "--remove", "smoothcast"])
    assert not launcher.exists() and not binary.exists()
    run([*dpkg, "--purge", "smoothcast"])
    assert run([*query, "-W", "smoothcast"], check=False).returncode != 0
    assert config.read_bytes() == b'{"room":"fixture"}'
    assert media.read_bytes() == b"fixture media"


def test_missing_dependency_blocks_configuration_then_recovers(tmp_path, isolated_packages):
    _, dpkg, query, dependency = isolated_packages
    candidate = package(tmp_path, "2.8.0")
    result = run([*dpkg, "--install", str(candidate)], check=False)
    assert result.returncode != 0
    status = run([*query, "-W", "-f=${Status}", "smoothcast"])
    assert status.stdout == "install ok unpacked"
    run([*dpkg, "--install", str(dependency)])
    run([*dpkg, "--configure", "smoothcast"])
    installed(query, "2.8.0")
