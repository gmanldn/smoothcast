"""Preflight planning decisions and destination safety for bootstrap_plan (#3116)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import bootstrap_plan as bp

ALL = {"ffmpeg", "gtk4", "adwaita", "gst"}


def facts(**kw):
    base = dict(python=(3, 12, 1), manager="linux-apt", have=ALL, venv_ok=True, imports_ok=True,
                online=True, dest="/home/u/smoothcast", dest_foreign=False)
    base.update(kw)
    return base


def ids(result):
    return [s["id"] for s in result["steps"]]


@pytest.mark.parametrize("version,ok", [(None, False), ((), False), ((3, 9, 18), False), ((3, 10), True),
                                        ((3, 10, 0), True), ((3, 13, 5), True), ((4, 0), True), ((2, 7), False)])
def test_python_ok(version, ok):
    assert bp.python_ok(version) is ok


@pytest.mark.parametrize("path,ok", [
    ("/home/u/app", True), ("/opt/smoothcast", True), ("C:\\Users\\u\\app", True), ("/usrlocal/x", True),
    ("", False), ("   ", False), (None, False), ("a\x00b", False),
    ("/", False), ("/usr", False), ("/usr/", False), ("/usr/lib/x", False), ("/bin", False), ("/etc/app", False),
    ("/System/Library", False), ("/System", False),
    ("C:\\Windows", False), ("C:\\Windows\\System32", False), ("c:\\windows\\x", False),
    ("C:\\Program Files", False), ("C:\\Program Files\\App", False),
    # #3241: drive root, and case/separator variants of system folders (Windows paths are case-insensitive)
    ("C:\\", False), ("c:\\", False), ("C:", False), ("C:/", False),
    ("C:\\WINDOWS", False), ("c:\\windows", False), ("c:/windows", False), ("c:/Program Files/App", False),
    ("C:\\Users", True), ("D:\\Media\\app", True)])
def test_safe_destination(path, ok):
    assert bp.safe_destination(path)[0] is ok


def test_safe_destination_messages_and_foreign_folder():
    assert bp.safe_destination("")[1] == "Choose an install folder."
    assert "system folder" in bp.safe_destination("/etc")[1]
    assert bp.safe_destination("/home/u/x", existing_foreign=True) == (
        False, "That folder already holds another application. Pick an empty folder.")
    assert bp.safe_destination("/home/u/x") == (True, "")


def test_everything_present_only_registers_and_is_ready():
    plan = bp.plan(facts())
    assert plan["ready"] and ids(plan) == ["register"] and plan["needs_admin"] is False
    assert plan["check_is_read_only"] is True and plan["blockers"] == []


def test_virgin_apt_machine_needs_everything_in_order_with_admin():
    plan = bp.plan(facts(python=None, have=set(), venv_ok=False, imports_ok=False))
    assert ids(plan) == ["python", "native", "venv", "deps", "register"]
    native = plan["steps"][1]
    assert native["missing"] == ["ffmpeg", "gtk4", "adwaita", "gst"] and native["action"].startswith("apt-get install python3")
    assert plan["needs_admin"] is True and plan["ready"] is True


def test_winget_never_needs_admin():
    plan = bp.plan(facts(python=(3, 8), manager="windows-winget", have=set()))
    assert [s["needs_admin"] for s in plan["steps"]] == [False] * len(plan["steps"]) and plan["needs_admin"] is False


@pytest.mark.parametrize("manager", ["linux-dnf", "linux-pacman", "macos-brew"])
def test_each_manager_names_itself_in_actions(manager):
    plan = bp.plan(facts(python=None, manager=manager, have=set()))
    assert plan["steps"][0]["action"].startswith(bp.NATIVE[manager][0]) and plan["needs_admin"] is True


def test_partial_native_packages_list_only_missing():
    plan = bp.plan(facts(have={"ffmpeg", "gst"}))
    assert plan["steps"][0]["missing"] == ["gtk4", "adwaita"]


@pytest.mark.parametrize("manager", [None, "", "nonsense"])
def test_no_package_manager_blocks_python_and_native_installs(manager):
    plan = bp.plan(facts(python=(3, 8), manager=manager, have={"ffmpeg"}))
    assert plan["ready"] is False and ids(plan) == ["register"]
    assert plan["blockers"] == ["No supported package manager found to install Python 3.10 or newer.",
                                "Missing: gtk4, adwaita, gst. No package manager to install them."]


def test_venv_and_deps_rules():
    assert ids(bp.plan(facts(venv_ok=False))) == ["venv", "deps", "register"]       # new venv needs deps
    assert ids(bp.plan(facts(imports_ok=False))) == ["deps", "register"]
    assert ids(bp.plan(facts(have=None))) [0] == "native"                           # have may be absent


def test_offline_blocks_only_when_a_step_needs_network():
    assert bp.plan(facts(online=False, venv_ok=True))["ready"] is True              # nothing to download
    offline = bp.plan(facts(online=False, imports_ok=False))
    assert offline["ready"] is False and offline["blockers"] == ["No network connection. Connect, then run setup again."]
    assert bp.plan(facts(online=None, imports_ok=False))["ready"] is True           # unknown is not offline


def test_unsafe_or_foreign_destination_blocks_but_steps_still_listed():
    plan = bp.plan(facts(dest="/usr/local", imports_ok=False))
    assert plan["ready"] is False and "system folder" in plan["blockers"][0] and "deps" in ids(plan)
    foreign = bp.plan(facts(dest_foreign=True))
    assert foreign["ready"] is False and "another application" in foreign["blockers"][0]
    assert bp.plan({})["ready"] is False                                              # empty facts: no dest


def test_blockers_accumulate_in_a_stable_order():
    plan = bp.plan(facts(dest="", python=None, manager=None, have=set(), online=False))
    assert [b.split(".")[0].split(":")[0] for b in plan["blockers"]] == [
        "Choose an install folder", "No supported package manager found to install Python 3", "Missing"]
