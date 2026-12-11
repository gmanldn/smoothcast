"""Home-screen update status wording and safe actions (#2285)."""
from __future__ import annotations

import portal_update_install as pui
import portal_update_status as pus

STATES = ("idle", "checking", "current", "available", "waiting", "updating", "restarting",
          "failed", "blocked")


def test_every_runner_state_has_words_and_at_most_one_safe_action():
    for state in STATES:
        block = pus.home_status({"state": state, "message": "x"}, can_start=True)
        assert block["state"] == state and block["headline"] and block["tone"]
        assert block["action"] in (None, "check", "update")
        assert bool(block["action"]) == bool(block["action_label"])


def test_downloaded_is_never_described_as_an_update_running():
    for state in ("waiting", "available"):
        block = pus.home_status({"state": state}, can_start=True)
        assert "Installing" not in block["headline"] and block["state"] == state
    assert pus.home_status({"state": "waiting"}, can_start=True)["action"] == "check"
    assert pus.home_status({"state": "waiting"}, can_start=False)["action"] is None


def test_only_the_host_gets_an_action_everyone_gets_the_status():
    snap = {"state": "available", "message": "2 newer changes ready to install."}
    host = pus.home_status(snap, can_start=True)
    guest = pus.home_status(snap, can_start=False)
    assert host["action"] == "update" and "restart" in host["action_label"].lower()
    assert guest["action"] is None and guest["action_label"] == ""
    assert guest["headline"] == host["headline"] and guest["detail"] == host["detail"]


def test_restart_is_mentioned_only_when_one_is_needed():
    none = pus.home_status({"state": "available", "restart_scope": "none"}, can_start=True)
    core = pus.home_status({"state": "available", "restart_scope": "core"}, can_start=True)
    unknown = pus.home_status({"state": "available"}, can_start=True)
    assert none["restarts"] is False and none["action_label"] == ""
    # #1976: a determined "none" scope is applied in the background, so the page
    # must offer no control at all - and say so truthfully.
    assert none["action"] is None
    assert "applies automatically" in none["detail"].lower()
    assert "restart" not in none["headline"].lower()
    assert core["restarts"] is True and unknown["restarts"] is True
    # core and unknown keep today's actionable button.
    assert core["action"] == "update" and unknown["action"] == "update"
    assert pus.home_status({"state": "current"}, can_start=True)["restarts"] is False


def test_candidate_identity_is_shown_and_untrusted_text_is_bounded():
    block = pus.home_status({"state": "available", "candidate_label": "v2.9.4+gabc123",
                             "message": "a\n" + "b" * 1000}, can_start=True)
    assert block["headline"] == "Update v2.9.4+gabc123 is ready"
    assert "\n" not in block["detail"] and len(block["detail"]) <= 240


def test_garbage_snapshots_degrade_to_unknown_instead_of_raising():
    for bad in (None, "x", 3, {}, {"state": "exploded"}, {"state": ["x"]}):
        block = pus.home_status(bad, can_start=True)
        assert block["state"] == "idle" and block["action"] == "check"


def test_a_detail_that_repeats_the_headline_is_dropped():
    same = pus.home_status({"state": "current", "message": "SmoothCast is up to date."}, can_start=True)
    assert same["headline"] == "SmoothCast is up to date" and same["detail"] == ""
    ready = pus.home_status({"state": "available", "candidate_label": "2.5.200",
                             "message": "Update 2.5.200 is ready"}, can_start=True)
    assert ready["headline"] == "Update 2.5.200 is ready" and ready["detail"] == ""
    other = pus.home_status({"state": "current", "message": "Checked 2 minutes ago."}, can_start=True)
    assert other["detail"] == "Checked 2 minutes ago."


def test_blocked_reads_as_something_to_fix_not_as_unavailable():
    block = pus.home_status({"state": "blocked", "message": "This checkout has local changes."}, can_start=True)
    assert block["headline"] == "Updates need attention" and block["tone"] == "warn"
    assert block["detail"] == "This checkout has local changes." and block["action"] is None


def test_install_status_reports_staged_restart_and_settings(tmp_path, monkeypatch):
    import update_facts
    real = update_facts.facts_for_preferences
    stage = tmp_path / "s"
    commit = "a" * 40
    (stage / commit[:12]).mkdir(parents=True)
    (stage / "staged.json").write_text(
        '{"commit": "%s", "qualified": true, "restart_scope": {"scope": "core"}}' % commit)
    monkeypatch.setattr(update_facts, "facts_for_preferences",
                        lambda cfg, **kw: real(cfg, stage_root=stage, **kw))
    out = pui.install_status({"update_channel": "develop", "check_release_updates": True}, tmp_path)
    assert out["available"] and out["settings"]["check_release_updates"] is True
    assert out["state"] in ("ready", "unconfirmed") and out["headline"]
    if out["state"] == "ready":
        assert out["restart_needed"] is True
        assert out["headline"] == "Update ready"
        assert "Restart to activate" in out["detail"]


