"""Cross-machine integration lease and resource back-off (#2313). Local git only, no network."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


@pytest.fixture(autouse=True)
def looked(monkeypatch):
    """Rows each pending admission hands to the advisory lookahead.

    The lookahead (tests/test_integration_wait_preflight.py) runs real Git plumbing
    and keeps module-level caches, so leaving it live made these sweep cases depend
    on each other's leftovers and on stubs it was never written for (#5524).
    """
    rows = []
    monkeypatch.setattr(q, "preflight_waiting", lambda waiting: rows.append(list(waiting)))
    return rows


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


def _reset_pressure():
    """Forget any stand-down left behind by another test."""
    q._pressure_since[0] = None
    q._clear_since[0] = None


def test_pressure_skips_on_low_memory_high_load_or_disk(tmp_path):
    ok_mem = tmp_path / "ok"
    ok_mem.write_text("MemAvailable:    4096000 kB\n")
    low_mem = tmp_path / "low"
    low_mem.write_text("MemAvailable:     100000 kB\n")
    calm, busy = (lambda: (0.1, 0, 0)), (lambda: (50.0, 0, 0))
    big, small = (lambda p: type("U", (), {"free": 10 * 1024**3})), (lambda p: type("U", (), {"free": 10 * 1024**2}))
    _reset_pressure()
    assert q.pressure(str(ok_mem), calm, big) == ""
    assert "memory" in q.pressure(str(low_mem), calm, big)
    assert "CPU" in q.pressure(str(ok_mem), busy, big)
    assert "disk" in q.pressure(str(ok_mem), calm, small)
    assert q.pressure(str(tmp_path / "missing"), calm, big) == ""  # no probe, no false alarm

def _gates(tmp_path):
    mem = tmp_path / "mem"
    mem.write_text("MemAvailable:    4096000 kB\n")
    def big(_path):
        return type("U", (), {"free": 10 * 1024**3})
    return str(mem), big


def test_cpu_gate_opens_after_the_starvation_cap_and_logs_it(tmp_path, capsys):
    mem, big = _gates(tmp_path)
    busy, now = (lambda: (40.0, 0, 0)), [1000.0]
    _reset_pressure()
    assert "CPU" in q.pressure(mem, busy, big, clock=lambda: now[0])
    now[0] += q.CPU_STARVATION_CAP - 1
    assert "CPU" in q.pressure(mem, busy, big, clock=lambda: now[0])
    now[0] += 1
    assert q.pressure(mem, busy, big, clock=lambda: now[0]) == ""
    assert "starvation cap reached: proceeding despite CPU load is high" in capsys.readouterr().out


def test_stand_down_tuning_is_pinned_so_a_merge_cannot_quietly_undo_it():
    """Regression: the conflict resolution merged for #5566 put the general cap back
    to 600 s, silently undoing #5535, and nothing failed. These are deliberate
    queue-latency limits; loosening one must be a deliberate, reviewed edit here."""
    assert q.PRESSURE_STARVATION_CAP <= 120, "#5535: a memory stand-down holds the queue two minutes at most"
    assert q.CPU_STARVATION_CAP <= 60, "#5551: CPU load alone holds the queue one minute at most"
    assert q.CPU_STARVATION_CAP <= q.PRESSURE_STARVATION_CAP
    assert q.MAX_LOAD_PER_CPU >= 3.0, "#5535: a few agents running tests is not a reason to stand down"
    # Re-arming needs calm that lasts, but not longer than the shortest cap it guards.
    assert 0 < q.PRESSURE_CLEAR_GRACE <= q.PRESSURE_STARVATION_CAP


def test_low_memory_holds_the_queue_for_two_minutes_not_ten(tmp_path, capsys):
    low = tmp_path / "low"
    low.write_text("MemAvailable:     100000 kB\n")
    _, big = _gates(tmp_path)
    calm, now = (lambda: (0.1, 0, 0)), [1000.0]
    _reset_pressure()
    assert "memory" in q.pressure(str(low), calm, big, clock=lambda: now[0])
    now[0] += 119
    assert "memory" in q.pressure(str(low), calm, big, clock=lambda: now[0])
    now[0] += 1
    assert q.pressure(str(low), calm, big, clock=lambda: now[0]) == "", "open after 120 s, not 600"
    assert "starvation cap reached: proceeding despite memory" in capsys.readouterr().out


def test_cpu_load_alone_delays_the_queue_for_a_minute_not_ten(tmp_path):
    """A permanently loaded host cost ten minutes at every service restart (#5551)."""
    assert q.CPU_STARVATION_CAP <= 60 < q.PRESSURE_STARVATION_CAP
    low = tmp_path / "low"
    low.write_text("MemAvailable:     100000 kB\n")
    _, big = _gates(tmp_path)
    busy, now = (lambda: (40.0, 0, 0)), [1000.0]
    _reset_pressure()
    assert "memory" in q.pressure(str(low), busy, big, clock=lambda: now[0])
    now[0] += q.CPU_STARVATION_CAP + 1
    # Low memory is reported first and keeps the long cap, loaded CPU or not.
    assert "memory" in q.pressure(str(low), busy, big, clock=lambda: now[0])


def test_memory_gate_opens_after_the_same_starvation_cap(tmp_path, capsys):
    low = tmp_path / "low"
    low.write_text("MemAvailable:     100000 kB\n")
    _, big = _gates(tmp_path)
    calm, now = (lambda: (0.1, 0, 0)), [1000.0]
    _reset_pressure()
    assert "memory" in q.pressure(str(low), calm, big, clock=lambda: now[0])
    now[0] += q.PRESSURE_STARVATION_CAP
    assert q.pressure(str(low), calm, big, clock=lambda: now[0]) == ""
    assert "starvation cap reached: proceeding despite memory available below 768 MiB" in capsys.readouterr().out


def test_oscillating_load_cannot_re_arm_the_cap(tmp_path, capsys):
    """A host whose load crosses the threshold must not hold the queue down forever."""
    mem, big = _gates(tmp_path)
    busy, calm = (lambda: (40.0, 0, 0)), (lambda: (0.1, 0, 0))
    now = [1000.0]
    _reset_pressure()
    assert "CPU" in q.pressure(mem, busy, big, clock=lambda: now[0])
    now[0] += q.CPU_STARVATION_CAP / 2
    assert q.pressure(mem, calm, big, clock=lambda: now[0]) == ""      # a calm sample still works
    now[0] += 2
    assert "CPU" in q.pressure(mem, busy, big, clock=lambda: now[0])   # but does not re-arm the cap
    now[0] += q.CPU_STARVATION_CAP / 2 - 2
    # Measured from the first busy sample, not from the calm one in between.
    assert q.pressure(mem, busy, big, clock=lambda: now[0]) == ""
    assert "starvation cap reached" in capsys.readouterr().out


def test_starvation_cap_opens_memory_but_never_disk(tmp_path):
    low = tmp_path / "low"
    low.write_text("MemAvailable:     100000 kB\n")
    mem, big = _gates(tmp_path)
    def small(_path):
        return type("U", (), {"free": 10 * 1024**2})

    def busy():
        return (40.0, 0, 0)
    _reset_pressure()
    q._pressure_since[0] = 0.0  # starved for ages, so the cap has already opened
    assert q.pressure(str(low), busy, big, clock=lambda: 10**6) == ""    # memory releases the queue
    assert "disk" in q.pressure(mem, busy, small, clock=lambda: 10**6)   # disk still holds it


def test_cap_stays_open_while_work_is_queued_and_rearms_after_sustained_calm(tmp_path, monkeypatch):
    mem, big = _gates(tmp_path)

    def busy():
        return (40.0, 0, 0)

    def calm():
        return (0.1, 0, 0)

    now = [1000.0]
    _reset_pressure()
    q._pressure_since[0] = 0.0
    assert q.pressure(mem, calm, big, clock=lambda: now[0]) == ""
    assert q._pressure_since[0] == 0.0  # one calm sample is not enough to re-arm
    now[0] += q.PRESSURE_CLEAR_GRACE
    assert q.pressure(mem, calm, big, clock=lambda: now[0]) == ""
    assert q._pressure_since[0] is None  # calm that lasts does re-arm
    real = q.pressure
    q._pressure_since[0] = 0.0
    monkeypatch.setattr(q, "gh", lambda *a: '[{"number": 1}, {"number": 2}]')
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []
    monkeypatch.setattr(q, "integrate", lambda n, a, h: seen.append(n) or True)
    q.sweep(True, 20, "host")
    assert seen == [1, 2] and q._pressure_since[0] == 0.0  # backlog does not re-arm the timer
    assert real(mem, busy, big, clock=lambda: 10**6) == ""  # still open for the next ticket
    monkeypatch.setattr(q, "gh", lambda *a: "[]")
    q.sweep(True, 20, "host")
    # #5530: an empty queue does not re-arm either; on a host that stays loaded
    # the next burst of tickets must not wait out the whole cap again.
    assert q._pressure_since[0] == 0.0
    assert real(mem, busy, big, clock=lambda: 10**6 + 1) == ""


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
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: "pass")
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
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: "a" * 40)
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


