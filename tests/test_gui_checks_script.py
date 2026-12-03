"""The opt-in GUI behaviour harness (scripts/gui_checks.py): pure parts only.

The real GTK run needs Xvfb and is never started by pytest; here we pin its
protocol, scenario registry and safety refusals without importing GTK.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gui_checks


def test_parse_checks_reads_only_well_formed_check_lines():
    output = "noise\nCHECK|first-run|config has no device|PASS|''\nCHECK|first-run|x|FAIL|a|b detail\n" \
             "CHECK|bad|y|MAYBE|z\nCHECK|short\nSELFTEST OK\n"
    assert gui_checks.parse_checks(output) == [
        ("first-run", "config has no device", True, "''"),
        ("first-run", "x", False, "a|b detail"),
    ]
    assert gui_checks.parse_checks("") == []


def test_every_parent_scenario_exists_in_the_child_and_vice_versa():
    tree = ast.parse((ROOT / "scripts" / "gui_checks_child.py").read_text(encoding="utf-8"))
    child = next(n for n in tree.body if isinstance(n, ast.Assign)
                 and any(getattr(t, "id", "") == "SCENARIOS" for t in n.targets))
    child_names = {k.value for k in child.value.keys}
    assert child_names == set(gui_checks.SCENARIOS)
    functions = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for value in child.value.values:
        assert value.id in functions


def test_the_harness_refuses_to_run_inside_pytest():
    assert os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1"
    assert gui_checks.main([]) == 2


def test_unknown_scenarios_are_rejected_before_anything_starts(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(gui_checks.sys, "platform", "linux")      # the harness is Linux-only; pin it for every OS
    monkeypatch.setattr(gui_checks.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(gui_checks, "run_scenario", lambda name: (_ for _ in ()).throw(AssertionError("started")))
    assert gui_checks.main(["no-such-scenario"]) == 2


def test_missing_xvfb_is_a_safe_skip_not_a_fallback_to_the_desktop(monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(gui_checks.sys, "platform", "linux")
    monkeypatch.setattr(gui_checks.shutil, "which", lambda name: None)
    monkeypatch.setattr(gui_checks, "run_scenario", lambda name: (_ for _ in ()).throw(AssertionError("started")))
    assert gui_checks.main([]) == 2
    assert "never use your desktop DISPLAY" in capsys.readouterr().err


def test_child_refuses_without_the_isolated_session_and_patches_the_browser():
    child = (ROOT / "scripts" / "gui_checks_child.py").read_text(encoding="utf-8")
    assert "CheckApp(selftest=True)" in child                # the app itself enforces isolation
    assert "launch_default_for_uri = staticmethod(" in child        # no real browser is ever launched
    result = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "gui_checks_child.py"), "first-run"],
                            cwd=ROOT, capture_output=True, text=True, timeout=300,  # hang guard only; GTK import is slow under host load (#3045)
                            env={"PATH": os.environ.get("PATH", ""), "HOME": str(ROOT)})
    assert result.returncode != 0 and "CHECK|" not in result.stdout


def test_the_harness_declines_politely_on_other_platforms(monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    for platform in ("darwin", "win32"):
        monkeypatch.setattr(gui_checks.sys, "platform", platform)
        assert gui_checks.main([]) == 2
        assert "Linux/Xvfb" in capsys.readouterr().err


def test_journey_wire_checks_accept_seek_as_message_or_restart():
    import gui_checks
    call = lambda t: ("ns", {"type": t})  # noqa: E731
    assert gui_checks.journey_wire_checks([call(t) for t in ("LOAD", "PAUSE", "SEEK", "STOP")])[0][2]
    # A transcode seek is a fresh LOAD at the new offset.
    assert gui_checks.journey_wire_checks(
        [call(t) for t in ("PING", "LOAD", "PAUSE", "LOAD", "PAUSE", "STOP")])[0][2]
    assert not gui_checks.journey_wire_checks([call(t) for t in ("LOAD", "PAUSE", "STOP")])[0][2]
    assert not gui_checks.journey_wire_checks([call("LOAD"), call("PAUSE")])[0][2]
    assert not gui_checks.journey_wire_checks([])[0][2]


def test_demo_target_survives_config_normalisation(tmp_path, monkeypatch):
    import json
    import pytest
    import demo_mode
    cfg = tmp_path / "cast-control"
    cfg.mkdir()
    (cfg / "config.json").write_text(json.dumps(
        {"cast_targets": [{"name": "SmoothCast Demo TV", "host": "127.0.0.1", "port": 4321}]}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(demo_mode.TARGET_ENV, "")  # registered, so the cache never leaks
    assert demo_mode.demo_target() == ("127.0.0.1", 4321, "SmoothCast Demo TV")
    (cfg / "config.json").write_text(json.dumps({"cast_targets": []}))  # the app rewrites it
    assert demo_mode.demo_target() == ("127.0.0.1", 4321, "SmoothCast Demo TV")
    monkeypatch.setenv(demo_mode.TARGET_ENV, "10.0.0.5\n8009\nLAN TV")
    with pytest.raises(demo_mode.DemoModeError):
        demo_mode.demo_target()


def _child_function_source(name: str) -> str:
    tree = ast.parse((ROOT / "scripts" / "gui_checks_child.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.unparse(node)
    raise AssertionError(f"{name} not found")


def test_child_deadline_watchdog_hard_exits_without_its_runner():
    """A child whose runner was killed must not idle forever under systemd (#2336)."""
    program = ("import os, threading, time\n" + _child_function_source("start_deadline_watchdog")
               + "\nassert start_deadline_watchdog({}) is None"
               + "\nassert start_deadline_watchdog({'SMOOTHCAST_GUI_CHECK_DEADLINE': 'junk'}) is None"
               + "\nstart_deadline_watchdog({'SMOOTHCAST_GUI_CHECK_DEADLINE': '0.2'})\ntime.sleep(30)\n")
    result = subprocess.run([sys.executable, "-I", "-c", program], timeout=15, capture_output=True, text=True)
    assert result.returncode == 124, result.stderr


def test_child_always_quits_even_when_reporting_to_a_dead_runner_fails():
    source = _child_function_source("_selftest_quit")
    tree = ast.parse(source)
    tries = [node for node in ast.walk(tree) if isinstance(node, ast.Try)]
    assert any("self.quit()" in ast.unparse(stmt) for node in tries for stmt in node.finalbody)
    assert "SMOOTHCAST_GUI_CHECK_DEADLINE" in _child_function_source("start_deadline_watchdog")
    assert gui_checks.CHILD_DEADLINE_ENV == "SMOOTHCAST_GUI_CHECK_DEADLINE"


def test_runner_kills_the_whole_child_session_on_any_exit():
    process = subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60"], start_new_session=True)
    gui_checks._kill_group_if_running(process)
    assert process.poll() is not None
    # SIGKILLed members linger as zombies until init reaps them; poll for the group to vanish (#3045).
    deadline = time.monotonic() + 30
    while True:
        try:
            os.killpg(process.pid, 0)
            group_alive = True
        except ProcessLookupError:
            group_alive = False
        if not group_alive or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert not group_alive
    gui_checks._kill_group_if_running(process)  # already gone: harmless


def test_a_crashing_scenario_is_reported_and_the_rest_still_run(monkeypatch, capsys):
    """A setup error in one scenario must fail that scenario, not abort the whole run (#1987)."""
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(gui_checks.sys, "platform", "linux")
    monkeypatch.setattr(gui_checks.shutil, "which", lambda name: "/usr/bin/" + name)
    ran = []

    def fake(name):
        ran.append(name)
        if name == "accent":
            raise OSError("no space left")
        return 0, [(name, "ok", True, "")]

    monkeypatch.setattr(gui_checks, "run_scenario", fake)
    assert gui_checks.main(["accent", "density"]) == 1
    out = capsys.readouterr()
    assert ran == ["accent", "density"]
    assert "runner error: OSError: no space left" in out.err
    assert "[accent] FAILED" in out.out and "[density] ok" in out.out
    assert "GUI checks FAILED" in out.out


def test_a_scenario_with_no_checks_or_a_bad_exit_code_fails(monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(gui_checks.sys, "platform", "linux")
    monkeypatch.setattr(gui_checks.shutil, "which", lambda name: "/usr/bin/" + name)
    for result in ((0, []), (124, [("a", "x", True, "")]), (-9, [("a", "x", True, "")])):
        monkeypatch.setattr(gui_checks, "run_scenario", lambda name, result=result: result)
        assert gui_checks.main(["accent"]) == 1
    capsys.readouterr()


def test_subtitle_smoke_checks_pass_headless(tmp_path):
    results = gui_checks.subtitle_smoke_checks(tmp_path)
    assert len(results) == 2
    assert all(ok for _scenario, _name, ok, _detail in results), results


def test_upload_recovery_smoke_checks_pass_headless(tmp_path):
    results = gui_checks.upload_recovery_smoke_checks(tmp_path)
    assert len(results) == 2
    assert all(ok for _scenario, _name, ok, _detail in results), results


def test_queue_smoke_checks_pass_headless(tmp_path):
    results = gui_checks.queue_smoke_checks(tmp_path)
    assert len(results) == 4 and all(ok for _, _, ok, _ in results), results


def test_queue_smoke_checks_fail_when_reorder_breaks(tmp_path, monkeypatch):
    import queue_component
    monkeypatch.setattr(queue_component.QueueComponent, "move", lambda self, i, p, s: s)
    results = gui_checks.queue_smoke_checks(tmp_path)
    assert not all(ok for _, _, ok, _ in results)


def test_failed_receiver_smoke_checks_pass_headless(tmp_path):
    results = gui_checks.failed_receiver_smoke_checks(tmp_path)
    assert len(results) == 3
    assert all(ok for _scenario, _name, ok, _detail in results), results


def test_failed_receiver_smoke_checks_fail_when_the_receiver_accepts(tmp_path, monkeypatch):
    from fakecast.receiver import FakeCastReceiver
    monkeypatch.setattr(FakeCastReceiver, "error_command", lambda self, command, message: None)
    results = gui_checks.failed_receiver_smoke_checks(tmp_path)
    assert not results[0][2], results  # an accepted LOAD is never reported as a refusal


def test_headless_scenarios_run_from_the_cli_without_xvfb(monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(gui_checks.shutil, "which", lambda name: None)  # no Xvfb at all
    assert gui_checks.main(["subtitle-smoke", "upload-recovery-smoke", "failed-receiver-smoke"]) == 0
    out = capsys.readouterr().out
    assert "[subtitle-smoke] ok (2 checks)" in out
    assert "[upload-recovery-smoke] ok (2 checks)" in out
    assert "[failed-receiver-smoke] ok (3 checks)" in out
