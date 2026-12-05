"""Headless WebUI update wiring, with no real network, installer or daemon exit."""
from pathlib import Path
from types import SimpleNamespace
import threading
import sys

import headless_owner
import portal_update_http
import portal_update_runner
import portal_update_status


def test_attach_installed_daemon_and_fence_shutdown(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    owner = headless_owner.HeadlessOwner()
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    stop = threading.Event()
    args = {}

    def build(cfg, **kw):
        args.update(kw)
        return SimpleNamespace(snapshot=lambda: {"state": "current"},
                               check=lambda: {"state": "current"})

    portal_update_runner.attach_daemon(hosted, owner, stop, {}, root=tmp_path, build=build)
    assert hosted.server.update_runner.snapshot()["state"] == "current"
    assert args["idle_only"] is True
    assert not args["busy"]()
    args["quit_app"]()
    assert stop.is_set()
    assert owner.handle("queue.add", {"media": "/m/a.wav"})["reason"] == "closing"


def test_daemon_update_reservation_refuses_busy_owner():
    owner = headless_owner.HeadlessOwner()
    owner._load_idle.clear()
    assert owner.update_busy()
    assert not owner.reserve_idle_update_shutdown()
    owner._load_idle.set()
    assert owner.room.command({"kind": "claim", "key": "c", "owner": "core"})["ok"]
    assert owner.room.command({"kind": "play", "key": "p", "owner": "core", "item": "/a"})["ok"]
    assert owner.update_busy()
    assert not owner.reserve_idle_update_shutdown()


def test_daemon_runner_never_confirms_interruption():
    calls = []
    def apply(*, confirmed):
        calls.append(confirmed)
        return {"ok": False, "needs_confirmation": True}
    runner = portal_update_runner.IdleDaemonRunner(SimpleNamespace(apply=apply))
    assert not runner.apply(confirmed=True)["ok"]
    assert calls == [False]


def test_isolated_daemon_does_not_attach_or_start_checks(monkeypatch):
    hosted = SimpleNamespace(server=SimpleNamespace())
    portal_update_runner.attach_daemon(hosted, None, None, {"SMOOTHCAST_TEST_CONTEXT": "1"},
                                       root=Path("/unused"))
    assert not hasattr(hosted.server, "update_runner")
    monkeypatch.setenv("SMOOTHCAST_TEST_CONTEXT", "1")
    assert not portal_update_status.start_first_check(object(), {"state": "idle"})


def test_lan_host_session_can_update_but_guest_cannot():
    server = SimpleNamespace(_session_key=lambda token: token,
                             session_key_is_host=lambda key: key == "host")
    handler = SimpleNamespace(server=server, client_address=("192.168.1.20", 1234),
                              _cookie_token=lambda: "host")
    assert portal_update_http._is_host(handler)
    handler._cookie_token = lambda: "guest"
    assert not portal_update_http._is_host(handler)


def test_retry_initialization_only_after_explicit_check():
    calls = []

    class Ready:
        def snapshot(self):
            return {"state": "available", "can_update": True}

        def check(self):
            calls.append("check")
            return self.snapshot()

        def apply(self, *, confirmed=False):
            calls.append("apply")
            return {"ok": True}

    outcomes = iter([portal_update_runner.RetryableInitRunner("develop", "still missing", None), Ready()])
    runner = portal_update_runner.RetryableInitRunner("develop", "ModuleNotFoundError: setup", lambda: next(outcomes))
    assert runner.snapshot()["state"] == "failed"
    assert not runner.apply()["ok"]
    assert calls == []
    assert "still missing" in runner.check()["message"]
    assert runner.check()["state"] == "available"
    assert runner.apply()["ok"]
    assert calls == ["check", "apply"]


def test_portable_cache_cannot_be_an_installed_update_target(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    root = tmp_path / "portable" / "trees" / ("a" * 12)
    root.mkdir(parents=True)
    assert portal_update_runner.is_portable_root(root, {})
    assert portal_update_runner.is_portable_root(tmp_path, {"SMOOTHCAST_PORTABLE_TREE": str(tmp_path)})
    assert not portal_update_runner.is_portable_root(tmp_path, {"SMOOTHCAST_PORTABLE_TREE": str(root)})

    def never_build(*args, **kwargs):
        raise AssertionError("temporary cache must never receive installed updater")

    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    portal_update_runner.attach_daemon(hosted, None, None, {}, root=root, build=never_build)
    runner = hosted.server.update_runner
    assert runner.snapshot()["state"] == "blocked"
    assert "temporary portable cache" in runner.snapshot()["message"]
    assert "sc.py" in runner.snapshot()["message"]
    assert not runner.apply()["ok"]


def test_persistent_runner_checks_only_with_consent_and_never_restarts():
    calls = []
    enabled = [False]
    runner = SimpleNamespace(snapshot=lambda: {"state": "available", "target_version": "v2.6.310",
                                               "can_update": True},
                             check=lambda: calls.append("check"),
                             apply=lambda **kw: calls.append("apply"))
    wrapped = portal_update_runner.IdleDaemonRunner(
        portal_update_runner.PersistentStageRunner(runner, lambda: enabled[0]))
    assert wrapped.service_owned
    assert wrapped.check()["state"] == "paused"
    assert not calls
    enabled[0] = True
    snapshot = wrapped.check()
    assert snapshot["state"] == "deferred" and not snapshot["can_update"]
    assert snapshot["target_version"] == "v2.6.310"
    assert portal_update_status.home_status(snapshot, can_start=True)["action"] == "check"
    assert not wrapped.apply(confirmed=True)["ok"]
    assert calls == ["check"]


def test_daemon_update_waits_for_an_in_flight_link_download(monkeypatch, tmp_path):
    """An idle owner is not an idle room: a running acquisition must not be restarted away (#588)."""
    import link_acquisition
    monkeypatch.setattr(sys, "platform", "linux")
    owner = headless_owner.HeadlessOwner()
    row = {"stage": "downloading"}
    jobs = SimpleNamespace(snapshot=lambda: [row])
    uploads = SimpleNamespace(transfers_active=lambda: False)
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}),
                             server=SimpleNamespace(link_jobs=jobs, uploads=uploads))
    stop, args = threading.Event(), {}

    def build(cfg, **kw):
        args.update(kw)
        return SimpleNamespace(snapshot=lambda: {"state": "current"}, check=lambda: {})

    portal_update_runner.attach_daemon(hosted, owner, stop, {}, root=tmp_path, build=build)
    assert args["busy"]()
    try:
        args["quit_app"]()
    except RuntimeError:
        pass
    assert not stop.is_set() and owner.handle("queue.add", {"media": "/m/a.wav"})["accepted"]
    row["stage"] = "ready"
    assert row["stage"] in link_acquisition.TERMINAL and not args["busy"]()
    uploads.transfers_active = lambda: True
    assert args["busy"]()
    uploads.transfers_active = lambda: False
    args["quit_app"]()
    assert stop.is_set()