def test_persistent_coordinator_fences_changed_helpers_before_prepare(monkeypatch):
    loaded, base, head = "a" * 40, "b" * 40, "c" * 40
    monkeypatch.setenv("SC_INTEGRATION_SERVICE_REFRESH", "1")
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "inspect", lambda number: {
        "headRefName": "sc/issue-4744-test", "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "ancestor", lambda a, b: (a, b) == (loaded, base))
    commands = []

    def git(*args):
        commands.append(args)
        if args == ("rev-parse", "HEAD"):
            return loaded
        assert args == ("diff", "--name-only", loaded, base, "--", *q.RUNTIME_HELPERS)
        return "scripts/ci/ship_patch.py"

    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "prepare", lambda *args: pytest.fail("stale allocator executed"))
    with pytest.raises(q.RuntimeReload, match="restart before allocation"):
        q.integrate(4744, True, "holder")
    assert len(commands) == 2


def test_runtime_fence_allows_unchanged_helpers_but_refuses_divergent_base(monkeypatch):
    loaded, base = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "git", lambda *args: loaded if args == ("rev-parse", "HEAD") else "")
    monkeypatch.setattr(q, "ancestor", lambda *args: True)
    q.require_current_runtime(base)
    monkeypatch.setattr(q, "ancestor", lambda *args: False)
    with pytest.raises(q.RuntimeReload, match="no longer descends"):
        q.require_current_runtime(base)


def test_runtime_reload_stops_sweep_before_younger_tickets(monkeypatch):
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []

    def integrate(number, apply, holder):
        seen.append(number)
        raise q.RuntimeReload("refresh required")

    monkeypatch.setattr(q, "integrate", integrate)
    with pytest.raises(q.RuntimeReload):
        q.sweep(True, 20, "holder", rows=[1, 2])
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
def test_sweep_continues_after_terminal_failure_not_pending(monkeypatch, failed, expected, capsys, looked):
    base, candidate = "a" * 40, "b" * 40
    branch = "sc/issue-42-work"
    seen = []
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "lease_acquire", lambda holder: True)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": branch, "headRefOid": candidate})
    monkeypatch.setattr(q, "refresh", lambda: base)
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "git", lambda *args: candidate)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "ancestor", lambda *args: False)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: "pass")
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
    # A pending admission hands the rows behind it to the lookahead; a terminal failure moves on.
    assert looked == ([] if failed else [[2]])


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


