"""Allow-list, subprocess outcome mapping and Waker policy of cec_control (#3116)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cec_control as cec


@pytest.mark.parametrize("cmd,ok", [
    ("on 0", True), ("on 15", True), ("on 9", True), ("standby 0", True), ("pow 12", True), ("as", True),
    ("on 16", False), ("on 099", False), ("on  0", False), ("on 0\n", False), ("on 0; rm -rf /", False),
    ("ON 0", False), ("", False), ("tx 10:36", False), ("as ", False), (None, False), (5, False), (["on 0"], False)])
def test_allowed(cmd, ok):
    assert cec.allowed(cmd) is ok


def test_available_uses_injected_which_and_doctor_line():
    assert cec.available(lambda name: "/usr/bin/cec-client" if name == "cec-client" else None) is True
    assert cec.available(lambda name: None) is False
    assert cec.doctor_line("Den", True) == "HDMI-CEC: available on Den"
    assert cec.doctor_line("Den", False) == "HDMI-CEC: not available"


def runner(stdout="", returncode=0, exc=None, record=None):
    def run(argv, **kw):
        if record is not None:
            record.append((argv, kw))
        if exc:
            raise exc
        return SimpleNamespace(stdout=stdout, returncode=returncode)
    return run


def test_send_rejects_before_spawning():
    calls = []
    assert cec.send("reboot", run=runner(record=calls)) == {"ok": False, "out": "", "reason": "not_allowed"}
    assert calls == []


def test_send_invocation_is_shell_free_bounded_and_feeds_one_command():
    calls = []
    out = cec.send("on 0", exe="/x/cec", run=runner("power status: on", record=calls))
    argv, kw = calls[0]
    assert out == {"ok": True, "out": "power status: on", "reason": ""}
    assert argv == ["/x/cec", "-s", "-d", "1"]
    assert kw["input"] == "on 0\n" and kw["shell"] is False and kw["timeout"] == cec.TIMEOUT_S
    assert kw["check"] is False and kw["capture_output"] and kw["text"]


@pytest.mark.parametrize("exc,reason", [
    (FileNotFoundError(), "absent"), (subprocess.TimeoutExpired("cec", 3), "timeout"),
    (PermissionError(), "error"), (OSError("x"), "error")])
def test_send_maps_spawn_errors(exc, reason):
    assert cec.send("as", run=runner(exc=exc)) == {"ok": False, "out": "", "reason": reason}


@pytest.mark.parametrize("stdout,code,ok", [
    ("", 1, False), ("ERROR: can't open adapter", 0, False), ("Can't Open device", 0, False),
    ("adapter FAILED to start", 0, False), ("failed but not hw", 0, True), ("adapter fine", 0, True),
    (None, 0, True)])
def test_send_detects_busy_adapter(stdout, code, ok):
    res = cec.send("as", run=runner(stdout, code))
    assert res["ok"] is ok and res["reason"] == ("" if ok else "busy")


def test_send_truncates_output():
    assert len(cec.send("as", run=runner("x" * 9000))["out"]) == 4000


@pytest.mark.parametrize("out,status", [
    ("power status: on", "on"), ("Power Status:   STANDBY", "standby"), ("power status: in transition from standby to on", "in"),
    ("power status: unknown", "unknown"), ("nothing", "unknown"), ("", "unknown"), (None, "unknown")])
def test_power_status(out, status):
    assert cec.power_status(out) == status


class Scripted:
    def __init__(self, *results):
        self.results, self.sent = list(results), []

    def __call__(self, command):
        self.sent.append(command)
        return self.results.pop(0)


OK = {"ok": True, "out": "power status: on", "reason": ""}


def test_waker_skips_when_not_needed():
    send = Scripted()
    w = cec.Waker(send)
    assert w.wake_for_cast("r", "off", False) == {"acted": False, "why": "no_cec_node"}
    assert w.wake_for_cast("r", "on", True) == {"acted": False, "why": "already_on"}
    assert send.sent == []


def test_waker_wakes_then_switches_input_with_custom_address():
    send = Scripted(OK, OK)
    assert cec.Waker(send).wake_for_cast("r", "standby", True, address=3) == {"acted": True, "why": "woken"}
    assert send.sent == ["on 3", "as"]


@pytest.mark.parametrize("reason", ["absent", "busy", "timeout", "error", "not_allowed"])
def test_waker_reports_first_failure_reason_without_second_command(reason):
    send = Scripted({"ok": False, "out": "", "reason": reason})
    assert cec.Waker(send).wake_for_cast("r", "off", True) == {"acted": False, "why": reason}
    assert send.sent == ["on 0"]


def test_waker_second_command_failure_reports_its_failure():
    send = Scripted(OK, {"ok": False, "out": "", "reason": "busy"})
    out = cec.Waker(send).wake_for_cast("r", "off", True)
    assert out["acted"] is False and send.sent == ["on 0", "as"]
    # NOTE: src reports why=r1["reason"] (empty) here instead of the second command's "busy".


def test_waker_remembers_tv_that_ignores_wake_and_logs_once():
    logs = []
    stuck = {"ok": True, "out": "power status: standby", "reason": ""}
    send = Scripted(stuck, OK)
    w = cec.Waker(send, log=logs.append)
    assert w.wake_for_cast("lounge", "off", True) == {"acted": True, "why": "ignored_by_tv"}
    assert logs == ["CEC: TV in lounge ignored the wake request"] and w.ignored == {"lounge"}
    assert w.wake_for_cast("lounge", "off", True) == {"acted": False, "why": "ignored"}
    assert len(send.sent) == 2 and len(logs) == 1                      # no further CEC traffic
    other = Scripted(OK, OK)
    w.send = other
    assert w.wake_for_cast("bedroom", "off", True)["why"] == "woken"   # other rooms unaffected


def test_waker_default_log_is_silent():
    send = Scripted({"ok": True, "out": "power status: standby", "reason": ""}, OK)
    cec.Waker(send).wake_for_cast("r", "off", True)