def test_persistent_init_failure_keeps_background_retry_eligibility():
    ready = SimpleNamespace(service_owned=True, check=lambda: {"state": "current"},
                            snapshot=lambda: {"state": "current"})
    attempts = iter([portal_update_runner.RetryableInitRunner("develop", "still missing", None),
                     ready])
    retry = portal_update_runner.RetryableInitRunner(
        "develop", "initial failure", lambda: next(attempts), service_owned=True)
    runner = portal_update_runner.IdleDaemonRunner(retry)
    assert runner.service_owned
    assert runner.check()["state"] == "failed"
    assert runner.service_owned
    assert runner.check()["state"] == "current"
    assert runner.service_owned


def test_persistent_update_bounces_only_after_idle_admission(monkeypatch):
    import update_admission

    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    busy = [True]
    calls = []
    inner = SimpleNamespace(tip="a" * 40, check=lambda: None,
                            snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: busy[0],
        bounce=lambda tip: calls.append(tip) or True,
        quit_app=lambda: calls.append("quit"), min_uptime=0)
    assert runner.check()["state"] == "deferred"
    assert not calls
    busy[0] = False
    assert runner.check()["state"] == "restarting"
    assert calls == ["a" * 40, "quit"]
    assert runner.check()["state"] == "restarting"
    assert not gate.reserve(lambda: False)
    gate.release()