def test_stage_timing_is_monotonic_and_reports_elapsed_milliseconds(monkeypatch, capsys):
    monkeypatch.setattr(q.time, "monotonic", lambda: 12.5)
    assert q._stage_elapsed(42, "a" * 40, "prepare", 10.0, "prepared") == 12.5
    assert capsys.readouterr().out == (
        f"integration-stage pr=42 candidate={'a' * 40} stage=prepare "
        "elapsed_ms=2500 outcome=prepared\n")


def test_holder_identity_is_unique_even_with_same_host_and_pid():
    assert q.holder_name() != q.holder_name()


def test_ticket_fetch_batches_refs_and_rejects_moved_head(monkeypatch):
    base, head = "a" * 40, "b" * 40
    branch = "sc/issue-42-work"
    calls = []

    def git(*args):
        calls.append(args)
        if args == ("rev-parse", "refs/sc-integration/candidate", "refs/remotes/origin/develop"):
            return f"{head}\n{base}"
        assert args[:4] == ("fetch", "--atomic", "--no-tags", "origin")
        assert args[4:] == ("+refs/heads/develop:refs/remotes/origin/develop",
                            f"+refs/heads/{branch}:refs/sc-integration/candidate")
        return ""

    monkeypatch.setattr(q, "git", git)
    assert q.refresh_ticket(branch, head) == base
    assert [args[0] for args in calls] == ["fetch", "rev-parse"]
    with pytest.raises(q.Refused, match="head changed"):
        q.refresh_ticket(branch, "c" * 40)
    with pytest.raises(q.Refused, match="managed ticket"):
        q.refresh_ticket("develop", head)


@pytest.mark.parametrize("result", ["", "garbage", "a" * 40 + "\trefs/heads/main",
                                   ("a" * 40 + "\trefs/heads/develop\n") * 2])
def test_remote_base_refuses_incomplete_or_ambiguous_response(monkeypatch, result):
    monkeypatch.setattr(q, "git", lambda *args: result)
    with pytest.raises(q.Refused):
        q.remote_base()


def test_remote_base_only_reads_exact_ref(monkeypatch):
    calls = []
    sha = "a" * 40

    def git(*args):
        calls.append(args)
        return sha + "\trefs/heads/develop"

    monkeypatch.setattr(q, "git", git)
    assert q.remote_base() == sha
    assert calls == [("ls-remote", "--exit-code", "--refs", "origin", "refs/heads/develop")]


@pytest.mark.parametrize("needs_push, expected_reads", [(False, 2), (True, 3)])
def test_publication_checks_only_when_publishing(monkeypatch, capsys, needs_push, expected_reads):
    base, head = "a" * 40, "b" * 40
    candidate = "c" * 40 if needs_push else head
    current = [head]
    inspections, tips, pushes, leases, merges = [], [], [], [], []

    def inspect(number):
        inspections.append(number)
        return {"headRefName": "sc/issue-42-work", "headRefOid": current[0]}

    def git(*args):
        assert args[0] == "push"
        pushes.append(args)
        current[0] = candidate

    monkeypatch.setattr(q, "inspect", inspect)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: tips.append(base) or base)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "require_lease", lambda h: leases.append(h))
    observed = []
    monkeypatch.setattr(q, "hosted_identity_state",
                        lambda sha: observed.append(sha) or "pass")
    monkeypatch.setattr(q, "gh", lambda *args: merges.append(args))
    monkeypatch.setattr(q, "refresh", lambda: "d" * 40)
    monkeypatch.setattr(q, "exact_merge_readback", lambda b, c, d: (b, c, d) == (base, candidate, "d" * 40))
    assert q.integrate(42, True, "holder")
    assert observed == [candidate]
    assert len(inspections) == expected_reads
    assert len(tips) == (2 if needs_push else 1)
    assert len(pushes) == int(needs_push)
    assert len(leases) == expected_reads
    assert merges == [("pr", "merge", "42", "--merge", "--match-head-commit", candidate)]
    stages = [line.split() for line in capsys.readouterr().out.splitlines()
              if line.startswith("integration-stage ")]
    assert [fields[3] for fields in stages] == [
        "stage=prepare", "stage=publication", "stage=identity", "stage=merge"]
    assert [fields[5] for fields in stages] == [
        "outcome=prepared", "outcome=visible", "outcome=pass", "outcome=confirmed"]
    for fields in stages:
        assert fields[1:3] == ["pr=42", f"candidate={candidate}"]
        assert int(fields[4].split("=")[1]) >= 0



@pytest.mark.parametrize("visible_head, expected_prepared", [
    ("b" * 40, [1]),
    ("d" * 40, [1, 2]),
])
def test_publication_readback_keeps_queue_order_only_during_lag(
        monkeypatch, visible_head, expected_prepared):
    base, head, candidate = "a" * 40, "b" * 40, "c" * 40
    first = {"headRefName": "sc/issue-1-work", "headRefOid": head}
    reads = iter([first, first, {**first, "headRefOid": visible_head}])
    prepared, pushes = [], []

    def inspect(number):
        if number == 1:
            return next(reads)
        return {"headRefName": "sc/issue-2-work", "headRefOid": head}

    def prepare(base, source, branch):
        prepared.append(int(branch.split("-")[1]))
        if branch == "sc/issue-2-work":
            raise q.Refused("second ticket is blocked")
        return candidate

    def gh(*args):
        assert args[:2] == ("pr", "list"), "merge attempted before exact-head readback"
        return '[{"number": 1}, {"number": 2}]'

    monkeypatch.setattr(q, "gh", gh)
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "inspect", inspect)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "prepare", prepare)
    monkeypatch.setattr(q, "git", lambda *args: pushes.append(args))
    assert q.sweep(True, 20, "holder")
    assert prepared == expected_prepared
    assert pushes == [("push", f"--force-with-lease=refs/heads/sc/issue-1-work:{head}",
                       "origin", f"{candidate}:refs/heads/sc/issue-1-work")]


