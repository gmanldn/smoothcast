"""Portable checks for the adverse-condition MSI matrix (#532); never runs Windows Installer."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import msi_adverse_matrix as adverse  # noqa: E402

MANIFEST = {"files": [{"path": p} for p in (
    "SmoothCast.exe", "SmoothCastCLI.exe", "_internal/base_library.zip", "_internal/zlib1.dll",
    "_internal/gi/Gtk-4.0.typelib", "_internal/share/icons/hicolor/index.theme")]}
EXE, MSI, LOG = Path("C:/Windows/System32/msiexec.exe"), Path("C:/c/SmoothCast-1.0.0-x64.msi"), Path("C:/l/x.log")


def test_commands_are_silent_never_reboot_and_accept_only_the_known_property():
    if not EXE.is_absolute():       # POSIX: drive paths are relative; use absolute stand-ins
        exe, msi, log = Path("/w/msiexec.exe"), Path("/c/a.msi"), Path("/l/x.log")
    else:
        exe, msi, log = EXE, MSI, LOG
    argv = adverse.command(exe, "/fomus", msi, log)
    assert argv[1:3] == ["/fomus", str(msi)] and argv[-4:] == ["/qn", "/norestart", "/L*v", str(log)]
    assert "ALLUSERS=1" in adverse.command(exe, "/i", msi, log, "ALLUSERS=1")
    for bad in (("/a",), ("/i", "TARGETDIR=C:\\")):
        with pytest.raises(adverse.AdverseError):
            adverse.command(exe, bad[0], msi, log, *bad[1:])
    with pytest.raises(adverse.AdverseError):
        adverse.command(Path("msiexec.exe"), "/i", msi, log)


def test_victims_cover_a_shallow_and_the_deepest_nested_folder():
    assert adverse.victims(MANIFEST) == {
        "shallow": "_internal/base_library.zip",
        "nested": "_internal/share/icons/hicolor/index.theme"}
    with pytest.raises(adverse.AdverseError):
        adverse.victims({"files": [{"path": "SmoothCast.exe"}]})


def test_seeding_and_damage_stay_inside_the_install_folder(tmp_path):
    install = tmp_path / "Programs" / "SmoothCast"
    seeded = adverse.seed_damaged_copy(install, MANIFEST)
    assert "SmoothCastCLI.exe" in seeded and f"_internal/{adverse.STALE_NAME}" in seeded
    files = sorted(p.relative_to(install).as_posix() for p in install.rglob("*") if p.is_file())
    assert files == sorted(seeded)
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and install not in p.parents]
    for relative in seeded:
        target = install.joinpath(*relative.split("/"))
        assert target.read_bytes() == adverse.GARBAGE
        assert target.stat().st_mtime > target.stat().st_ctime - 1    # looks user-modified
    damaged = adverse.damage_installed(install, MANIFEST)
    assert not install.joinpath("_internal", "share", "icons", "hicolor", "index.theme").exists()
    assert damaged[1] == "_internal/share/icons/hicolor/index.theme"
    install.joinpath("_internal", "share", "icons", "hicolor").mkdir(parents=True, exist_ok=True)
    left = adverse.leave_runtime_files(install, MANIFEST)
    assert all(install.joinpath(*item.split("/")).is_file() for item in left)


def test_record_is_green_only_when_every_step_passed_in_order():
    passed = {name: {"status": "pass", "detail": ""} for name in adverse.STEPS}
    assert adverse.record(commit="c", version="1.0.0", sha256="0" * 64, os_build="b", steps=passed)["ok"]
    partial = dict(list(passed.items())[:2])
    assert not adverse.record(commit="c", version="1.0.0", sha256=None, os_build="", steps=partial)["ok"]
    failed = {**passed, adverse.STEPS[-1]: {"status": "fail", "detail": "x"}}
    assert not adverse.record(commit="c", version="1.0.0", sha256=None, os_build="", steps=failed)["ok"]
    assert not adverse.dry_run()["ok"]


def test_timeout_and_missing_installer_are_errors_not_results():
    def slow(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("msiexec", 1)

    def absent(*_args, **_kwargs):
        raise FileNotFoundError("msiexec")

    for runner in (slow, absent):
        with pytest.raises(adverse.AdverseError):
            adverse.run(["msiexec"], runner=runner)


def test_matrix_refuses_any_machine_that_is_not_disposable_ci(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    report = tmp_path / "dist" / "adverse.json"
    assert adverse.main(["--candidate-dir", str(tmp_path), "--report", str(report)]) == 1
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["ok"] is False and result["steps"]["preflight"]["status"] == "fail"
    assert "disposable" in result["steps"]["preflight"]["detail"]
    assert adverse.main(["--candidate-dir", str(tmp_path), "--report", str(report), "--dry-run"]) == 0
    assert set(json.loads(report.read_text(encoding="utf-8"))["steps"]) == set(adverse.STEPS)


def test_log_text_reads_utf16_and_utf8(tmp_path):
    log = tmp_path / "a.log"
    log.write_bytes(adverse.ALL_USERS_MESSAGE.encode("utf-16"))
    assert adverse.ALL_USERS_MESSAGE in adverse.log_text(log)
    log.write_bytes(adverse.ALL_USERS_MESSAGE.encode("utf-8"))
    assert adverse.ALL_USERS_MESSAGE in adverse.log_text(log)


def test_refusal_text_matches_the_authored_launch_condition():
    product = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "Product.wxs"
    assert adverse.ALL_USERS_MESSAGE in product.read_text(encoding="utf-8")


def test_only_pre_existing_empty_folders_may_survive_an_uninstall(tmp_path):
    seeded = ["SmoothCastCLI.exe", "_internal/a/b/x.dll", "_internal/zz.dll"]
    precreated = adverse.folders_above(seeded)
    assert precreated == {"_internal/", "_internal/a/", "_internal/a/b/"}
    assert adverse.leftovers_after_uninstall(tmp_path / "gone", precreated) == ([], [])
    (tmp_path / "_internal" / "a" / "b").mkdir(parents=True)
    bad, tolerated = adverse.leftovers_after_uninstall(tmp_path, precreated)
    assert bad == [] and tolerated == ["_internal/", "_internal/a/", "_internal/a/b/"]
    # A file left behind, or a folder the harness never created, is a defect.
    (tmp_path / "_internal" / "a" / "b" / "stale.dll").write_bytes(b"x")
    (tmp_path / "other").mkdir()
    bad, tolerated = adverse.leftovers_after_uninstall(tmp_path, precreated)
    assert bad == ["_internal/a/b/stale.dll", "other/"]
    assert "_internal/a/b/" in tolerated


def test_remaining_marks_folders_with_a_trailing_slash(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "x.dll").write_bytes(b"x")
    assert adverse.remaining(tmp_path) == ["a/", "a/b/", "a/b/x.dll"]


def test_snapshot_detects_any_change_to_the_install_folder(tmp_path):
    assert adverse.snapshot(tmp_path / "absent") == []
    (tmp_path / "d").mkdir()
    before = adverse.snapshot(tmp_path)
    assert before == [("d/", 0)]
    (tmp_path / "d" / "f.dll").write_bytes(b"xx")
    assert adverse.snapshot(tmp_path) != before
    assert adverse.snapshot(tmp_path) == [("d/", 0), ("d/f.dll", 2)]


def test_holder_keeps_a_file_open_until_released_and_steps_are_registered(tmp_path):
    target = tmp_path / "held.dll"
    target.write_bytes(b"x")
    work = tmp_path / "work"
    work.mkdir()
    child = adverse.Holder(work, target)
    try:
        assert child.alive() and child.marker.exists()
    finally:
        child.release()
    assert not child.alive()
    assert adverse.STEPS[-2:] == ("uninstall_with_file_in_use", "reinstall_after_in_use_removal")
    assert adverse.IN_USE_ACCEPTED == (0, 3010)


def test_holder_that_cannot_open_its_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(adverse.time, "sleep", lambda _s: None)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(adverse.AdverseError):
        adverse.Holder(work, tmp_path / "missing.dll")
