"""Cross-machine integration lease and resource back-off (#2313). Local git only, no network."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def clones(tmp_path, monkeypatch):
    """Two machines (clones) that share one bare origin."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    machines = []
    for name in ("a", "b"):
        work = tmp_path / name
        _git(tmp_path, "clone", "-q", str(origin), str(work))
        machines.append(work)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    return machines


def test_only_one_machine_holds_the_lease_until_it_expires(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    assert not q.lease_acquire("host-b:2", now=1050, ttl=120)       # still held by a
    assert q.lease_acquire("host-b:2", now=1200, ttl=120)           # a went silent: expired
    monkeypatch.chdir(a)
    assert not q.lease_acquire("host-a:1", now=1210, ttl=120)       # b now holds it


def test_holder_renews_and_release_hands_over_immediately(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    assert q.lease_acquire("host-a:1", now=1060, ttl=120)           # renewal by the holder
    q.lease_release("host-a:1", now=1061)
    monkeypatch.chdir(b)
    assert q.lease_acquire("host-b:2", now=1062, ttl=120)           # no waiting for expiry


def test_release_by_a_non_holder_changes_nothing(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    q.lease_release("host-b:2", now=1001)
    assert not q.lease_acquire("host-b:2", now=1002, ttl=120)


def test_a_racing_machine_loses_the_compare_and_swap(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000, ttl=120)
    monkeypatch.chdir(b)
    stale_sha, stale = q.lease_read()
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1050, ttl=120)           # moves the ref on
    monkeypatch.chdir(b)
    monkeypatch.setattr(q, "lease_read", lambda: (stale_sha, {"holder": "x", "expires": 0}))
    assert not q.lease_acquire("host-b:2", now=1060, ttl=120)       # lease-fenced push refused


def test_pressure_skips_on_low_memory_high_load_or_disk(tmp_path):
    ok_mem = tmp_path / "ok"
    ok_mem.write_text("MemAvailable:    4096000 kB\n")
    low_mem = tmp_path / "low"
    low_mem.write_text("MemAvailable:     100000 kB\n")
    calm, busy = (lambda: (0.1, 0, 0)), (lambda: (50.0, 0, 0))
    big, small = (lambda p: type("U", (), {"free": 10 * 1024**3})), (lambda p: type("U", (), {"free": 10 * 1024**2}))
    assert q.pressure(str(ok_mem), calm, big) == ""
    assert "memory" in q.pressure(str(low_mem), calm, big)
    assert "CPU" in q.pressure(str(ok_mem), busy, big)
    assert "disk" in q.pressure(str(ok_mem), calm, small)
    assert q.pressure(str(tmp_path / "missing"), calm, big) == ""  # no probe, no false alarm

@pytest.mark.parametrize("loss_at, expected_pushes", [(1, 0), (2, 0), (3, 1)])
def test_integration_fences_each_mutation(monkeypatch, loss_at, expected_pushes):
    base, head, candidate = "a" * 40, "b" * 40, "c" * 40
    branch = "sc/issue-42-work"
    current = [head]
    calls, pushes, merges = [], [], []

    def renew(holder):
        calls.append(holder)
        return len(calls) != loss_at

    def git(*args):
        if args[0] == "push":
            pushes.append(args)
            current[0] = candidate
        return head if args[0] == "rev-parse" else ""

    monkeypatch.setattr(q, "lease_acquire", renew)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": branch, "headRefOid": current[0]})
    monkeypatch.setattr(q, "refresh", lambda: base)
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "gh", lambda *args: merges.append(args))
    with pytest.raises(q.LeaseLost):
        q.integrate(42, True, "host-a:1")
    assert len(pushes) == expected_pushes
    assert not merges
    assert calls == ["host-a:1"] * loss_at


def test_dry_run_never_acquires_lease(monkeypatch):
    head = "b" * 40
    monkeypatch.setattr(q, "lease_acquire", lambda h: pytest.fail("dry run acquired lease"))
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-42-work", "headRefOid": head})
    monkeypatch.setattr(q, "refresh", lambda: "a" * 40)
    monkeypatch.setattr(q, "git", lambda *args: head)
    monkeypatch.setattr(q, "prepare", lambda *args: "c" * 40)
    assert q.integrate(42, False)


def test_sweep_stops_on_lost_lease(monkeypatch):
    monkeypatch.setattr(q, "gh", lambda *args: '[{"number": 1}, {"number": 2}]')
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []
    def integrate(number, apply, holder):
        seen.append(number)
        raise q.LeaseLost("lost")
    monkeypatch.setattr(q, "integrate", integrate)
    with pytest.raises(q.LeaseLost):
        q.sweep(True, 20, "host")
    assert seen == [1]


def test_sweep_rechecks_pressure_between_prs(monkeypatch):
    monkeypatch.setattr(q, "gh", lambda *args: '[{"number": 1}, {"number": 2}]')
    reasons = iter(("", "CPU load is high"))
    monkeypatch.setattr(q, "pressure", lambda: next(reasons))
    seen = []
    monkeypatch.setattr(q, "integrate", lambda number, apply, holder: seen.append(number) or True)
    assert q.sweep(True, 20, "host")
    assert seen == [1]


def test_pressure_without_getloadavg_is_portable(monkeypatch, tmp_path):
    monkeypatch.delattr(q.os, "getloadavg", raising=False)
    assert q.pressure(str(tmp_path / "missing"), disk=lambda p: type("U", (), {"free": 10 * 1024**3})) == ""

@pytest.mark.parametrize("rows,expected", [
    ([{"name": "lint", "bucket": "fail"}, {"name": "tests", "bucket": "pass"}], ["lint"]),
    ([{"name": "tests", "bucket": "cancel"}], ["tests"]),
    ([{"name": "lint", "bucket": "fail"}, {"name": "tests", "bucket": "pending"}], []),
    ([{"name": "lint", "bucket": "fail"}, {"name": "unknown", "bucket": "other"}], []),
    ([{"name": "tests", "bucket": "pass"}], []),
    ([{"name": "tests", "bucket": "skipping"}], []),
    ([{"bucket": "fail"}], []),
    ([], []),
])
def test_terminal_required_check_classification(rows, expected):
    assert q.terminal_check_failures(rows) == expected


@pytest.mark.parametrize("changed,returncode,stderr,expected", [
    (False, 0, "", ["lint"]),
    (False, 1, "", ["lint"]),
    (True, 0, "", []),
    (False, 8, "", []),
    (False, 1, "API error", []),
])
def test_required_check_observation_fences_candidate(monkeypatch, changed, returncode, stderr, expected):
    candidate = "a" * 40
    heads = iter((candidate, "b" * 40 if changed else candidate))
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefOid": next(heads)})
    def run(args, **kwargs):
        assert "--required" in args and "--json" in args
        return subprocess.CompletedProcess(args, returncode,
                                           '[{"name":"lint","bucket":"fail"}]', stderr)
    monkeypatch.setattr(q.subprocess, "run", run)
    assert q.required_check_failures(42, candidate) == expected


@pytest.mark.parametrize("failed,expected", [(["lint"], [1, 2]), ([], [1])])
def test_sweep_continues_after_terminal_failure_not_pending(monkeypatch, failed, expected, capsys):
    base, candidate = "a" * 40, "b" * 40
    branch = "sc/issue-42-work"
    seen = []
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "lease_acquire", lambda holder: True)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": branch, "headRefOid": candidate})
    monkeypatch.setattr(q, "refresh", lambda: base)
    monkeypatch.setattr(q, "git", lambda *args: candidate)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "ancestor", lambda *args: False)
    monkeypatch.setattr(q, "required_check_failures", lambda *args: failed)
    def gh(*args):
        if args[:2] == ("pr", "list"):
            return '[{"number": 1}, {"number": 2}]'
        assert args[:2] == ("pr", "merge")
        seen.append(int(args[2]))
        raise q.Refused("merge denied")
    monkeypatch.setattr(q, "gh", gh)
    assert q.sweep(True, 20, "host")
    assert seen == expected
    assert ("terminal required checks failed" if failed else "waiting for merge eligibility") in capsys.readouterr().out