def test_batched_fetch_against_local_origin(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    _git(a, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "--allow-empty", "-m", "base")
    base = q.git("rev-parse", "HEAD")
    _git(a, "push", "origin", "HEAD:refs/heads/develop")
    _git(a, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "--allow-empty", "-m", "source")
    head = q.git("rev-parse", "HEAD")
    branch = "sc/issue-42-work"
    _git(a, "push", "origin", f"HEAD:refs/heads/{branch}")
    monkeypatch.chdir(b)
    assert q.refresh_ticket(branch, head) == base
    assert q.remote_base() == base
    assert q.git("rev-parse", "refs/sc-integration/candidate") == head



def test_memoised_conflict_prefix_does_not_starve_ready_work(monkeypatch):
    import json
    monkeypatch.setattr(q, "gh", lambda *a: json.dumps(
        [{"number": n} for n in range(1, 26)]))
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []

    def integrate(number, apply, holder):
        seen.append(number)
        if number <= 22:
            raise q.Unchanged("same conflicting paths")
        return True

    monkeypatch.setattr(q, "integrate", integrate)
    assert q.sweep(True, 2, "host")
    assert seen == list(range(1, 25))


def test_only_memoised_conflicts_allow_idle_backoff(monkeypatch):
    monkeypatch.setattr(q, "gh", lambda *a: '[{"number": 1}, {"number": 2}]')
    monkeypatch.setattr(q, "pressure", lambda: "")

    def integrate(*args):
        raise q.Unchanged("same conflicting paths")

    monkeypatch.setattr(q, "integrate", integrate)
    assert not q.sweep(True, 20, "host")



@pytest.mark.parametrize("maintenance, expected_acquisitions", [
    ("none", 1), ("dependabot", 1), ("stuck", 1), ("both", 2),
    ("dependabot_deferred", 1),
])
def test_empty_watch_advertises_once_without_renewing(monkeypatch, tmp_path,
                                                       maintenance, expected_acquisitions):
    from contextlib import nullcontext

    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.delenv(q.promotion_boundary.ENV, raising=False)
    monkeypatch.setattr(q, "_dependabot_due", float("-inf") if maintenance.startswith("dependabot")
                        or maintenance == "both" else float("inf"))
    monkeypatch.setattr(q, "_stuck_due", float("-inf") if maintenance in ("stuck", "both")
                        else float("inf"))
    monkeypatch.setattr(q, "_conflicts_path", lambda: tmp_path / "conflicts.json")
    maintenance_calls = []

    def adopt(**kwargs):
        maintenance_calls.append("dependabot")
        if maintenance == "dependabot_deferred":
            raise q.Refused("simulated unavailable inventory")

    def stuck(**kwargs):
        maintenance_calls.append("stuck")
        return {}

    monkeypatch.setattr(q.dependabot_adopt, "adopt", adopt)
    monkeypatch.setattr(q.stuck_prs, "check", stuck)
    monkeypatch.setattr(q, "conflicts_store", lambda *args: None)
    monkeypatch.setattr(q, "run", lambda *args, **kwargs: pytest.fail("unexpected subprocess"))
    monkeypatch.setattr(sys, "argv", ["integration_queue.py", "--apply", "--watch"])
    monkeypatch.setattr(q, "exclusive", nullcontext)
    monkeypatch.setattr(q, "resolve_state_path", lambda: None)
    monkeypatch.setattr(q, "git", lambda *args: f"https://github.com/{q.REPO}")
    monkeypatch.setattr(q.os, "nice", lambda n: None, raising=False)
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "queued_numbers", lambda: [])
    monkeypatch.setattr(q, "conflicts_load", lambda *args: {})
    acquired, delays, released = [], [], []
    monkeypatch.setattr(q, "lease_acquire", lambda holder: acquired.append(holder) or True)
    monkeypatch.setattr(q, "lease_release", released.append)

    def sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(q.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        q.main()
    assert len(acquired) == expected_acquisitions
    assert released == [acquired[0]]
    assert all(holder == acquired[0] for holder in acquired)
    expected_calls = (["dependabot"] if maintenance.startswith("dependabot")
                      or maintenance == "both" else [])
    if maintenance in ("stuck", "both"):
        expected_calls.append("stuck")
    assert maintenance_calls == expected_calls
    assert delays[0] < delays[1] < delays[2]


@pytest.mark.parametrize("helper, due, interval, operation", [
    ("adopt_dependabot", "_dependabot_due", "DEPENDABOT_INTERVAL", "adopt"),
    ("watch_stuck", "_stuck_due", "STUCK_INTERVAL", "check"),
])
def test_periodic_maintenance_requires_live_lease_and_obeys_cadence(
        monkeypatch, tmp_path, helper, due, interval, operation):
    now = [1000.0]
    leases, work = [], []
    allowed = [False]
    monkeypatch.setattr(q, due, float("-inf"))
    monkeypatch.setattr(q, "_conflicts_path", lambda: tmp_path / "conflicts.json")
    monkeypatch.setattr(q, "conflicts_load", lambda *args: {})
    monkeypatch.setattr(q, "conflicts_store", lambda *args: None)
    monkeypatch.setattr(q, "lease_acquire", lambda holder: leases.append(holder) or allowed[0])
    monkeypatch.setattr(q, "run", lambda *args, **kwargs: pytest.fail("unexpected subprocess"))

    def perform(**kwargs):
        work.append(now[0])
        return {}

    module = q.dependabot_adopt if operation == "adopt" else q.stuck_prs
    monkeypatch.setattr(module, operation, perform)
    call = getattr(q, helper)
    assert call("holder", clock=lambda: now[0]) is False
    assert not work
    allowed[0] = True
    assert call("holder", clock=lambda: now[0]) is True
    assert work == [1000.0]
    now[0] += getattr(q, interval) - 1
    assert call("holder", clock=lambda: now[0]) is False
    assert len(leases) == 2
    now[0] += 1
    assert call("holder", clock=lambda: now[0]) is True
    assert work == [1000.0, now[0]]
    assert leases == ["holder"] * 3


def test_supplied_queue_snapshot_is_not_refetched(monkeypatch):
    monkeypatch.setattr(q, "queued_numbers", lambda: pytest.fail("redundant queue fetch"))
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    seen = []
    monkeypatch.setattr(q, "integrate", lambda n, apply, holder: seen.append(n) or True)
    assert q.sweep(True, 20, "holder", rows=[1, 2])
    assert seen == [1, 2]



def test_hosted_identity_requires_latest_exact_head():
    head = "a" * 40
    def row(**kw):
        return dict({"id": 1, "head_sha": head, "event": "pull_request",
                     "path": ".github/workflows/pr-identity.yml",
                     "status": "completed", "conclusion": "success"}, **kw)
    def state(*rows):
        return q.identity_run_state({"total_count": len(rows), "workflow_runs": list(rows)}, head)
    assert state(row()) == "pass"
    assert state() == "pending"
    assert state(row(head_sha="b" * 40)) == "pending"
    assert state(row(event="push")) == "pending"
    assert state(row(path=".github/workflows/other.yml")) == "pending"
    assert state(row(), row(id=2, status="in_progress", conclusion=None)) == "pending"
    assert state(row(), row(id=2, conclusion="failure")) == "fail"
    assert state(row(conclusion="skipped")) == "fail"
    assert q.identity_run_state({"total_count": 2, "workflow_runs": [row()]}, head) == "pending"


@pytest.mark.parametrize("verdict", ["pending", "fail"])
def test_coordinator_does_not_merge_without_hosted_identity(monkeypatch, capsys, verdict):
    base, head = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "require_lease", lambda h: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-1-x", "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "prepare", lambda *args: head)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: verdict)
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge attempt"))
    if verdict == "fail":
        with pytest.raises(q.Refused, match="hosted identity"):
            q.integrate(1, True, "holder")
    else:
        assert not q.integrate(1, True, "holder")
    lines = [line for line in capsys.readouterr().out.splitlines()
             if line.startswith("integration-stage ")]
    assert len(lines) == 3
    assert f"candidate={head} stage=identity " in lines[-1]
    assert lines[-1].endswith(f"outcome={verdict}")
    assert not any("stage=merge " in line for line in lines)