def test_persistent_update_failed_exit_releases_admission(monkeypatch):
    import update_admission

    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    inner = SimpleNamespace(tip="a" * 40, check=lambda: None,
                            snapshot=lambda: {"state": "available"})

    def fail():
        raise RuntimeError("playback won race")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False,
        bounce=lambda tip: True, quit_app=fail, min_uptime=0)
    assert runner.check()["state"] == "deferred"
    assert gate.reserve(lambda: False)
    gate.release()


def test_persistent_update_bounces_at_most_once_per_two_minutes_of_uptime(monkeypatch):
    """Owner ruling 2026-12-05: a restarted service stays up >= 120 s before the next bounce."""
    import update_admission

    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    now = [1000.0]
    calls = []
    inner = SimpleNamespace(tip="b" * 40, check=lambda: None,
                            snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False,
        bounce=lambda tip: calls.append(tip) or True,
        quit_app=lambda: calls.append("quit"), clock=lambda: now[0])
    assert portal_update_runner.PersistentStageRunner.MIN_UPTIME_S == 120.0
    now[0] += 119.0
    assert runner.check()["state"] == "deferred"
    assert not calls and gate.reserve(lambda: False)  # admission was never taken
    gate.release()
    now[0] += 1.0
    assert runner.check()["state"] == "restarting"
    assert calls == ["b" * 40, "quit"]


def test_persistent_equivalent_update_never_bounces_during_playback(monkeypatch):
    import update_admission
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    calls = []
    state = {"state": "available"}
    inner = SimpleNamespace(tip="a" * 40, check=lambda: None, snapshot=lambda: dict(state))
    def settle(tip):
        calls.append(tip)
        state["state"] = "current"  # stands for the confirmed process-bound receipt
        return True
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, settle=settle, busy=lambda: True,
        bounce=lambda _: calls.append("bounce"), quit_app=lambda: calls.append("quit"))
    assert runner.check()["state"] == "current"
    assert calls == ["a" * 40]
    assert gate.reserve(lambda: False)
    gate.release()


def test_failed_equivalence_does_not_fall_through_to_bounce(monkeypatch):
    import update_admission
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    calls = []
    inner = SimpleNamespace(tip="b" * 40, check=lambda: None,
                            snapshot=lambda: {"state": "available"})
    def fail(_):
        raise RuntimeError("lost proof")
    for settle in (lambda _: False, fail):
        runner = portal_update_runner.PersistentStageRunner(
            inner, lambda: True, settle=settle, busy=lambda: False,
            bounce=lambda _: calls.append("bounce") or True,
            quit_app=lambda: calls.append("quit"), min_uptime=0)
        assert runner.check()["state"] == "deferred"
    assert not calls
    assert gate.reserve(lambda: False)
    gate.release()


def test_core_change_retains_idle_bounce_and_coalesces_nested_check(monkeypatch):
    import update_admission
    gate = update_admission.Admission()
    monkeypatch.setattr(update_admission, "shared", gate)
    calls = []
    inner = SimpleNamespace(tip="c" * 40, check=lambda: calls.append("check"),
                            snapshot=lambda: {"state": "available"})
    def classify(_):
        calls.append("classify")
        assert runner.check()["state"] == "deferred"
        return None
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, settle=classify, busy=lambda: False,
        bounce=lambda _: calls.append("bounce") or True,
        quit_app=lambda: calls.append("quit"), min_uptime=0)
    assert runner.check()["state"] == "restarting"
    assert calls == ["check", "classify", "bounce", "quit"]
    gate.release()