def test_confirmed_stale_base_is_retried_in_same_sweep(monkeypatch):
    seen = []
    monkeypatch.setattr(q, "pressure", lambda: "")

    def integrate(number, apply, holder):
        seen.append((number, apply, holder))
        if len(seen) < 3:
            raise q.StaleBase("develop advanced")
        return True

    monkeypatch.setattr(q, "integrate", integrate)
    assert q.integrate_with_retry(42, True, "host")
    assert seen == [(42, True, "host")] * 3


@pytest.mark.parametrize("error", [q.Refused, q.LeaseLost])
def test_uncertain_head_or_lease_is_not_retried(monkeypatch, error):
    seen = []

    def integrate(*args):
        seen.append(args)
        raise error("preserve branch")

    monkeypatch.setattr(q, "integrate", integrate)
    with pytest.raises(error):
        q.integrate_with_retry(42, True, "host")
    assert len(seen) == 1


def test_stale_base_retry_is_bounded(monkeypatch):
    seen = []
    monkeypatch.setattr(q, "pressure", lambda: "")

    def integrate(*args):
        seen.append(args)
        raise q.StaleBase("develop advanced")

    monkeypatch.setattr(q, "integrate", integrate)
    with pytest.raises(q.StaleBase):
        q.integrate_with_retry(42, True, "host")
    assert len(seen) == 3


def test_forty_fresh_lease_guards_need_no_additional_remote_write(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000)
    original, data = q.lease_read()
    assert data["expires"] == 1120
    for _ in range(40):
        assert q.lease_acquire("host-a:1", now=1010)
    assert q.lease_read()[0] == original
    monkeypatch.chdir(b)
    assert not q.lease_acquire("host-b:2", now=1010)
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1031)
    renewed, data = q.lease_read()
    assert renewed != original
    assert data["expires"] == 1151


def test_reuse_requires_fresh_remote_read(monkeypatch):
    reads = iter([("a" * 40, {"holder": "host", "expires": 1120}),
                  ("b" * 40, {"holder": "other", "expires": 1120})])
    monkeypatch.setattr(q, "lease_read", lambda: next(reads))
    monkeypatch.setattr(q, "_lease_commit", lambda *args: pytest.fail("unneeded lease write"))
    assert q.lease_acquire("host", now=1000)
    assert not q.lease_acquire("host", now=1001)


def test_holder_identity_is_unique_even_with_same_host_and_pid():
    assert q.holder_name() != q.holder_name()