@pytest.mark.parametrize("verdict", ["pending", "fail", "pass"])
def test_identity_verdict_from_moved_base_retries_same_pr_before_younger_work(monkeypatch, verdict):
    old, new, head = "a" * 40, "c" * 40, "b" * 40
    bases = iter([old, new])
    refreshed = []
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.setattr(q, "require_lease", lambda h: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-1-x", "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)

    def refresh_ticket(*args):
        base = next(bases)
        refreshed.append(base)
        return base

    monkeypatch.setattr(q, "refresh_ticket", refresh_ticket)
    monkeypatch.setattr(q, "remote_base", lambda: new)
    monkeypatch.setattr(q, "prepare", lambda *args: head)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: verdict if len(refreshed) == 1 else "pending")
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("no stale or pending merge"))
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: None)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    assert not q.integrate_with_retry(1, True, "holder")
    assert refreshed == [old, new]


@pytest.mark.parametrize("verdict", ["pending", "fail", "pass"])
def test_unknown_remote_base_never_authorises_merge_or_stale_retry(monkeypatch, verdict):
    base, head = "a" * 40, "b" * 40
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.setattr(q, "require_lease", lambda h: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-1-x", "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "prepare", lambda *args: head)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: verdict)
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: None)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)

    def unreadable():
        raise q.Refused("remote base unavailable")

    monkeypatch.setattr(q, "remote_base", unreadable)
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("no merge with unknown base"))
    with pytest.raises(q.Refused, match="remote base unavailable") as exc:
        q.integrate_with_retry(1, True, "holder")
    assert not isinstance(exc.value, q.StaleBase)


@pytest.mark.parametrize("changes,expected", [("", False), ("scripts/ci/integration_queue.py", True)])
def test_runtime_refresh_observes_only_trusted_helper_changes(monkeypatch, changes, expected):
    loaded, target = "a" * 40, "b" * 40
    calls = []
    def git(*args):
        calls.append(args)
        if args == ("rev-parse", "HEAD"):
            return loaded
        if args == ("rev-parse", "origin/develop"):
            return target
        assert args == ("diff", "--name-only", loaded, target, "--", *q.RUNTIME_HELPERS)
        return changes
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "ancestor", lambda a, b: (a, b) == (loaded, target))
    runtime = q.RuntimeRefresh()
    assert runtime.needed(clock=lambda: 0) is expected
    assert not runtime.needed(clock=lambda: 0)  # do not recheck the same tip
    assert sum(c[0] == "diff" for c in calls) == 1


