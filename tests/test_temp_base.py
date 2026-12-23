"""The disk-backed temp base: SMOOTHCAST_TMPDIR, per-user default, CI unchanged (hermetic)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))

import temp_base  # noqa: E402


def test_override_wins_and_is_created_private(tmp_path):
    target = tmp_path / "a" / "b"
    got = temp_base.base({"SMOOTHCAST_TMPDIR": str(target)})
    assert got == target and target.is_dir()
    # Windows uses the profile ACL, not Unix group/other mode bits.
    if os.name != "nt":
        assert target.stat().st_mode & 0o077 == 0
        assert target.stat().st_uid == os.getuid()
    assert not target.is_symlink()


def test_empty_override_and_ci_leave_the_system_temp_alone(tmp_path):
    assert temp_base.base({"SMOOTHCAST_TMPDIR": ""}) is None
    assert temp_base.base({"CI": "true", "HOME": str(tmp_path)}) is None
    assert temp_base.base({"GITHUB_ACTIONS": "true"}) is None


def test_default_is_under_the_user_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert temp_base.base({}) == tmp_path / ".cache" / "smoothcast" / "tmp"


def test_unusable_base_falls_back(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert temp_base.base({"SMOOTHCAST_TMPDIR": str(blocker / "sub")}) is None


def test_child_env_points_tmpdir_at_the_base(tmp_path):
    env = temp_base.child_env({"SMOOTHCAST_TMPDIR": str(tmp_path / "t"), "X": "1"})
    assert env["TMPDIR"] == str(tmp_path / "t") and env["X"] == "1"
    assert "TMPDIR" not in temp_base.child_env({"SMOOTHCAST_TMPDIR": ""})


def test_activate_redirects_tempfile_and_restores(monkeypatch, tmp_path):
    monkeypatch.setenv("SMOOTHCAST_TMPDIR", str(tmp_path / "t"))
    monkeypatch.setenv("TMPDIR", "/nonexistent")
    saved = tempfile.tempdir
    try:
        assert temp_base.activate() == tmp_path / "t"
        assert tempfile.gettempdir() == str(tmp_path / "t")
    finally:
        tempfile.tempdir = saved


def test_activate_pins_the_base_so_a_later_home_swap_cannot_move_it(monkeypatch, tmp_path):
    # activate() pins SMOOTHCAST_TMPDIR/TMPDIR in os.environ. Register both with
    # monkeypatch first so they are restored (to *unset*, on CI) after the test;
    # delenv alone records nothing for a variable that is not set, and the leaked
    # pin made later tests on the same xdist worker see a stale base.
    monkeypatch.setenv("SMOOTHCAST_TMPDIR", "")
    monkeypatch.setenv("TMPDIR", tempfile.gettempdir())
    monkeypatch.delenv("SMOOTHCAST_TMPDIR")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "h1"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "h1"))
    saved = tempfile.tempdir
    try:
        first = temp_base.activate()
        monkeypatch.setenv("HOME", str(tmp_path / "h2"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "h2"))
        assert temp_base.base() == first == tmp_path / "h1" / ".cache" / "smoothcast" / "tmp"
    finally:
        tempfile.tempdir = saved


def test_the_test_session_itself_runs_on_the_base():
    """pytest_permit activated it at session start (unless CI or opted out)."""
    base = temp_base.base()
    if base is not None:
        assert tempfile.gettempdir() == str(base)


def test_explicit_child_profile_controls_actual_temp_directory(monkeypatch, tmp_path):
    ambient = tmp_path / "ambient"
    child = tmp_path / "child"
    monkeypatch.setenv("HOME", str(ambient))
    monkeypatch.setenv("USERPROFILE", str(ambient))
    env = dict(os.environ)
    for key in ("CI", "GITHUB_ACTIONS", "SMOOTHCAST_TMPDIR", "TMPDIR"):
        env.pop(key, None)
    env.update(HOME=str(child), USERPROFILE=str(child))
    configured = temp_base.child_env(env)
    expected = child / ".cache" / "smoothcast" / "tmp"
    assert configured["TMPDIR"] == str(expected)
    assert not ambient.exists()
    result = subprocess.run(
        [sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
        env=configured, capture_output=True, text=True, check=True, timeout=10)
    assert Path(result.stdout.strip()) == expected
