"""A new ratchet hit holds a PR; red that develop already has does not (#2108)."""
from __future__ import annotations

import contextlib
import importlib
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts" / "ci"), str(ROOT / "scripts")]
import pr_ratchets

RATCHET = '''from pathlib import Path


def test_debt_budget():
    hits = sorted(p.name for p in Path(__file__).parent.parent.glob("*.debt"))
    assert hits == [], f"debt: {hits}"
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def _commit(repo: Path, *names: str) -> str:
    for name in names:
        (repo / name).write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "step", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # The hermetic HOME hides user-site packages from the child pytest.
    monkeypatch.setenv("PYTHONPATH", str(Path(pytest.__file__).resolve().parents[1]))
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "t")
    (repo / "tests" / "test_debt.py").write_text(RATCHET)
    (repo / "tests" / "static_ratchets.txt").write_text("# list\ntests/test_debt.py\n")
    return repo


def test_new_hit_holds_the_pr(repo, capsys):
    base = _commit(repo)
    _commit(repo, "mine.debt")
    assert pr_ratchets.check(repo, base) == 1
    assert "NEW ratchet hit" in capsys.readouterr().out


def test_red_already_on_develop_does_not_hold_an_unrelated_pr(repo, capsys):
    base = _commit(repo, "old.debt")
    _commit(repo, "unrelated.txt")
    assert pr_ratchets.check(repo, base) == 0
    assert "already red on develop" in capsys.readouterr().out


def test_adding_to_a_red_ratchet_holds_and_dropping_it_from_the_list_does_not_hide_it(repo):
    base = _commit(repo, "old.debt")
    (repo / "tests" / "static_ratchets.txt").write_text("tests/test_other.py\n")
    (repo / "tests" / "test_other.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    _commit(repo, "mine.debt")
    assert pr_ratchets.check(repo, base) == 1


def test_run_that_names_no_test_holds(repo):
    base = _commit(repo)
    assert pr_ratchets.check(repo, base, runner=lambda tree, files: (3, "crash", {})) == 1


def test_collection_error_is_a_hit_only_when_new():
    assert pr_ratchets.new_hits({"tests/test_a.py": ()}, {}) == ["tests/test_a.py"]
    assert pr_ratchets.new_hits({"tests/test_a.py": ()}, {"tests/test_a.py": ()}) == []


def test_the_job_is_wired_into_the_workflow_the_coordinator_reads():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github/workflows/pr-identity.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["ratchets"]["steps"]
    assert any("scripts/ci/pr_ratchets.py" in step.get("run", "") for step in steps)


@pytest.mark.parametrize("codes, verdict", [
    ((0, 0), "ok"), ((1, 0), "red"), ((0, 1), "red"), ((None, 0), "unverified"), ((2, 0), "unverified"),
    ((1, None), "red")])
def test_ship_runs_the_hosted_ratchets_before_queueing(monkeypatch, codes, verdict):
    agent = importlib.import_module("agent")
    left, ran = list(codes), []

    def check(cmd, timeout):
        ran.append(cmd[1:])
        code = left.pop(0)
        if code is None:
            return None, "no permit"
        return subprocess.CompletedProcess(cmd, code, stdout="NEW ratchet hit" if code else "", stderr=""), ""

    monkeypatch.setattr(agent, "run_headless_check", check)
    status, proven, _report = agent.debt_ratchets("b" * 40)
    assert status == verdict
    assert bool(proven) == (verdict == "ok")
    assert ran[0][:3] == ["scripts/ci/weak_test_delta.py", "--base", "b" * 40]
    assert len(ran[0][-1]) == 40  # weak_test_delta refuses "HEAD"
    assert ran[1] == ["scripts/ci/pr_ratchets.py", "--base", "b" * 40]  # always tried too


@pytest.mark.parametrize("code, out, verdict", [
    (1, "ratchet run exit 9 named no failing test; holding", "unverified"),
    (0, "already red on develop, not holding: tests/test_a.py::test_a", "baseline")])
def test_ship_does_not_call_an_unproven_or_baseline_run_red_or_clean(monkeypatch, code, out, verdict):
    agent = importlib.import_module("agent")
    codes = [subprocess.CompletedProcess([], 0, stdout="", stderr=""),
             subprocess.CompletedProcess([], code, stdout=out, stderr="")]
    monkeypatch.setattr(agent, "run_headless_check", lambda cmd, timeout: (codes.pop(0), ""))
    status, proven, _report = agent.debt_ratchets("b" * 40)
    assert (status, proven) == (verdict, set())


@pytest.fixture
def busy_host(monkeypatch, tmp_path):
    """The only test permit is held and the permit wait runs on a fake clock: nothing sleeps."""
    agent = importlib.import_module("agent")
    pb = agent.process_budget
    real = pb.acquire
    holder = real(1, 0, tmp_path)
    host = SimpleNamespace(agent=agent, pb=pb, now=0.0, frees_at=None, on_pause=None, ran=[])

    def pause(seconds):
        if host.on_pause:
            host.on_pause()
        host.now += seconds
        if host.frees_at is not None and host.now >= host.frees_at:
            holder.release()

    def acquire(slots=None, wait=60.0, root=None, *, weight=1):
        return real(1, wait, tmp_path, weight=weight, clock=lambda: host.now, pause=pause)

    class Child:
        """Stands in for the checker process: records its run budget, spawns nothing."""

        pid, returncode, stdout = 0, 0, None

        def __init__(self, cmd, **_kwargs):
            self.cmd = cmd

        def communicate(self, timeout=None):
            host.ran.append(timeout)
            return "", None

    monkeypatch.setattr(pb.subprocess, "Popen", Child)
    monkeypatch.setattr(pb, "_kill_group", lambda proc: None)
    monkeypatch.setattr(pb, "acquire", acquire)
    yield host
    holder.release()


RATCHETS_CMD = [sys.executable, "scripts/ci/pr_ratchets.py", "--base", "b" * 40]


def test_the_ratchets_run_with_their_full_budget_when_a_permit_frees_within_three_minutes(busy_host):
    busy_host.frees_at = 150.0
    result, reason = busy_host.agent.run_headless_check(RATCHETS_CMD, busy_host.agent.RATCHET_SECONDS)
    assert reason == "" and result.returncode == 0
    assert 150.0 <= busy_host.now < 180.0
    assert busy_host.ran == [busy_host.agent.RATCHET_SECONDS - 10.0]  # the wait is not taken out of it


def test_the_ratchets_stay_unverified_after_three_minutes_without_a_permit(busy_host):
    result, reason = busy_host.agent.run_headless_check(RATCHETS_CMD, busy_host.agent.RATCHET_SECONDS)
    assert result is None and "shared process budget unavailable" in reason
    assert busy_host.now == pytest.approx(180.0)
    assert busy_host.ran == []  # never started without a permit


def test_other_ship_checks_keep_the_short_permit_wait(busy_host):
    result, _reason = busy_host.agent.run_headless_check(
        [sys.executable, "scripts/ci/ship_retention.py"], busy_host.agent.RATCHET_SECONDS)
    assert result is None
    assert busy_host.now == pytest.approx(10.0)


def test_the_ship_lease_keeps_beating_while_the_ratchets_wait(busy_host, monkeypatch):
    leases = importlib.import_module("agent_leases")
    monkeypatch.setattr(leases.signal, "signal", lambda *_args: None)
    beaten = threading.Event()
    renewals = []

    def claim(_files, renewal):
        if renewal:
            renewals.append(busy_host.now)
            beaten.set()
        return True

    def await_beat():
        beaten.clear()
        if len(renewals) < 3:
            assert beaten.wait(10), "no heartbeat during the permit wait"

    busy_host.on_pause, busy_host.frees_at = await_beat, 120.0
    lease = leases.ShipLease(claim, lambda: None, beat=0.001)
    assert lease.begin(["scripts/agent.py"])
    try:
        result, _reason = busy_host.agent.run_headless_check(RATCHETS_CMD, busy_host.agent.RATCHET_SECONDS)
    finally:
        lease.end()
    assert result.returncode == 0
    assert len(renewals) >= 3 and renewals[0] < 120.0


@pytest.fixture
def hand_run(monkeypatch):
    """No parent permit, not CI; records every permit taken and released."""
    for name in ("SMOOTHCAST_PERMIT_HELD", "CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    log = []

    @contextlib.contextmanager
    def acquire(slots, wait):
        log.append(("acquire", wait))
        try:
            yield
        finally:
            log.append(("release",))

    monkeypatch.setattr(pr_ratchets.process_budget, "acquire", acquire)
    return log


def test_run_limit_starts_after_the_permit_and_one_permit_covers_head_and_base(repo, hand_run, monkeypatch):
    base = _commit(repo)
    real, runs = subprocess.run, []

    def run(cmd, **kwargs):
        if "pytest" not in cmd:
            return real(cmd, **kwargs)
        hand_run.append(("pytest",))
        runs.append((kwargs["timeout"], kwargs["env"].get("SMOOTHCAST_PERMIT_HELD")))
        return subprocess.CompletedProcess(cmd, 1, "FAILED tests/test_ratchet.py::test_x - boom\n", "")

    monkeypatch.setattr(pr_ratchets.subprocess, "run", run)
    pr_ratchets.check(repo, base)
    assert hand_run == [("acquire", 180.0), ("pytest",), ("pytest",), ("release",)]
    assert runs == [(420, "1"), (420, "1")]
    assert "SMOOTHCAST_PERMIT_HELD" not in os.environ


def test_no_permit_is_unverified_and_runs_nothing(repo, hand_run, monkeypatch, capsys):
    def busy(slots, wait):
        raise pr_ratchets.process_budget.BudgetWaitExceeded("busy")

    monkeypatch.setattr(pr_ratchets.process_budget, "acquire", busy)
    _commit(repo)
    ran = []
    assert pr_ratchets.check(repo, "HEAD", runner=lambda *a: ran.append(a)) == 3
    said = capsys.readouterr().out
    assert not ran and "UNVERIFIED: no test permit within 180s" in said and "green" not in said


@pytest.mark.parametrize("timed_out_run", [1, 2])
def test_run_timeout_after_the_permit_is_unverified(repo, hand_run, capsys, timed_out_run):
    _commit(repo)
    calls = []

    def runner(tree, files):
        calls.append(tree)
        if len(calls) == timed_out_run:
            raise subprocess.TimeoutExpired("pytest", 420)
        return 1, "", {"tests/test_ratchet.py::test_x": ()}

    assert pr_ratchets.check(repo, "HEAD", runner=runner) == 3
    said = capsys.readouterr().out
    assert "UNVERIFIED: ratchet step exceeded its 420s run limit" in said and "NEW ratchet hit" not in said
    assert hand_run[-1] == ("release",) and "SMOOTHCAST_PERMIT_HELD" not in os.environ


@pytest.mark.parametrize("name", ["SMOOTHCAST_PERMIT_HELD", "CI", "GITHUB_ACTIONS"])
def test_parent_permit_or_ci_takes_none(repo, hand_run, monkeypatch, name):
    monkeypatch.setenv(name, "1")
    _commit(repo)
    assert pr_ratchets.check(repo, "HEAD", runner=lambda *a: (0, "", {})) == 0
    assert hand_run == []


def test_ship_credits_the_ratchet_files_that_passed_beside_a_base_red(monkeypatch):
    agent = importlib.import_module("agent")
    listing = agent.ROOT / "tests" / "static_ratchets.txt"
    listed = {s for line in listing.read_text(encoding="utf-8").splitlines()
              if (s := line.strip()) and not s.startswith("#")}
    out = ("already red on develop, not holding: tests/test_store.py::test_a\n"
           "already red on develop, not holding: tests/test_import_cycles.py\n")
    codes = [subprocess.CompletedProcess([], 0, stdout="", stderr=""),
             subprocess.CompletedProcess([], 0, stdout=out, stderr="")]
    monkeypatch.setattr(agent, "run_headless_check", lambda cmd, timeout: (codes.pop(0), ""))
    status, proven, _report = agent.debt_ratchets("b" * 40)
    assert status == "baseline"
    assert proven == listed - {"tests/test_store.py", "tests/test_import_cycles.py"}


@pytest.mark.skipif(os.name != "posix", reason="ship signals a process group on POSIX only")
def test_a_run_stopped_at_the_ship_limit_leaves_no_comparison_worktree(repo, tmp_path, monkeypatch):
    """ship ends the step at its own limit, in the middle of the base run (#10547)."""
    agent = importlib.import_module("agent")
    scratch, started = tmp_path / "scratch", tmp_path / "base-started"
    scratch.mkdir()
    (repo / "tests" / "test_debt.py").write_text(
        "import pathlib, time\n\n\ndef test_debt_budget():\n"
        "    if pathlib.Path('mine.debt').exists():\n        assert not 'debt'\n"
        f"    pathlib.Path({str(started)!r}).touch()\n    time.sleep(120)\n")
    base = _commit(repo)
    _commit(repo, "mine.debt")
    monkeypatch.setenv("SMOOTHCAST_TMPDIR", str(scratch))  # never the host's real scratch folder
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    real = subprocess.Popen.communicate

    def until_base_runs(self, *args, timeout=None, **kwargs):
        """The step's limit runs out exactly while the base comparison is running."""
        if timeout is not None and "scripts/ci/pr_ratchets.py" in self.args and not started.exists():
            for _ in range(600):
                if started.exists():
                    raise subprocess.TimeoutExpired(self.args, timeout)
                threading.Event().wait(0.1)
            raise AssertionError("the base comparison never started")
        return real(self, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", until_base_runs)
    real_acquire = agent.process_budget.acquire
    monkeypatch.setattr(agent.process_budget, "acquire",
                        lambda slots=None, wait=60.0, root=None, **kw: real_acquire(1, wait, tmp_path / "permits", **kw))
    (repo / "scripts").symlink_to(ROOT / "scripts")
    result, reason = agent._budgeted_check(
        [sys.executable, "scripts/ci/pr_ratchets.py", "--base", base], agent.RATCHET_SECONDS, repo)
    assert result is None and "time budget" in reason
    assert started.exists()
    assert not list(scratch.glob("sc-ratchet-base-*"))
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