def test_runtime_refresh_polls_remote_on_interval_and_defers_failure(monkeypatch):
    loaded, target = "a" * 40, "b" * 40
    local = [loaded]
    def git(*args):
        if args == ("rev-parse", "HEAD"):
            return loaded
        if args == ("rev-parse", "origin/develop"):
            return local[0]
        return "scripts/ci/ship_patch.py"
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "ancestor", lambda *a: True)
    runtime = q.RuntimeRefresh()
    runtime.next_probe = 10
    monkeypatch.setattr(q, "remote_base", lambda: (_ for _ in ()).throw(q.Refused("offline")))
    assert not runtime.needed(clock=lambda: 10)
    monkeypatch.setattr(q, "remote_base", lambda: target)
    monkeypatch.setattr(q, "refresh", lambda: local.__setitem__(0, target))
    assert not runtime.needed(clock=lambda: 11)
    assert runtime.needed(clock=lambda: 10 + q.REFRESH_INTERVAL)


def test_runtime_refresh_rejects_non_descendant_tip(monkeypatch):
    loaded, target = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "git", lambda *a: loaded if a[-1] == "HEAD" else target)
    monkeypatch.setattr(q, "ancestor", lambda *a: False)
    assert not q.RuntimeRefresh().needed(clock=lambda: 0)



def test_failed_conflict_notice_retried_without_remerging(monkeypatch, tmp_path):
    memo_path = tmp_path / "conflicts.json"
    monkeypatch.setattr(q, "_state_path", [memo_path])
    monkeypatch.setattr(q, "path_blobs", lambda base, paths: {p: "a" * 40 for p in paths})
    head = "b" * 40
    branch = "sc/issue-42-work"
    calls = []

    def gh(*args):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired("gh", 45)
        return ""

    monkeypatch.setattr(q, "gh", gh)
    q.remember_conflict(42, branch, head, "c" * 40, ["src/example.py"], True)
    assert not q.conflicts_load()["42"]["commented"]
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": branch, "headRefOid": head})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: True)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: pytest.fail("unnecessary merge preparation"))
    for _ in range(2):
        with pytest.raises(q.Unchanged):
            q.integrate(42, True, "holder")
    assert len(calls) == 2
    assert q.conflicts_load()["42"]["commented"] == ["src/example.py"]


def test_terminal_refusal_prefix_cannot_starve_ready_tickets(monkeypatch):
    monkeypatch.setattr(q, "pressure", lambda: "")
    seen = []

    def integrate(number, *args):
        seen.append(number)
        if number <= 25:
            raise q.Refused("terminal refusal")
        return True

    monkeypatch.setattr(q, "integrate", integrate)
    assert q.sweep(True, 2, "holder", rows=list(range(1, 30)))
    assert seen == list(range(1, 28))


@pytest.mark.parametrize("stage", ["publish", "merge", "readback"])
def test_uncertain_remote_mutation_pauses_entire_sweep(monkeypatch, stage):
    base, source, candidate = "a" * 40, "b" * 40, "c" * 40
    current = [source if stage == "publish" else candidate]
    seen, mutations = [], []

    def inspect(number):
        seen.append(number)
        return {"headRefName": f"sc/issue-{number}-work", "headRefOid": current[0]}

    def git(*args):
        assert args[0] == "push"
        mutations.append("push")
        raise subprocess.TimeoutExpired("git push", 45)

    def gh(*args):
        assert args[:2] == ("pr", "merge")
        mutations.append("merge")
        if stage == "merge":
            raise subprocess.TimeoutExpired("gh pr merge", 45)
        return ""

    def refresh():
        if stage == "readback":
            raise q.Refused("readback unavailable")
        return base

    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "inspect", inspect)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: "pass")
    monkeypatch.setattr(q, "ancestor", lambda *args: False)
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "gh", gh)
    monkeypatch.setattr(q, "refresh", refresh)
    assert q.sweep(True, 20, "holder", rows=[1, 2])
    assert set(seen) == {1}
    assert mutations == ["push" if stage == "publish" else "merge"]


def test_merge_timeout_with_confirmed_exact_publication_is_recovered(monkeypatch):
    base, candidate = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-42-work", "headRefOid": candidate})
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: "pass")
    merged = "c" * 40
    monkeypatch.setattr(q, "refresh", lambda: merged)
    monkeypatch.setattr(q, "exact_merge_readback", lambda b, c, d: (b, c, d) == (base, candidate, merged))

    def timed_out(*args):
        raise subprocess.TimeoutExpired("gh pr merge", 45)

    monkeypatch.setattr(q, "gh", timed_out)
    assert q.integrate(42, True, "holder")


