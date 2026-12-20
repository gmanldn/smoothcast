"""Defensive tests: corrupt/hostile files must never crash launch or refresh (#580)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import checkout_refresh as refresh
import launch


def _write_version(root, text):
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "version.py").write_bytes(text)


def test_read_version_accepts_normal_file(tmp_path):
    _write_version(tmp_path, b"MAJOR = 2\nMINOR = 1\nPATCH = 7\n")
    assert refresh.read_version(tmp_path) == (2, 1, 7)


@pytest.mark.parametrize("payload", [
    b"MAJOR = 1\nMINOR = 0\nPATCH = " + b"(" * 5000 + b"1" + b")" * 5000 + b"\n",
    b"x = " + b"-" * 100000 + b"1\n",
    b"MAJOR = 1\n" + b"# pad\n" * 20000,
    b"\xff\xfe\x00MAJOR = 1",
    b"MAJOR = 1\x00\n",
])
def test_read_version_survives_hostile_source(tmp_path, payload):
    _write_version(tmp_path, payload)
    assert refresh.read_version(tmp_path) is None


def test_read_version_missing_or_directory(tmp_path):
    assert refresh.read_version(tmp_path) is None
    (tmp_path / "src" / "version.py").mkdir(parents=True)
    assert refresh.read_version(tmp_path) is None


def test_app_identity_falls_back_when_assets_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    assert launch.app_identity() == ("local.cast-control", "/local/cast_control")


def test_app_identity_falls_back_on_undecodable_or_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    assets = tmp_path / "src" / "smoothcast_assets"
    assets.mkdir(parents=True)
    (assets / "__init__.py").write_bytes(b"\xff\xfeAPP_ID = 'x'")
    assert launch.app_identity()[0] == "local.cast-control"
    (assets / "__init__.py").unlink()
    (assets / "__init__.py").mkdir()
    assert launch.app_identity()[0] == "local.cast-control"


def test_app_identity_rejects_unsafe_id_characters(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    assets = tmp_path / "src" / "smoothcast_assets"
    assets.mkdir(parents=True)
    (assets / "__init__.py").write_text('APP_ID = "bad id;rm"\n')
    assert launch.app_identity()[0] == "local.cast-control"
    (assets / "__init__.py").write_text('APP_ID = "org.example.cast-x"\n')
    assert launch.app_identity() == ("org.example.cast-x", "/org/example/cast_x")


def test_cgroup_tolerates_undecodable_bytes(monkeypatch):
    monkeypatch.setattr(launch.sys, "platform", "linux")
    real = Path.read_text

    def fake(self, encoding=None, errors=None):
        if self.name == "cgroup" and self.parent.name == "1":
            return b"0::/user.slice/\xff\xfe/app.service\n".decode(
                encoding or "ascii", errors or "strict")
        return real(self, encoding, errors)

    monkeypatch.setattr(Path, "read_text", fake)
    assert launch.systemd_service_cgroup(1) is not None
    assert launch.desktop_command(["x"])  # never raises


def test_run_managed_cleans_ready_dir_when_chmod_fails(tmp_path, monkeypatch):
    created = []
    monkeypatch.setattr(launch.managed_startup, "pending", lambda root: ("t", "c"))
    monkeypatch.setattr(launch.tempfile, "mkdtemp",
                        lambda prefix: created.append(str(tmp_path / "rd")) or
                        (tmp_path / "rd").mkdir() or str(tmp_path / "rd"))

    def boom(*_a):
        raise PermissionError("chmod denied")

    monkeypatch.setattr(launch.os, "chmod", boom)
    with pytest.raises(PermissionError):
        launch.run_managed(tmp_path, ["true"], {})
    assert created and not (tmp_path / "rd").exists()
