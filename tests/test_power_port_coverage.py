"""Backend selection and failure handling for the sleep-inhibit port (#703)."""
from __future__ import annotations

import pytest

import power_port as pp
import sleep_inhibit


class Proc:
    def __init__(self, fail=False):
        self.terminated, self.fail = 0, fail

    def terminate(self):
        self.terminated += 1
        if self.fail:
            raise RuntimeError("already gone")


@pytest.mark.parametrize("platform, kwargs, cls", [
    ("linux", dict(spawn=Proc), pp.SystemdInhibit), ("linux2", dict(spawn=Proc), pp.SystemdInhibit),
    ("darwin", dict(spawn=Proc), pp.Caffeinate),
    ("win32", dict(set_state=lambda v: 1), pp.WindowsExecutionState),
    ("cygwin", dict(set_state=lambda v: 1), sleep_inhibit.NoopBackend),
    ("linux", dict(set_state=lambda v: 1), sleep_inhibit.NoopBackend),
    ("darwin", dict(set_state=lambda v: 1), sleep_inhibit.NoopBackend),
    ("win32", dict(spawn=Proc), sleep_inhibit.NoopBackend),
    ("freebsd", dict(spawn=Proc, set_state=lambda v: 1), sleep_inhibit.NoopBackend),
    ("linux", {}, sleep_inhibit.NoopBackend),
])
def test_choose(platform, kwargs, cls):
    assert type(pp.choose(platform, **kwargs)) is cls


def test_systemd_command_line_and_why_forwarded():
    calls = []
    backend = pp.SystemdInhibit(lambda argv: calls.append(argv) or Proc())
    token = backend.acquire("casting")
    assert isinstance(token, Proc)
    argv = calls[0]
    assert argv[0] == "systemd-inhibit" and "--why=casting" in argv and "--mode=delay" in argv
    assert argv[-2:] == ["sleep", "infinity"]


@pytest.mark.parametrize("cls", [pp.SystemdInhibit, pp.Caffeinate])
def test_spawn_oserror_means_nothing_held(cls):
    def boom(argv):
        raise FileNotFoundError("no helper")
    backend = cls(boom)
    assert backend.acquire("x") is None
    backend.release(None)  # releasing nothing is a no-op


@pytest.mark.parametrize("cls", [pp.SystemdInhibit, pp.Caffeinate])
def test_release_terminates_once_and_swallows_errors(cls):
    ok, bad = Proc(), Proc(fail=True)
    backend = cls(lambda argv: ok)
    backend.release(ok)
    assert ok.terminated == 1
    backend.release(bad)  # must not raise
    assert bad.terminated == 1


def test_caffeinate_argv():
    calls = []
    pp.Caffeinate(lambda argv: calls.append(argv) or Proc()).acquire("x")
    assert calls == [["caffeinate", "-i"]]


def test_windows_state_flags_and_failed_acquire():
    states = []
    backend = pp.WindowsExecutionState(lambda v: states.append(v) or 1)
    token = backend.acquire("x")
    assert token is True and states == [pp.ES_CONTINUOUS | pp.ES_SYSTEM_REQUIRED]
    backend.release(token)
    assert states[-1] == pp.ES_CONTINUOUS
    backend.release(None)
    assert len(states) == 2
    refused = pp.WindowsExecutionState(lambda v: 0)
    assert refused.acquire("x") is None


def test_fake_records_why_and_tokens_and_works_with_inhibitor():
    fake = pp.Fake()
    t = fake.acquire("a")
    fake.release(t)
    assert fake.held == ["a"] and fake.released == [t]