@pytest.fixture
def publication_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "fixture@example.invalid")
    version = tmp_path / "version.txt"
    version.write_text("738\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    base = q.git("rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-qb", "candidate")
    version.write_text("739\n", encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "certified source")
    candidate = q.git("rev-parse", "HEAD")
    _git(tmp_path, "checkout", "-q", "develop")
    return tmp_path, base, candidate


@pytest.mark.parametrize("scenario", ["exact", "later", "wrong_tree", "stale_base", "fast_forward", "absent"])
def test_exact_merge_readback_real_git(publication_repo, scenario):
    root, base, candidate = publication_repo
    if scenario == "absent":
        assert not q.exact_merge_readback(base, candidate, base)
        return
    if scenario == "stale_base":
        (root / "extra").write_text("new base", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "unreviewed intervening commit")
    if scenario == "fast_forward":
        _git(root, "merge", "--ff-only", "candidate")
    else:
        _git(root, "merge", "--no-ff", "-qm", "integration", "candidate")
    if scenario == "wrong_tree":
        (root / "version.txt").write_text("729\n", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "--amend", "--no-edit", "-q")
    elif scenario == "later":
        (root / "extra").write_text("later valid work", encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "later")
    current = q.git("rev-parse", "HEAD")
    if scenario in ("exact", "later"):
        assert q.exact_merge_readback(base, candidate, current)
    else:
        assert q.ancestor(candidate, current)
        with pytest.raises(q.MutationUncertain, match="published merge differs"):
            q.exact_merge_readback(base, candidate, current)


@pytest.mark.parametrize("timeout", [False, True])
def test_integrate_stops_on_incorrect_publication(monkeypatch, timeout):
    base, candidate, merged = "a" * 40, "b" * 40, "c" * 40
    monkeypatch.setattr(q, "require_lease", lambda h: None)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-42-work", "headRefOid": candidate})
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "prepare", lambda *args: candidate)
    monkeypatch.setattr(q, "hosted_identity_state", lambda sha: "pass")
    monkeypatch.setattr(q, "refresh", lambda: merged)

    def merge(*args):
        if timeout:
            raise subprocess.TimeoutExpired("gh pr merge", 45)

    def readback(b, c, d):
        assert (b, c, d) == (base, candidate, merged)
        raise q.MutationUncertain("published merge differs")

    monkeypatch.setattr(q, "gh", merge)
    monkeypatch.setattr(q, "exact_merge_readback", readback)
    with pytest.raises(q.MutationUncertain, match="published merge differs"):
        q.integrate(42, True, "holder")


# -- re-exec in place on a trusted helper change (service mode) ---------------------------
def _service(monkeypatch, tmp_path, *, reload_first=False, reexeced=False, launcher=True):
    from contextlib import contextmanager

    events = []
    root = tmp_path / "integration" / "repo"
    root.mkdir(parents=True)
    if launcher:
        (root.parent / "launch.py").write_text("# launcher\n")
    monkeypatch.setattr(sys, "argv", ["integration_queue.py", "--apply", "--watch"])
    monkeypatch.setenv("SC_INTEGRATION_SERVICE_REFRESH", "1")
    monkeypatch.delenv(q.promotion_boundary.ENV, raising=False)
    monkeypatch.setattr(q, "_dependabot_due", float("inf"))
    monkeypatch.setattr(q, "_stuck_due", float("inf"))
    monkeypatch.setenv(q.REEXEC_ENV, "1")  # registers restoration of whatever restart_in_place sets
    if not reexeced:
        monkeypatch.delenv(q.REEXEC_ENV)

    @contextmanager
    def exclusive():
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    def git(*args):
        return str(root) if args[:2] == ("rev-parse", "--show-toplevel") else f"https://github.com/{q.REPO}"

    monkeypatch.setattr(q, "exclusive", exclusive)
    monkeypatch.setattr(q, "git", git)
    monkeypatch.setattr(q, "resolve_state_path", lambda: None)
    monkeypatch.setattr(q.os, "nice", lambda n: None, raising=False)
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "queued_numbers", lambda: [])
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "lease_acquire", lambda holder: True)
    monkeypatch.setattr(q, "lease_release", lambda holder: events.append("release"))
    real_sleep = time.sleep

    def sleep(delay):  # q.time is the global module: only the coordinator thread must not idle
        if threading.current_thread() is threading.main_thread():
            pytest.fail("must not idle")
        real_sleep(delay)

    monkeypatch.setattr(q.time, "sleep", sleep)

    class Runtime:
        def needed(self):
            return not reload_first

    monkeypatch.setattr(q, "RuntimeRefresh", Runtime)

    def sweep(*args, **kwargs):
        if reload_first:
            raise q.RuntimeReload("helpers changed")
        return False

    monkeypatch.setattr(q, "sweep", sweep)
    return events, root


@pytest.mark.timeout(30)
def test_helper_change_re_executes_the_launcher_after_lease_and_lock_are_released(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path)
    calls = []

    def fake_exec(exe, argv):  # the real execv never returns; record the env the new image inherits
        events.append("exec")
        calls.append((exe, argv, os.environ.get(q.REEXEC_ENV)))

    monkeypatch.setattr(q.os, "execv", fake_exec)
    assert q.main() == 0
    assert events == ["lock", "release", "unlock", "exec"]
    assert calls == [(sys.executable, [sys.executable, "-u", str(root.parent / "launch.py"), "--run"], "1")]


@pytest.mark.timeout(30)
def test_a_reload_raised_mid_sweep_also_leaves_the_lease_before_exec(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path, reload_first=True)
    monkeypatch.setattr(q.os, "execv", lambda exe, argv: events.append("exec"))
    assert q.main() == 0
    assert events == ["lock", "release", "unlock", "exec"]


@pytest.mark.timeout(30)
def test_exec_failure_falls_back_to_the_exit_path(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path)

    def broken(exe, argv):
        raise OSError("exec format error")

    monkeypatch.setattr(q.os, "execv", broken)
    assert q.main() == 0
    assert events == ["lock", "release", "unlock"]
    assert q.REEXEC_ENV not in os.environ


@pytest.mark.timeout(30)
def test_a_reexeced_image_that_needs_another_reload_before_a_pass_exits_instead(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path, reload_first=True, reexeced=True)
    monkeypatch.setattr(q.os, "execv", lambda exe, argv: pytest.fail("loop guard: no second exec"))
    assert q.main() == 0
    assert events == ["lock", "release", "unlock"]
    assert q.REEXEC_ENV not in os.environ


@pytest.mark.timeout(30)
def test_a_reexeced_image_may_reexec_again_after_one_completed_pass(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path, reexeced=True)
    monkeypatch.setattr(q.os, "execv", lambda exe, argv: events.append("exec"))
    assert q.main() == 0
    assert events[-1] == "exec"


