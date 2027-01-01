"""Native Debian package assembly tests using a synthetic frozen payload."""
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess

import pytest

from scripts.ci import build_quickjs
from scripts.ci.build_debian_deb import build, worker_tools

_OS_RELEASE = Path("/etc/os-release")
_OS_TEXT = _OS_RELEASE.read_text(encoding="utf-8") if _OS_RELEASE.is_file() else ""
_TARGET = ("ubuntu-26.04" if 'VERSION_ID="26.04"' in _OS_TEXT.splitlines()
           else "ubuntu-24.04") if "ID=ubuntu" in _OS_TEXT.splitlines() else "debian-13"

pytestmark = pytest.mark.skipif(
    platform.machine() not in {"x86_64", "AMD64"}
    or not shutil.which("dpkg-deb")
    or not (("ID=debian" in _OS_TEXT.splitlines() and 'VERSION_ID="13"' in _OS_TEXT.splitlines())
            or ("ID=ubuntu" in _OS_TEXT.splitlines()
                and any(f'VERSION_ID="{version}"' in _OS_TEXT.splitlines()
                        for version in ("24.04", "26.04")))),
    reason="native Debian 13 or supported Ubuntu LTS packaging fixture",
)


@pytest.fixture(autouse=True)
def quickjs(monkeypatch):
    """No test here fetches or compiles it; the hosted package build does."""
    def build_it(program, licence):
        program.write_bytes(b"#!/bin/sh\n")
        program.chmod(0o755)
        licence.write_text("MIT\n", encoding="ascii")
    monkeypatch.setattr(build_quickjs, "build", build_it)