def test_install_status_degrades_on_bad_input_and_defaults_settings():
    out = pui.install_status(None, "/nonexistent-root")
    assert out["settings"] == {"channel": "develop", "check_release_updates": False,
                               "channels": ["develop", "main"]}
    out = pui.install_status({"update_channel": "evil"}, "/nonexistent-root")
    assert out["settings"]["channel"] == "develop"


def test_install_status_never_raises_when_facts_fail(monkeypatch):
    import update_facts
    monkeypatch.setattr(update_facts, "facts_for_preferences",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert pui.install_status({}, "/x")["available"] is False


def test_live_blocker_overrides_offline_restart_recommendation():
    staged = {"available": True, "state": "ready", "restart_needed": True,
              "headline": "Restart now", "settings": {"channel": "develop"}}
    for state in ("blocked", "failed", "unavailable", "waiting"):
        live = {"state": state, "message": "Repair the registered installation."}
        result = pus.reconcile_install_status(staged, live)
        assert result["state"] == "fault" and not result["restart_needed"]
        assert result["detail"] == live["message"]
        assert result["settings"] == staged["settings"]
    assert pus.reconcile_install_status(staged, {"state": "available"}) == staged
    current = pus.reconcile_install_status(staged, {"state": "current", "message": "SmoothCast is up to date."})
    assert current["state"] == "current" and current["restart_needed"] is False
    assert current["tone"] == "ok" and "restart" not in current["headline"].lower()
    assert current["settings"] == staged["settings"]
    retained = pus.reconcile_install_status(staged, {"state": "available", "discovery_failed": True})
    assert retained["restart_needed"] is False and retained["tone"] == "warn"
    assert "check again" in retained["headline"] and retained["settings"] == staged["settings"]
    assert staged["restart_needed"]


def test_update_rechecks_are_coalesced_and_waiting_is_not_terminal(monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    requests = []
    runner = SimpleNamespace(check=lambda: None)
    now = [100.0]

    def submit(kind, scope, work):
        result = Future()
        requests.append((result, work))
        return result

    runtime = SimpleNamespace(scope=lambda **kw: None, submit=submit)

    def schedule(state, *, manual=False):
        return pus.schedule_check(runner, {"state": state}, manual=manual,
                                  clock=lambda: now[0], runtime=runtime)

    assert schedule("idle")
    assert not schedule("idle")
    assert not schedule("waiting", manual=True)
    requests[0][0].set_result(None)
    now[0] += 59
    assert not schedule("waiting")
    now[0] += 1
    assert schedule("waiting")
    requests[1][0].set_result(None)
    assert not schedule("failed")
    assert schedule("waiting", manual=True)
    requests[2][0].set_result(None)
    now[0] += 300
    for state in ("checking", "updating", "restarting", "blocked", "unavailable"):
        assert not schedule(state)
    assert schedule("current")
    assert len(requests) == 4


def test_queue_refusal_does_not_permanently_suppress_check(monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    runner = SimpleNamespace(check=lambda: None)
    results = iter([None, Future()])
    runtime = SimpleNamespace(scope=lambda **kw: None, submit=lambda *a: next(results))
    assert not pus.schedule_check(runner, {"state": "idle"}, runtime=runtime)
    assert pus.schedule_check(runner, {"state": "idle"}, runtime=runtime)


def test_current_build_rechecks_at_30_seconds_but_ready_candidate_is_stable(monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    now = [0.0]
    calls = []

    def submit(*args):
        future = Future()
        future.set_result(None)
        calls.append(future)
        return future

    runtime = SimpleNamespace(scope=lambda **kw: None, submit=submit)
    runner = SimpleNamespace(check=lambda: None)

    def check(state):
        return pus.schedule_check(runner, {"state": state}, clock=lambda: now[0],
                                  runtime=runtime)

    assert check("current")
    now[0] = 29
    assert not check("current")
    now[0] = 30
    assert check("current")
    now[0] = 329
    assert not check("available")
    now[0] = 330
    assert check("available")
    assert len(calls) == 3


def test_service_deferred_and_paused_are_not_activation_faults():
    staged = {"state": "ready", "restart_needed": True}
    for state, expected in (("deferred", "awaiting_idle"), ("paused", "off")):
        result = pus.reconcile_install_status(staged, {"state": state, "message": "Service owns activation"})
        assert result["state"] == expected and result["tone"] == "info"
        assert not result["restart_needed"]
        assert result["detail"] == "Service owns activation"
    assert staged["restart_needed"]


def test_deferred_update_rechecks_promptly_once_idle_without_bypassing_inflight(monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    now, jobs = [0.0], []
    runner = SimpleNamespace(check=lambda: None)

    def submit(*args):
        jobs.append(Future())
        return jobs[-1]

    runtime = SimpleNamespace(scope=lambda **kw: None, submit=submit)

    def check(casting):
        return pus.schedule_check(runner, {"state": "deferred", "casting": casting},
                                  clock=lambda: now[0], runtime=runtime)

    assert check(True)
    now[0] = 10
    assert not check(False)  # previous check still in flight
    jobs[-1].set_result(None)
    assert not check(True)  # keep backoff while playback active
    assert check(False)  # idle candidate advances at next service tick
    jobs[-1].set_result(None)
    now[0] = 19
    assert not check(False)
    now[0] = 20
    assert check(False)


def test_expired_queued_check_is_cancelled_and_replaced_but_running_check_is_not():
    from concurrent.futures import Future
    from types import SimpleNamespace
    now, jobs = [0.0], []
    runner = SimpleNamespace(check=lambda: None)

    def submit(*args):
        jobs.append(Future())
        return jobs[-1]

    runtime = SimpleNamespace(scope=lambda **kw: None, submit=submit)

    def request():
        return pus.request_check(runner, {"state": "deferred"}, manual=True,
                                 clock=lambda: now[0], runtime=runtime)

    assert request() == "scheduled"
    now[0] = 119
    assert request() == "in_progress"
    now[0] = 120
    assert request() == "scheduled"
    assert jobs[0].cancelled()
    assert jobs[1].set_running_or_notify_cancel()
    now[0] = 241
    assert request() == "overdue"
    assert len(jobs) == 2 and not jobs[1].cancelled()
    jobs[1].set_result(None)
    assert request() == "scheduled"
    assert len(jobs) == 3


def test_manual_admission_distinguishes_refused_executor_and_ineligible_state():
    from types import SimpleNamespace
    runtime = SimpleNamespace(scope=lambda **kw: None, submit=lambda *args: None)
    runner = SimpleNamespace(check=lambda: None)
    assert pus.request_check(runner, {"state": "idle"}, manual=True, runtime=runtime) == "unavailable"
    assert pus.request_check(runner, {"state": "restarting"}, manual=True, runtime=runtime) == "ineligible"
    assert pus.request_check(runner, {"state": "checking"}, manual=True, runtime=runtime) == "in_progress"


def test_restart_free_staged_candidate_does_not_raise_offline_restart_flag(monkeypatch):
    import update_facts
    from update_status import UpdateFacts
    facts = UpdateFacts(running_commit="a" * 40, active_commit="a" * 40,
                        candidate="b" * 40, staged_commit="b" * 40,
                        checks_enabled=True, phase="staged", pinned=True,
                        qualified=True, restart_scope="none")
    from dataclasses import replace
    monkeypatch.setattr(update_facts, "facts_for_preferences",
                        lambda *a, **kw: replace(facts, playing=kw["playing"]))
    for playing in (False, True):
        status = pui.install_status({}, "/unused", playing=playing)
        assert status["available"] and status["state"] == "settlement_pending"
        assert status["restart_needed"] is False and status["tone"] == "info"


def test_retained_failed_discovery_retries_earlier_without_overlap(monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    now = [0.0]
    calls = []
    def submit(*args):
        future = Future()
        calls.append(future)
        return future
    runtime = SimpleNamespace(scope=lambda **kw: None, submit=submit)
    runner = SimpleNamespace(check=lambda: None)
    def check(failed):
        return pus.request_check(runner, {"state": "available", "discovery_failed": failed},
                                 clock=lambda: now[0], runtime=runtime)
    assert check(True) == "scheduled"
    now[0] = 60
    assert check(True) == "in_progress"
    calls[0].set_result(None)
    now[0] = 59
    assert check(True) == "backoff"
    now[0] = 60
    assert check(False) == "backoff"
    assert check(True) == "scheduled"
    assert len(calls) == 2


def test_candidate_discovery_fence_is_consistent_across_standalone_and_supervisor():
    staged = {"available": True, "state": "ready", "restart_needed": True}
    for state in ("available", "deferred"):
        for failed, checking in ((True, False), (False, True), (True, True)):
            snap = {"state": state, "target_version": "2.8.0", "restart_scope": "none",
                    "discovery_failed": failed, "rechecking": checking,
                    "message": "Restart when playback finishes."}
            for host in (True, False):
                home = pus.home_status(snap, can_start=host)
                assert home["action"] == ("check" if host and not checking else None)
                assert not home["restarts"]
                assert home["busy"] is checking
                assert "check" in (home["headline"] + home["detail"]).lower()
                assert "restart" not in home["detail"].lower()
            install = pus.reconcile_install_status(staged, snap)
            assert install["restart_needed"] is False
            assert "check" in (install["headline"] + install["detail"]).lower()
            assert staged["restart_needed"] is True