@pytest.mark.timeout(30)
def test_no_exec_without_the_service_marker_or_launcher(monkeypatch, tmp_path):
    events, root = _service(monkeypatch, tmp_path, launcher=False)
    monkeypatch.setattr(q.os, "execv", lambda exe, argv: pytest.fail("no launcher: no exec"))
    assert q.main() == 0
    monkeypatch.setenv("SC_INTEGRATION_SERVICE_REFRESH", "0")
    assert q.restart_in_place(healthy=True, execv=lambda *a: pytest.fail("not a service")) == 0


def test_lease_reads_observe_remote_every_time_without_refetching_known_commit(clones, monkeypatch):
    a, b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000)
    real = q.git
    commands = []

    def trace(*args, **kwargs):
        commands.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(q, "git", trace)
    for _ in range(40):
        assert q.lease_acquire("host-a:1", now=1010)
    assert sum(cmd[0] == "ls-remote" for cmd in commands) == 40
    assert not any(cmd[0] in ("fetch", "push") for cmd in commands)

    monkeypatch.chdir(b)
    commands.clear()
    assert not q.lease_acquire("host-b:2", now=1010)
    assert sum(cmd[0] == "fetch" for cmd in commands) == 1
    assert not q.lease_acquire("host-b:2", now=1011)
    assert sum(cmd[0] == "fetch" for cmd in commands) == 1
    assert q.lease_acquire("host-b:2", now=1121)

    monkeypatch.chdir(a)
    commands.clear()
    assert not q.lease_acquire("host-a:1", now=1122)
    assert sum(cmd[0] == "fetch" for cmd in commands) == 1
    assert not any(cmd[0] == "push" for cmd in commands)


def test_lease_remote_read_failure_never_reuses_local_observation(clones, monkeypatch):
    a, _b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000)
    old, data = q.lease_read()
    assert data["holder"] == "host-a:1"
    real = q.git

    def unavailable(*args, **kwargs):
        if args[0] == "ls-remote":
            raise q.Refused("remote unavailable")
        return real(*args, **kwargs)

    monkeypatch.setattr(q, "git", unavailable)
    assert q.lease_read() == (None, None)
    # The existing empty-ref compare-and-swap cannot steal a live ref.
    assert not q.lease_acquire("host-a:1", now=1010)
    monkeypatch.setattr(q, "git", real)
    assert q.lease_read()[0] == old


def test_lease_remote_deletion_never_reuses_local_commit(clones, monkeypatch):
    a, _b = clones
    monkeypatch.chdir(a)
    assert q.lease_acquire("host-a:1", now=1000)
    old, _data = q.lease_read()
    q.git("push", "origin", ":" + q.LEASE_REF)
    assert q.lease_read() == (None, None)
    assert q.lease_acquire("host-b:2", now=1001)
    new, data = q.lease_read()
    assert new != old and data["holder"] == "host-b:2"


@pytest.mark.parametrize("result", ["", "a" * 40, "b" * 40 + "\ninvalid",
                                   "\n".join(["b" * 40, "a" * 40, "c" * 40])])
def test_batched_ticket_readback_refuses_bad_output(monkeypatch, result):
    monkeypatch.setattr(q, "git", lambda *args: "" if args[0] == "fetch" else result)
    with pytest.raises(q.Refused):
        q.refresh_ticket("sc/issue-42-work", "b" * 40)


def test_commit_tree_batches_parent_dates(monkeypatch):
    parents = ["a" * 40, "b" * 40]
    calls = []

    def git(*args, **kwargs):
        calls.append(args)
        if args[0] == "show":
            assert args == ("show", "-s", "--format=%ct", "--no-walk=unsorted", *parents)
            return "120\n100"
        assert args == ("commit-tree", "c" * 40, "-p", parents[0],
                        "-p", parents[1], "-m", "fixture")
        assert kwargs["env"]["GIT_COMMITTER_DATE"] == "@120 +0000"
        assert kwargs["env"]["GIT_AUTHOR_DATE"] == "@120 +0000"
        return "d" * 40

    monkeypatch.setattr(q, "git", git)
    assert q.commit_tree("c" * 40, parents, "fixture") == "d" * 40
    assert [args[0] for args in calls] == ["show", "commit-tree"]


@pytest.mark.parametrize("result", ["", "120", "120\ninvalid", "120\n100\n90"])
def test_commit_tree_refuses_incomplete_parent_dates(monkeypatch, result):
    def git(*args, **kwargs):
        assert args[0] == "show"
        return result

    monkeypatch.setattr(q, "git", git)
    with pytest.raises(q.Refused):
        q.commit_tree("c" * 40, ["a" * 40, "b" * 40], "fixture")


@pytest.mark.parametrize("trees,valid", [("e" * 40 + "\n" + "e" * 40, True),
                                        ("e" * 40 + "\n" + "f" * 40, False),
                                        ("e" * 40, False), ("invalid\ninvalid", False),
                                        ("\n".join(["e" * 40] * 3), False)])
def test_exact_readback_batches_tree_lookup(monkeypatch, trees, valid):
    base, candidate, merged = "a" * 40, "b" * 40, "c" * 40
    calls = []

    def git(*args):
        calls.append(args)
        if args[0] == "rev-list":
            return f"{merged} {base} {candidate}"
        assert args == ("rev-parse", merged + "^{tree}", candidate + "^{tree}")
        return trees

    monkeypatch.setattr(q, "ancestor", lambda *args: True)
    monkeypatch.setattr(q, "git", git)
    if valid:
        assert q.exact_merge_readback(base, candidate, merged)
    else:
        with pytest.raises(q.MutationUncertain):
            q.exact_merge_readback(base, candidate, merged)
    assert [args[0] for args in calls] == ["rev-list", "rev-parse"]
