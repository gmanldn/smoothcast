"""Process discovery recognises the headless daemon as an instance (#2007 cutover prep). GTK-free."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import launch  # noqa: E402

NO_PROC = Path("/definitely/not/a/proc")


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "install"
    (root / "src").mkdir(parents=True)
    (root / "setup").mkdir()
    (root / "setup" / "launch.py").write_text("")
    (root / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    for name in launch.APP_SCRIPTS:
        (root / "src" / name).write_text("")
    return root


def _proc(tmp_path, table):
    proc = tmp_path / "proc"
    for pid, argv in table.items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    return proc


def test_known_script_accepts_the_daemon_but_not_other_files(tree):
    assert launch.known_gui_script(str(tree / "src" / "sc_core_daemon.py"))
    assert launch.known_gui_script(str(tree / "src" / "cast_control.py"))
    assert not launch.known_gui_script(str(tree / "src" / "sc.py"))


def test_proc_scan_finds_daemon_and_gtk_in_one_tree_and_other_installs(tmp_path, tree, monkeypatch):
    gtk, daemon = (str(tree / "src" / n) for n in launch.APP_SCRIPTS)
    proc = _proc(tmp_path, {
        11: ["/usr/bin/python3", gtk], 12: ["/usr/bin/python3", daemon],
        13: ["/usr/bin/python3", str(tree / "src" / "sc.py")],
        14: ["/usr/bin/tail", daemon]})
    # Simulate the POSIX uid seam on Windows without disabling the owner check.
    if not hasattr(launch.os, "getuid"):
        monkeypatch.setattr(launch.os, "getuid", lambda: proc.stat().st_uid, raising=False)
    with mock.patch.object(launch.os, "getpid", return_value=1), \
         mock.patch.object(launch.os, "getppid", return_value=1):
        assert sorted(launch.gui_instances(proc, target=tree / "src" / "cast_control.py")) == [11, 12]
        assert launch.gui_instances(proc, target=tree / "src" / "cast_control.py",
                                    daemon_only=True) == [12]
        # another installation is only seen with all_installations
        other = ROOT / "src" / "cast_control.py"
        assert launch.gui_instances(proc, target=other) == []
        assert sorted(launch.gui_instances(proc, target=other, all_installations=True)) == [11, 12]
        assert launch.gui_instances(proc, target=other, all_installations=True,
                                    daemon_only=True) == [12]


def test_flat_ps_branch_matches_the_daemon(tree):
    daemon = str(tree / "src" / "sc_core_daemon.py")
    procs = [(7, ["\0flat", f"/venv/bin/python {daemon}"]), (8, ["\0flat", f"/usr/bin/vim {daemon}"])]
    other = ROOT / "src" / "cast_control.py"
    with mock.patch.object(launch, "_portable_processes", return_value=procs), \
         mock.patch.object(launch.os, "getpid", return_value=999):
        assert launch.gui_instances(NO_PROC, target=other) == []
        assert launch.gui_instances(NO_PROC, target=other, all_installations=True) == [7]
        assert launch.gui_instances(NO_PROC, target=tree / "src" / "cast_control.py") == [7]


def test_psutil_style_listing_finds_the_daemon(tree):
    daemon = str(tree / "src" / "sc_core_daemon.py")
    procs = [(21, ["python3", daemon]), (22, ["ffplay", daemon])]
    with mock.patch.object(launch, "_portable_processes", return_value=procs), \
         mock.patch.object(launch.os, "getpid", return_value=999):
        assert launch.gui_instances(NO_PROC, target=tree / "src" / "cast_control.py") == [21]


def test_native_launch_beside_a_daemon_points_at_the_web_ui_and_never_reclaims(capsys):
    reclaimed = []
    endpoint = {"pid": 5, "url": "http://h:1/"}
    with mock.patch.object(launch, "gui_instances", return_value=[5]), \
         mock.patch.object(launch, "_daemon_endpoint", return_value=endpoint), \
         mock.patch.object(launch, "activate_existing",
                           side_effect=AssertionError("a daemon has no window to activate")):
        assert launch.ensure_single_instance([], Path("/x/src/cast_control.py"),
                                             reclaim=reclaimed.append) == 3
    assert reclaimed == []
    assert "http://h:1/" in capsys.readouterr().err


def test_a_gtk_primary_beside_the_daemon_endpoint_is_not_mistaken_for_it():
    with mock.patch.object(launch, "_daemon_endpoint", return_value={"pid": 5, "url": "u"}):
        assert launch._only_the_daemon([5]) is True
        assert launch._only_the_daemon([5, 6]) is False
    with mock.patch.object(launch, "_daemon_endpoint", return_value=None):
        assert launch._only_the_daemon([5]) is False


def test_windows_without_psutil_still_finds_the_daemon_through_its_endpoint():
    endpoint = {"pid": 31, "url": "http://h:1/"}
    with mock.patch.object(launch, "_portable_processes", return_value=[]), \
         mock.patch.object(launch, "_daemon_endpoint", return_value=endpoint), \
         mock.patch.object(launch.sys, "platform", "win32"), \
         mock.patch.object(launch.os, "getpid", return_value=999):
        assert launch.gui_instances(NO_PROC, all_installations=True) == [31]
        assert launch.gui_instances(NO_PROC) == []   # a target probe never guesses
    with mock.patch.object(launch, "_portable_processes", return_value=[]), \
         mock.patch.object(launch, "_daemon_endpoint", return_value=None), \
         mock.patch.object(launch.sys, "platform", "win32"):
        assert launch.gui_instances(NO_PROC, all_installations=True) == []


def test_macos_listing_failure_never_invents_an_instance():
    with mock.patch.object(launch, "_portable_processes", return_value=[]), \
         mock.patch.object(launch, "_daemon_endpoint", side_effect=AssertionError("not consulted")), \
         mock.patch.object(launch.sys, "platform", "darwin"):
        assert launch.gui_instances(NO_PROC, all_installations=True) == []


def test_production_scan_ignores_explicitly_isolated_test_daemons(tmp_path, tree, monkeypatch):
    daemon = str(tree / "src/sc_core_daemon.py")
    proc = _proc(tmp_path, {pid: ["python3", daemon] for pid in (101, 102, 103, 104)})
    if not hasattr(launch.os, "getuid"):
        monkeypatch.setattr(launch.os, "getuid", lambda: proc.stat().st_uid, raising=False)
    (proc / "101/environ").write_bytes(b"HOME=/home/operator\0")
    (proc / "102/environ").write_bytes(b"SMOOTHCAST_TEST_CONTEXT=1\0")
    (proc / "103/environ").write_bytes(b"PYTEST_CURRENT_TEST=tests/test_headless_e2e.py::test_boot (call)\0")
    # Missing environment is unknown, not permission to ignore a real owner.
    assert sorted(launch.gui_instances(proc, all_installations=True)) == [101, 104]
    assert sorted(launch.gui_instances(proc, target=tree / "src/sc_core_daemon.py")) == [101, 104]


def test_only_positive_test_environment_marks_isolation():
    assert launch._test_runtime_environment({"SMOOTHCAST_TEST_CONTEXT": "1"})
    assert launch._test_runtime_environment({"PYTEST_CURRENT_TEST": "test_boot"})
    assert not launch._test_runtime_environment({"SMOOTHCAST_TEST_CONTEXT": "0"})
    assert not launch._test_runtime_environment({"PYTEST_CURRENT_TEST": ""})
    assert not launch._test_runtime_environment({"HOME": "/tmp/ordinary-user"})
