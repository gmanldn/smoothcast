"""Native Debian package assembly tests using a synthetic frozen payload."""
from pathlib import Path
import platform
import shutil
import subprocess

import pytest

from scripts.ci.build_debian_deb import build

pytestmark = pytest.mark.skipif(
    platform.machine() not in {"x86_64", "AMD64"}
    or not shutil.which("dpkg-deb") or not Path("/etc/os-release").is_file()
    or 'VERSION_ID="13"' not in Path("/etc/os-release").read_text(encoding="utf-8")
    or "ID=debian" not in Path("/etc/os-release").read_text(encoding="utf-8").splitlines(),
    reason="native Debian 13 packaging fixture",
)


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
                  copyright_notice=notice, maintainer="Fixture <fixture@example.invalid>")
    kwargs.update(overrides)
    return build(payload, output, **kwargs)


def test_native_package_metadata_and_layout(inputs, tmp_path):
    result = assemble(inputs)
    assert result.name == "smoothcast_2.8.0_amd64.deb"
    for field, expected in (("Package", "smoothcast"), ("Version", "2.8.0"),
                            ("Architecture", "amd64"), ("Depends", "ffmpeg, libc6")):
        actual = subprocess.check_output(["dpkg-deb", "-f", str(result), field], text=True)
        assert actual.strip() == expected
    extracted = tmp_path / "extracted"
    subprocess.run(["dpkg-deb", "-x", str(result), str(extracted)], check=True)
    assert (extracted / "usr/lib/smoothcast/alias").readlink() == Path("SmoothCast")
    assert (extracted / "usr/bin/smoothcast").stat().st_mode & 0o111
    assert (extracted / "usr/share/doc/smoothcast/copyright").read_bytes() == inputs[2].read_bytes()
    with pytest.raises(FileExistsError):
        assemble(inputs)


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
