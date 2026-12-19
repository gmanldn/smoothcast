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


def test_update_runner_facade_reexports_the_canonical_classes():
    """#4307: the facade briefly shadowed its own imports with stale copies.

    Splitting the retry/idle wrappers into their own modules (Refs #4123) left the
    old class bodies behind in ``portal_update_runner``, so the local definitions
    silently shadowed the imported ones and the daemon wired the wrong type. Class
    identity, not the printed name, is the contract; a name check would pass.
    """
    import portal_persistent_update
    import update_runner_wrappers

    assert portal_update_runner.PersistentStageRunner is portal_persistent_update.PersistentStageRunner
    assert portal_update_runner.IdleDaemonRunner is update_runner_wrappers.IdleDaemonRunner
    assert portal_update_runner.RetryableInitRunner is update_runner_wrappers.RetryableInitRunner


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
    runner = SimpleNamespace(tip="e" * 40, snapshot=lambda: {"state": "available", "target_version": "v2.6.310",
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
    # A click arms the idle restart (#3987); it never applies or restarts by itself.
    result = wrapped.apply(confirmed=True)
    assert result["restarted"] is False and result["armed"] is True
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


def test_failed_exit_releases_only_unused_restart_claim(monkeypatch):
    import update_admission

    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    tip = "c" * 40
    inner = SimpleNamespace(tip=tip, check=lambda: None, snapshot=lambda: {"state": "available"})
    claims = set()
    attempts = []

    def claim(revision):
        if revision in claims:
            return False
        claims.add(revision)
        return True

    def quit_app():
        attempts.append("exit")
        if len(attempts) == 1:
            raise RuntimeError("Transfer started at the final fence")

    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: False, quit_app=quit_app,
        bounce=claim, release_bounce=claims.remove, min_uptime=0)
    assert runner.check()["state"] == "deferred"
    assert not claims
    assert runner.check()["state"] == "restarting"
    assert claims == {tip}
    assert attempts == ["exit", "exit"]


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


def test_external_cast_allows_automatic_webui_bounce(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    owner = headless_owner.HeadlessOwner()
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=SimpleNamespace())
    stop = threading.Event()
    args = {}

    def build(cfg, **kw):
        args.update(kw)
        return SimpleNamespace(snapshot=lambda: {"state": "available"})

    portal_update_runner.attach_daemon(hosted, owner, stop, {}, root=tmp_path, build=build)
    assert not args["busy"]()
    owner.external.observe("TV", {"player_state": "PLAYING", "current_time": 12,
                                   "duration": 90}, ours=False)
    assert owner.external.active()
    assert not args["busy"]()
    args["quit_app"]()
    assert stop.is_set()
    assert owner.external.active()


def _wired_persistent_runner(monkeypatch, tmp_path, *, server=None, prepare=None, min_uptime=0):
    """The real daemon wiring (owner, external observer, transfers) around a real PersistentStageRunner."""
    import update_admission

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    owner = headless_owner.HeadlessOwner()
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}), server=server or SimpleNamespace())
    stop = threading.Event()
    bounced = []
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})

    def build(cfg, **kw):
        return portal_update_runner.PersistentStageRunner(
            inner, lambda: True, busy=kw["busy"], quit_app=kw["quit_app"], prepare=prepare,
            bounce=lambda tip: bounced.append(tip) or True, min_uptime=min_uptime)

    portal_update_runner.attach_daemon(hosted, owner, stop, {}, root=tmp_path, build=build)
    return owner, stop, bounced, hosted.server.update_runner.runner


def test_active_cast_is_never_bounced_by_the_update_path(monkeypatch, tmp_path):
    """Every busy source blocks the bounce; the daemon is never told to exit and keeps accepting commands."""
    transfers = [False]
    server = SimpleNamespace(uploads=SimpleNamespace(transfers_active=lambda: transfers[0]))
    owner, stop, bounced, runner = _wired_persistent_runner(monkeypatch, tmp_path, server=server)
    sources = {
        "owned load or playback": (lambda: owner._load_idle.clear(), lambda: owner._load_idle.set()),
        "room transfer": (lambda: transfers.__setitem__(0, True), lambda: transfers.__setitem__(0, False)),
    }
    for name, (begin, end) in sources.items():
        begin()
        for _ in range(3):  # repeated checks and a user click all stay deferred
            assert runner.check()["state"] == "deferred", name
            assert runner.apply(confirmed=True)["restarted"] is False, name
        assert not bounced and not stop.is_set(), name
        assert not owner._closing, name  # new commands are still admitted
        end()
    assert runner.check()["state"] == "restarting"  # only once idle
    assert bounced == ["c" * 40] and stop.is_set()


def test_background_check_restarts_with_external_playback_still_active(monkeypatch, tmp_path):
    owner, stop, bounced, runner = _wired_persistent_runner(monkeypatch, tmp_path)
    owner.external.observe("TV", {"player_state": "PLAYING", "current_time": 12,
                                   "duration": 90}, ours=False)

    assert owner.external.active()
    assert runner.check()["state"] == "restarting"
    assert bounced == ["c" * 40] and stop.is_set()
    assert owner.stop_for_shutdown(timeout=0)
    assert owner.external.active()


def test_unreadable_busy_probe_counts_as_casting(monkeypatch):
    import update_admission

    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    calls = []

    def broken():
        raise OSError("probe unavailable")

    inner = SimpleNamespace(tip="d" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=broken, bounce=lambda tip: calls.append(tip) or True,
        quit_app=lambda: calls.append("quit"), min_uptime=0)
    snap = runner.check()
    assert snap["state"] == "deferred" and snap["casting"] is True
    assert not calls


def test_update_preparation_never_runs_while_casting(monkeypatch, tmp_path):
    prepared = []
    owner, stop, bounced, runner = _wired_persistent_runner(
        monkeypatch, tmp_path, prepare=lambda tip: prepared.append(tip) or True)
    owner._load_idle.clear()
    runner.check()
    assert not prepared and not bounced and not stop.is_set()
    owner._load_idle.set()
    runner.check()
    assert prepared == ["c" * 40] and bounced == ["c" * 40]
