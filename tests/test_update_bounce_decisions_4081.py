"""Update bounce decisions are observable, and activation cannot chase a moving develop tip (#4081).

Offline and deterministic: no sleeps, no network, no service, no real GUI.
"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as updater
import launch
import managed_activation
import portal_update_runner
import update_admission

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user service")

TIP = "c" * 40


@pytest.fixture
def gate(monkeypatch):
    shared = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", shared)
    return shared


@pytest.fixture
def logged(monkeypatch):
    import error_log
    lines = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: lines.append(message))
    return lines


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _runner(clock, *, busy=lambda: False, bounce=lambda tip: True, prepare=None, min_uptime=0, tip=TIP,
            enabled=lambda: True, quit_app=lambda: None):
    inner = SimpleNamespace(tip=tip, check=lambda: None, snapshot=lambda: {"state": "available"})
    return portal_update_runner.PersistentStageRunner(
        inner, enabled, busy=busy, bounce=bounce, quit_app=quit_app, clock=clock,
        min_uptime=min_uptime, prepare=prepare)


def _reasons(lines):
    return [line.split("reason=")[1] for line in lines if "reason=" in line]


@pytest.mark.parametrize("make, reason", [
    (lambda c: _runner(c, min_uptime=120.0), "uptime"),
    (lambda c: _runner(c, busy=lambda: True), "admission_busy"),
    (lambda c: _runner(c, busy=lambda: (_ for _ in ()).throw(RuntimeError("probe"))), "admission_busy"),
    (lambda c: _runner(c, bounce=lambda tip: False), "claim_refused"),
    (lambda c: _runner(c, bounce=lambda tip: (_ for _ in ()).throw(OSError("x"))), "bounce_error"),
    (lambda c: _runner(c, prepare=lambda t: False), "prepare_refused"),
    (lambda c: _runner(c, prepare=lambda t: (_ for _ in ()).throw(OSError("x"))), "prepare_refused"),
    (lambda c: _runner(c, busy=lambda: True, prepare=lambda t: True), "prepare_busy"),
])
def test_each_bounce_refusal_logs_one_stable_reason_then_throttles(gate, logged, make, reason):
    clock = Clock()
    runner = make(clock)
    runner.check()
    runner.check()
    runner.check()
    assert _reasons(logged) == [reason]  # once, despite three refusals
    assert runner.snapshot()["bounce_blocked"] == reason
    clock.now += update_admission.RefusalLog.INTERVAL_S
    runner.check()
    assert _reasons(logged) == [reason, reason]  # logged again after the interval
    assert gate._reserved is False  # a refusal never leaves admission closed


def test_candidate_vanishing_after_preparation_is_reported(gate, logged):
    runner = _runner(Clock(), prepare=lambda t: True, bounce=lambda tip: pytest.fail("never bounces"))
    runner._prepared, runner.runner.tip = "d" * 40, None
    runner.check()
    assert _reasons(logged) == ["no_candidate"]


def test_not_wired_runner_reports_reason(gate, logged):
    inner = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(inner, lambda: True)
    runner.check()
    assert _reasons(logged) == ["not_wired"] and runner.snapshot()["bounce_blocked"] == "not_wired"


def test_distinct_reasons_are_throttled_independently_and_success_clears_status(gate, logged):
    clock, state = Clock(), {"busy": True}
    runner = _runner(clock, busy=lambda: state["busy"])
    runner.check()
    state["busy"] = False
    runner._bounce = lambda tip: False
    runner.check()
    runner.check()
    assert _reasons(logged) == ["admission_busy", "claim_refused"]
    runner._bounce = lambda tip: True
    runner.check()
    assert runner.snapshot()["state"] == "restarting"
    assert runner._refuse.reason is None


def test_casting_never_bounces_and_says_why(gate, logged):
    calls = []
    runner = _runner(Clock(), busy=lambda: True, bounce=lambda tip: calls.append("bounce") or True,
                     quit_app=lambda: calls.append("quit"))
    for _ in range(5):
        runner.check()
    assert calls == [] and _reasons(logged) == ["admission_busy"]


# ---- supervisor activation -------------------------------------------------------------------

OLD = "a" * 40


@pytest.fixture
def stage_world(monkeypatch, tmp_path):
    stage_root = tmp_path / "stages"
    stage_root.mkdir()
    events, state = [], {"commit": TIP, "gui": [], "prev": OLD, "retry": False, "pending": None,
                         "enabled": True, "latest": TIP}
    monkeypatch.setattr(updater, "_activation_refused", {})
    monkeypatch.setattr(updater, "setting_enabled", lambda _: state["enabled"])
    monkeypatch.setattr(updater, "service_stage_root", lambda: stage_root)
    monkeypatch.setattr(updater, "_stage_state", lambda _: {"commit": state["commit"]})
    monkeypatch.setattr(updater, "selected_revision", lambda _: state["prev"])
    monkeypatch.setattr(updater, "automatic_retry_blocked", lambda *_: state["retry"])
    monkeypatch.setattr(managed_activation, "pending_transaction", lambda _: state["pending"])
    monkeypatch.setattr(launch, "gui_instances", lambda **kw: state["gui"])
    monkeypatch.setattr(updater, "latest_tip", lambda: state["latest"])
    monkeypatch.setattr(updater, "_prepared_for_window", lambda *a: True)
    monkeypatch.setattr(updater, "install_generation", lambda *a, **kw: events.append("switch") or True)
    monkeypatch.setattr(updater, "defer_managed_switch", lambda *a, **kw: events.append("defer") or True)
    monkeypatch.setattr(updater, "rollback_managed_switch", lambda *a, **kw: events.append("rollback"))
    return SimpleNamespace(root=tmp_path / "installed", state=state, events=events, stage_root=stage_root)


@pytest.mark.parametrize("change, reason", [
    ({"enabled": False}, "disabled"),
    ({"commit": None}, "no_staged_candidate"),
    ({"gui": [123]}, "primary_running"),
    ({"pending": object()}, "transaction_pending"),
    ({"prev": None}, "no_baseline"),
    ({"prev": TIP}, "already_current"),
    ({"retry": True}, "retry_blocked"),
    ({"latest": None}, "official_tip_unknown"),
])
def test_each_activation_refusal_logs_one_stable_reason_then_throttles(stage_world, change, reason):
    stage_world.state.update(change)
    lines = []
    for _ in range(3):
        assert updater.activate_service_stage(stage_world.root, log=lines.append) is False
    assert _reasons(lines) == [reason]
    assert stage_world.events == []


def test_activation_failures_after_switch_log_reason_and_roll_back(stage_world, monkeypatch):
    lines = []
    monkeypatch.setattr(updater, "install_generation", lambda *a, **kw: False)
    assert not updater.activate_service_stage(stage_world.root, log=lines.append)
    assert _reasons(lines) == ["install_failed"] and stage_world.events == ["rollback"]
    monkeypatch.setattr(updater, "install_generation", lambda *a, **kw: True)
    monkeypatch.setattr(updater, "defer_managed_switch", lambda *a, **kw: False)
    assert not updater.activate_service_stage(stage_world.root, log=lines.append)
    assert _reasons(lines) == ["install_failed", "switch_deferred"]


def test_unverified_stage_and_error_have_reasons(stage_world, monkeypatch):
    lines = []
    monkeypatch.setattr(updater, "_prepared_for_window", lambda *a: False)
    monkeypatch.setattr(updater, "validate_staged", lambda *a, **kw: False)
    assert not updater.activate_service_stage(stage_world.root, log=lines.append)
    monkeypatch.setattr(updater, "latest_tip", lambda: (_ for _ in ()).throw(OSError("net")))
    assert not updater.activate_service_stage(stage_world.root, log=lines.append)
    assert _reasons(lines) == ["stage_unverified", "error"]


def test_activation_refusal_log_repeats_only_after_the_interval(stage_world, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(updater.time, "monotonic", lambda: now[0])
    stage_world.state["retry"] = True
    lines = []
    updater.activate_service_stage(stage_world.root, log=lines.append)
    now[0] += 59
    updater.activate_service_stage(stage_world.root, log=lines.append)
    assert _reasons(lines) == ["retry_blocked"]
    now[0] += 1
    updater.activate_service_stage(stage_world.root, log=lines.append)
    assert _reasons(lines) == ["retry_blocked", "retry_blocked"]


# ---- a tip that advances on every read ---------------------------------------------------------

def _git(cwd, *args):
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "PATH": "/usr/bin:/bin",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def official_history(tmp_path, monkeypatch):
    """A local stand-in for the official develop cache: a linear chain plus one rewritten side branch."""
    repo = tmp_path / "cache.git"
    repo.mkdir()
    _git(repo, "init", "--quiet", "--bare")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--quiet")
    chain = []
    for n in range(12):
        (work / "f").write_text(str(n))
        _git(work, "add", "f")
        _git(work, "commit", "--quiet", "-m", f"c{n}")
        chain.append(_git(work, "rev-parse", "HEAD"))
    _git(work, "checkout", "--quiet", "-b", "side", chain[2])
    (work / "f").write_text("rewritten")
    _git(work, "commit", "--quiet", "-am", "rewrite")
    side = _git(work, "rev-parse", "HEAD")
    _git(work, "push", "--quiet", str(repo), f"{chain[-1]}:refs/heads/develop", f"{side}:refs/heads/side")
    monkeypatch.setattr(updater, "_sync_cache", lambda *a, **kw: repo)
    return SimpleNamespace(chain=chain, side=side)


class MovingTip:
    """Official develop that advances by one commit every time it is read."""

    def __init__(self, chain):
        self.chain, self.reads = chain, 0

    def __call__(self):
        sha = self.chain[min(self.reads, len(self.chain) - 1)]
        self.reads += 1
        return sha


def test_moving_tip_activates_the_prepared_ancestor(stage_world, official_history, monkeypatch):
    moving = MovingTip(official_history.chain)
    staged = moving.__call__()           # the daemon's check selected this tip ...
    monkeypatch.setattr(updater, "latest_tip", moving)
    stage_world.state["commit"] = staged
    lines = []
    # ... and the supervisor's own read of official develop is already newer (it advances per read).
    assert updater.activate_service_stage(stage_world.root, log=lines.append) is True
    assert stage_world.events == ["switch", "defer"]
    assert moving.reads == 2 and official_history.chain.index(staged) == 0
    assert any("prepared ancestor" in line for line in lines)


def test_every_cycle_of_a_perpetually_moving_tip_activates_instead_of_chasing(stage_world, official_history, monkeypatch):
    moving = MovingTip(official_history.chain)
    monkeypatch.setattr(updater, "latest_tip", moving)
    for cycle in range(4):
        stage_world.events.clear()
        stage_world.state["commit"] = official_history.chain[2 * cycle]
        moving.reads = 2 * cycle + 1     # official develop is already past what was staged
        assert updater.activate_service_stage(stage_world.root, log=lambda m: None) is True, cycle
        assert stage_world.events == ["switch", "defer"]


def test_ancestry_that_cannot_be_proven_still_starves_closed(stage_world, official_history, monkeypatch):
    """Exact-tip-only behaviour (the pre-fix rule) never activates a moving tip; the fix needs proof."""
    moving = MovingTip(official_history.chain)
    monkeypatch.setattr(updater, "latest_tip", moving)
    monkeypatch.setattr(updater, "official_ancestor", lambda *a, **kw: False)
    for cycle in range(6):
        stage_world.state["commit"] = moving()
        assert updater.activate_service_stage(stage_world.root, log=lambda m: None) is False
    assert stage_world.events == []


def test_rewritten_or_unknown_history_is_never_activated(stage_world, official_history, monkeypatch):
    lines = []
    stage_world.state["latest"] = official_history.chain[-1]
    for unofficial in (official_history.side, "d" * 40):      # not an ancestor / unknown object
        stage_world.state["commit"] = unofficial
        assert updater.activate_service_stage(stage_world.root, log=lines.append) is False
    assert _reasons(lines) == ["not_official_ancestor"]
    assert stage_world.events == []


def test_a_newer_than_official_candidate_is_refused(stage_world, official_history):
    stage_world.state["commit"] = official_history.chain[-1]
    stage_world.state["latest"] = official_history.chain[3]    # candidate is descendant, not ancestor
    assert updater.activate_service_stage(stage_world.root, log=lambda m: None) is False
    assert stage_world.events == []


def test_ancestry_proof_failures_are_closed(official_history, monkeypatch, tmp_path):
    chain = official_history.chain
    assert updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], chain[0])
    assert updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], chain[5])
    assert not updater.official_ancestor(tmp_path, tmp_path / "s", chain[5], chain[0])
    assert not updater.official_ancestor(tmp_path, tmp_path / "s", "nothex", chain[5])
    assert not updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], None)

    def broken(*a, **kw):
        raise updater.StageError("cache unavailable")
    monkeypatch.setattr(updater, "_sync_cache", broken)
    assert not updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], chain[5])


def test_only_full_commit_ids_are_ancestry_candidates(official_history, tmp_path):
    chain = official_history.chain
    for notsha in (chain[0][:12], "develop~11", "refs/heads/develop~11", "side~1", "-h", chain[0] + "\n"):
        assert not updater.official_ancestor(tmp_path, tmp_path / "s", notsha, chain[-1]), notsha
        assert not updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], notsha), notsha


def test_equal_tip_needs_no_cache_or_network(monkeypatch, tmp_path):
    def unreachable(*a, **kw):
        raise AssertionError("an identical tip must not consult the cache or network")
    monkeypatch.setattr(updater, "_sync_cache", unreachable)
    monkeypatch.setattr("managed_fetch.is_forward", unreachable)
    assert updater.official_ancestor(tmp_path, tmp_path / "s", TIP, TIP) is True


@pytest.mark.parametrize("failure", [
    updater.StageError("cache unavailable"), subprocess.TimeoutExpired("git", 15),
    subprocess.CalledProcessError(128, "git"), OSError("offline"),
])
def test_cache_failure_never_falls_back_to_a_weaker_proof(failure, official_history, monkeypatch, tmp_path):
    chain = official_history.chain
    monkeypatch.setattr("managed_fetch.is_forward", lambda *a, **kw: True)   # a lenient fallback would say yes

    def broken(*a, **kw):
        raise failure
    monkeypatch.setattr(updater, "_sync_cache", broken)
    assert updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], chain[5]) is False


def test_without_git_the_remote_forward_walk_decides(official_history, monkeypatch, tmp_path):
    chain, calls = official_history.chain, []

    def no_git(*a, **kw):
        raise FileNotFoundError("Git is unavailable")
    monkeypatch.setattr(updater, "_sync_cache", no_git)
    for answer in (False, True):
        monkeypatch.setattr("managed_fetch.is_forward",
                            lambda tip, current, answer=answer, **kw: calls.append((tip, current)) or answer)
        assert updater.official_ancestor(tmp_path, tmp_path / "s", chain[0], chain[5]) is answer
    assert calls == [(chain[0], chain[5])] * 2


def test_archive_stage_is_decided_by_the_forward_walk_not_the_cache(official_history, monkeypatch, tmp_path):
    """The bounded walk decides a positive answer; the private mirror only recovers (#4901)."""
    import managed_fetch
    chain, walk, mirrors = official_history.chain, [], []
    stage = tmp_path / "archive"
    (stage / managed_fetch.MARKER).parent.mkdir(parents=True)
    (stage / managed_fetch.MARKER).write_text("x")
    monkeypatch.setattr(updater, "_sync_cache",
                        lambda *a, **kw: mirrors.append("cache") or tmp_path)

    def answer(value):
        monkeypatch.setattr("managed_fetch.is_forward",
                            lambda tip, current, value=value, **kw: walk.append((tip, current)) or value)

    answer(True)      # a walk that proves ancestry is final: no mirror is refreshed
    assert updater.official_ancestor(tmp_path, stage, chain[0], chain[5]) is True
    assert walk == [(chain[0], chain[5])] and mirrors == []
    # Exact-commit ancestry is memoised once proven (#6947); forget it to test the refusal.
    monkeypatch.setattr(updater, "_FORWARD_PROVEN", set())
    # An inconclusive walk may only be recovered once from the private official
    # mirror; here it holds no objects at all, so the refusal still stands.
    answer(False)
    assert updater.official_ancestor(tmp_path, stage, chain[0], chain[5]) is False
    assert walk == [(chain[0], chain[5])] * 2 and mirrors == ["cache"]


def test_unprovable_ancestry_refuses_activation_without_side_effects(stage_world, official_history, monkeypatch):
    lines = []
    stage_world.state["commit"], stage_world.state["latest"] = official_history.chain[0], official_history.chain[5]
    for failure in (subprocess.TimeoutExpired("git", 15), OSError("offline"), updater.StageError("x")):
        def broken(*a, failure=failure, **kw):
            raise failure
        monkeypatch.setattr(updater, "_sync_cache", broken)
        monkeypatch.setattr("managed_fetch.is_forward", lambda *a, **kw: True)
        assert updater.activate_service_stage(stage_world.root, log=lines.append) is False
    assert _reasons(lines) == ["not_official_ancestor"] and stage_world.events == []


def test_unavailable_log_never_changes_the_bounce_decision(gate, monkeypatch):
    import error_log

    def broken(message, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(error_log, "log", broken)
    runner = _runner(Clock(), busy=lambda: True)
    assert runner.check()["bounce_blocked"] == "admission_busy"


@pytest.mark.parametrize("phase", ["install", "defer"])
@pytest.mark.parametrize("failure", [OSError("disk"), RuntimeError("journal"),
                                     subprocess.TimeoutExpired("probe", 1)])
def test_activation_exception_reconciles_exact_candidate_before_return(stage_world, monkeypatch, phase, failure):
    calls = []

    def install(root, stage, tip, *, log):
        calls.append(("install", root, tip))
        if phase == "install":
            raise failure
        return True

    def defer(root, tip, *, log):
        calls.append(("defer", root, tip))
        raise failure

    def rollback(root, tip, *, log):
        calls.append(("rollback", root, tip))
        return True

    monkeypatch.setattr(updater, "install_generation", install)
    monkeypatch.setattr(updater, "defer_managed_switch", defer)
    monkeypatch.setattr(updater, "rollback_managed_switch", rollback)
    lines = []
    assert updater.activate_service_stage(stage_world.root, log=lines.append) is False
    expected = ["install", "rollback"] if phase == "install" else ["install", "defer", "rollback"]
    assert calls == [(action, stage_world.root, TIP) for action in expected]
    assert _reasons(lines) == ["error"]


def test_pre_admission_exception_never_requests_rollback(stage_world, monkeypatch):
    def fail(*args):
        raise OSError("admission evidence unavailable")

    monkeypatch.setattr(updater, "latest_tip", fail)
    lines = []
    assert updater.activate_service_stage(stage_world.root, log=lines.append) is False
    assert stage_world.events == []
    assert _reasons(lines) == ["error"]
