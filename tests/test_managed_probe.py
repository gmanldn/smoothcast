"""GUI-free health probe for staged generations (#580)."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import bootstrap
import managed_generations as mg
import managed_probe as mp

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="No race-safe staging primitive")

APP = "src/cast_control.py"


@pytest.fixture(autouse=True)
def _legacy_gtk_required(monkeypatch):
    """Pre-existing tests exercise the legacy native-GTK opt-in; GTK-free ones delenv."""
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")


def generation(tmp_path: Path, *, with_venv: bool = False) -> Path:
    gen = tmp_path / "generation"
    (gen / "src").mkdir(parents=True)
    (gen / APP).write_text("# app\n")
    if with_venv:
        (gen / ".venv" / "bin").mkdir(parents=True)
        (gen / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n")
    return gen


def green() -> None:
    """Make every runtime check succeed without running real subprocesses."""
    mock.patch.object(bootstrap, "check_tools", return_value=[]).start()
    mock.patch.object(bootstrap, "python_ok", return_value=True).start()
    mock.patch.object(bootstrap, "works", return_value=True).start()


def test_probe_rejects_generation_without_app_entry(tmp_path):
    gen = tmp_path / "empty"
    gen.mkdir()
    with mock.patch.object(bootstrap, "works",
                           side_effect=AssertionError("no subprocess")):
        assert mp.default_probe(gen) is False


def test_probe_only_runs_import_only_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    calls = []
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda _p, code, **_: calls.append(code) or True):
        assert mp.default_probe(gen) is True
    assert calls == [bootstrap.GUI_CHECK, bootstrap.CAST_DEPENDENCIES_CHECK]


def test_probe_prefers_staged_venv_python(tmp_path):
    gen = generation(tmp_path, with_venv=True)
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen) is True
    assert seen == [gen / ".venv" / "bin" / "python"] * 2


def test_probe_falls_back_to_current_interpreter(tmp_path):
    gen = generation(tmp_path)
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen) is True
    assert seen == [Path(sys.executable)] * 2


@pytest.mark.parametrize("failing", ["python", "gui", "cast", "media"])
def test_probe_rejects_failed_runtime_check(tmp_path, failing):
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools",
                           return_value=["ffmpeg (missing)"] if failing == "media" else []), \
         mock.patch.object(bootstrap, "python_ok", return_value=failing != "python"), \
         mock.patch.object(bootstrap, "works",
                           side_effect=[failing != "gui", failing != "cast"]):
        assert mp.default_probe(gen) is False


def test_default_probe_activates_a_staged_generation(tmp_path):
    root = tmp_path / "install"
    root.mkdir(mode=0o700)
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / APP).write_text("# app\n")
    data = (source / APP).read_bytes()
    commit = "a" * 40
    mg.stage_local_snapshot(root, source, commit, {
        APP: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}})
    green()
    try:
        import managed_activation as ma
        txn = ma.activate(root, commit, probe=mp.default_probe)
        ma.acknowledge(root, txn, commit)
        assert ma.read_active(root)["current"] == commit
    finally:
        mock.patch.stopall()


@pytest.mark.parametrize("with_venv", [False, True])
def test_probe_explicit_installed_fallback_never_overrides_stage_runtime(tmp_path, with_venv):
    gen = generation(tmp_path, with_venv=with_venv)
    installed_python = tmp_path / "installed" / ".venv" / "bin" / "python"
    installed_python.parent.mkdir(parents=True)
    installed_python.touch()
    seen = []
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda p, _code, **_: seen.append(Path(p)) or True):
        assert mp.default_probe(gen, fallback_python=installed_python)
    expected = gen / ".venv" / "bin" / "python" if with_venv else installed_python
    assert seen == [expected] * 2


def test_install_runtime_locates_the_install_owned_interpreter(tmp_path):
    assert mp.install_runtime(tmp_path) is None
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    assert mp.install_runtime(tmp_path) == python


def test_probe_passes_without_gtk_when_gtk_optional(tmp_path, monkeypatch):
    """A GTK-free machine must still pass the update health probe (#350, #961)."""
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    gen = generation(tmp_path)
    calls = []
    def works(_p, code, **_):
        calls.append(code)
        return code != bootstrap.GUI_CHECK
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", side_effect=works):
        assert mp.default_probe(gen) is True
    assert bootstrap.GUI_CHECK not in calls


def test_probe_still_requires_gtk_for_legacy_native_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    gen = generation(tmp_path)
    with mock.patch.object(bootstrap, "check_tools", return_value=[]), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works",
                           side_effect=lambda _p, code, **_: code != bootstrap.GUI_CHECK):
        assert mp.default_probe(gen) is False


def test_linux_core_packages_exclude_gtk_even_with_legacy_opt_in(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    for manager in bootstrap.LINUX_PACKAGES:
        assert not any("gi" in p or "gtk" in p or "adw" in p or "libadwaita" in p
                       or "gobject" in p for p in bootstrap.linux_packages(manager))
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    for manager, names in bootstrap.LINUX_CORE_PACKAGES.items():
        assert bootstrap.linux_packages(manager) == names
        assert not any("gtk" in name or "adwaita" in name for name in names)


def test_pick_runtime_accepts_gtk_free_python(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_REQUIRE_GTK", raising=False)
    with mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", return_value=False):
        assert bootstrap.pick_runtime(["/usr/bin/python3"]) == Path("/usr/bin/python3")


@pytest.mark.parametrize("cast_ok,daemon_ok,media_ok,expected", [
    (True, True, True, True),
    (False, True, True, False),
    (True, False, True, False),
    (True, True, False, False),
])
def test_daemon_only_generation_ignores_legacy_gtk_requirement(
        tmp_path, monkeypatch, cast_ok, daemon_ok, media_ok, expected):
    gen = generation(tmp_path)
    (gen / APP).unlink()
    (gen / mp.DAEMON_ENTRY).write_text("# headless entry\n")
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    with mock.patch.object(bootstrap, "gui_ok",
                           side_effect=AssertionError("GTK must not be probed")), \
         mock.patch.object(bootstrap, "python_ok", return_value=True), \
         mock.patch.object(bootstrap, "works", return_value=cast_ok), \
         mock.patch.object(mp, "daemon_importable", return_value=daemon_ok), \
         mock.patch.object(bootstrap, "check_tools",
                           return_value=[] if media_ok else ["ffmpeg"]):
        assert mp.default_probe(gen) is expected