@pytest.fixture
def inputs(tmp_path):
    payload = tmp_path / "payload"
    payload.mkdir()
    for name in ("SmoothCast", "SmoothCastCLI"):
        path = payload / name
        path.write_bytes(b"#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    (payload / "alias").symlink_to("SmoothCast")
    notice = tmp_path / "copyright"
    notice.write_text("Synthetic fixture only\n", encoding="utf-8")
    return payload, tmp_path / "out", notice


def assemble(inputs, **overrides):
    payload, output, notice = inputs
    kwargs = dict(version="2.8.0", dependencies="ffmpeg, libc6",
                  copyright_notice=notice, maintainer="Fixture <fixture@example.invalid>", target=_TARGET)
    kwargs.update(overrides)
    return build(payload, output, **kwargs)


def test_native_package_metadata_and_layout(inputs, tmp_path):
    result = assemble(inputs)
    assert result.name == "smoothcast_2.8.0_amd64.deb"
    import hashlib
    checksum = result.with_suffix(result.suffix + ".sha256")
    expected = hashlib.sha256(result.read_bytes()).hexdigest()
    assert checksum.read_text(encoding="ascii") == f"{expected}  {result.name}\n"
    for field, expected in (("Package", "smoothcast"), ("Version", "2.8.0"),
                            ("Architecture", "amd64"), ("Depends", "ffmpeg, libc6, " + worker_tools(_TARGET)),
                            ("Recommends", ""), ("Build-Target", _TARGET)):
        actual = subprocess.check_output(["dpkg-deb", "-f", str(result), field], text=True)
        assert actual.strip() == expected
    extracted = tmp_path / "extracted"
    subprocess.run(["dpkg-deb", "-x", str(result), str(extracted)], check=True)
    assert (extracted / "usr/lib/smoothcast/alias").readlink() == Path("SmoothCast")
    assert (extracted / "usr/bin/smoothcast").stat().st_mode & 0o111
    assert (extracted / "usr/share/doc/smoothcast/copyright").read_bytes() == inputs[2].read_bytes()
    with pytest.raises(FileExistsError):
        assemble(inputs)


def test_refuses_a_preexisting_checksum_sidecar(inputs):
    inputs[1].mkdir()
    sidecar = inputs[1] / "smoothcast_2.8.0_amd64.deb.sha256"
    sidecar.write_text("preserve me\n", encoding="ascii")
    with pytest.raises(FileExistsError):
        assemble(inputs)
    assert sidecar.read_text(encoding="ascii") == "preserve me\n"
    assert not (inputs[1] / "smoothcast_2.8.0_amd64.deb").exists()


@pytest.mark.parametrize("overrides", [dict(version="../2.8.0"), dict(version="02.8.0"),
                                     dict(dependencies="ffmpeg\nMaintainer: injected"),
                                     dict(dependencies=""), dict(maintainer="Not an email")])
def test_refuses_bad_control_fields(inputs, overrides):
    with pytest.raises(ValueError):
        assemble(inputs, **overrides)
    assert not inputs[1].exists()


def test_refuses_outside_symlink(inputs, tmp_path):
    (inputs[0] / "outside").symlink_to(tmp_path / "copyright")
    with pytest.raises(ValueError, match="unsafe payload symlink"):
        assemble(inputs)
    assert not inputs[1].exists()


def test_refuses_privileged_executable(inputs):
    (inputs[0] / "SmoothCast").chmod(0o4755)
    with pytest.raises(ValueError, match="unsafe payload entry"):
        assemble(inputs)


def test_refuses_missing_payload_executable(inputs):
    (inputs[0] / "SmoothCastCLI").unlink()
    with pytest.raises(ValueError, match="missing native executable"):
        assemble(inputs)


@pytest.mark.parametrize("umask", [0o022, 0o077])
def test_package_modes_are_independent_of_builder_permissions(inputs, tmp_path, umask):
    payload = inputs[0]
    (payload / "SmoothCast").chmod(0o777)
    nested = payload / "assets"
    nested.mkdir(mode=0o777)
    nested.chmod(0o777)
    data = nested / "data.txt"
    data.write_text("fixture", encoding="ascii")
    data.chmod(0o666)
    previous = os.umask(umask)
    try:
        result = assemble(inputs)
    finally:
        os.umask(previous)
    extracted = tmp_path / "permissions"
    subprocess.run(["dpkg-deb", "-x", str(result), str(extracted)], check=True)
    for rel in ("usr", "usr/lib", "usr/lib/smoothcast", "usr/lib/smoothcast/assets",
                "usr/bin", "usr/share/doc/smoothcast"):
        assert stat.S_IMODE((extracted / rel).stat().st_mode) == 0o755
    for rel in ("usr/lib/smoothcast/SmoothCast", "usr/bin/smoothcast"):
        assert stat.S_IMODE((extracted / rel).stat().st_mode) == 0o755
    assert stat.S_IMODE((extracted / "usr/lib/smoothcast/assets/data.txt").stat().st_mode) == 0o644
    assert stat.S_IMODE((extracted / "usr/share/doc/smoothcast/copyright").stat().st_mode) == 0o644
    assert (extracted / "usr/lib/smoothcast/alias").readlink() == Path("SmoothCast")
    assert stat.S_IMODE(data.stat().st_mode) == 0o666
    assert stat.S_IMODE((payload / "SmoothCast").stat().st_mode) == 0o777
    listing = subprocess.check_output(["dpkg-deb", "--contents", str(result)], text=True)
    assert all(row.split()[1] == "root/root" for row in listing.splitlines())


def test_package_ships_a_branded_desktop_entry_for_the_native_launcher(inputs, tmp_path):
    result = assemble(inputs)
    extracted = tmp_path / "extracted-desktop"
    subprocess.run(["dpkg-deb", "-x", str(result), str(extracted)], check=True)
    entry = extracted / "usr/share/applications/smoothcast.desktop"
    text = entry.read_text(encoding="utf-8")
    assert entry.stat().st_mode & 0o777 == 0o644
    assert text.startswith("[Desktop Entry]\n") and "Name=SmoothCast\n" in text
    assert "Exec=/usr/bin/smoothcast\n" in text and "Terminal=false\n" in text
    assert "flatpak" not in text.lower() and "Icon=" not in text   # no icon asset is packaged yet
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", str(entry)], check=True)


def test_package_inventories_every_regular_file_with_md5sums_and_records_the_source_sha(inputs, tmp_path):
    import hashlib
    sha = "0123456789abcdef0123456789abcdef01234567"
    result = assemble(inputs, source_sha=sha)
    control = tmp_path / "control"
    subprocess.run(["dpkg-deb", "-e", str(result), str(control)], check=True)
    lines = (control / "md5sums").read_text(encoding="utf-8").splitlines()
    extracted = tmp_path / "extracted-md5"
    subprocess.run(["dpkg-deb", "-x", str(result), str(extracted)], check=True)
    listed = {}
    for line in lines:
        digest, path = line.split("  ", 1)
        listed[path] = digest
    regular = sorted(str(p.relative_to(extracted)) for p in extracted.rglob("*")
                     if p.is_file() and not p.is_symlink())
    assert sorted(listed) == regular and "usr/lib/smoothcast/alias" not in listed
    for path, digest in listed.items():
        assert hashlib.md5((extracted / path).read_bytes()).hexdigest() == digest
    assert subprocess.check_output(["dpkg-deb", "-f", str(result), "Source-Sha"],
                                   text=True).strip() == sha
    subprocess.run(["dpkg-deb", "-I", str(result)], check=True, capture_output=True)


def test_refuses_a_malformed_source_sha(inputs):
    with pytest.raises(ValueError):
        assemble(inputs, source_sha="not-a-sha")


@pytest.mark.skipif(not Path("/usr/bin/cc").exists(), reason="the C compiler cc is not installed")
def test_only_ubuntu_packages_carry_the_one_setuid_helper(inputs, tmp_path, monkeypatch):
    """A synthetic Ubuntu build on any packaging host; only the distribution check is replaced."""
    from scripts.ci import build_debian_deb
    monkeypatch.setattr(build_debian_deb, "validate_build_target", lambda *a: None)
    payload, output, notice = inputs
    for target in build_debian_deb.BUILD_TARGETS:
        result = assemble((payload, output / target, notice), target=target)
        rows = [row.split() for row in subprocess.check_output(
            ["dpkg-deb", "--contents", str(result)], text=True).splitlines()]
        special = [(row[0], row[1], row[5]) for row in rows if set(row[0]) & set("sStT")]
        assert special == ([("-rwsr-xr-x", "root/root", "./usr/lib/smoothcast/link-namespace")]
                           if target.startswith("ubuntu") else [])
        names = {row[5]: row[0] for row in rows}
        assert names.get("./usr/lib/smoothcast/qjs") == ("-rwxr-xr-x" if target == "ubuntu-24.04" else None)
        assert ("./usr/share/doc/smoothcast/QuickJS-LICENSE" in names) is (target == "ubuntu-24.04")
        control = tmp_path / f"control-{target}"
        subprocess.run(["dpkg-deb", "-e", str(result), str(control)], check=True)
        assert sorted(path.name for path in control.iterdir()) == ["control", "md5sums"]  # no maintainer script
        listed = "usr/lib/smoothcast/link-namespace\n" in (control / "md5sums").read_text(encoding="utf-8")
        assert listed is target.startswith("ubuntu")
    (payload / "link-namespace").write_text("planted", encoding="ascii")
    with pytest.raises(ValueError, match="already has a link-namespace"):
        assemble((payload, output / "planted", notice), target="ubuntu-24.04")
