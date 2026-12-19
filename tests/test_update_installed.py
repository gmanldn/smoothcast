import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import update_installed as U  # noqa: E402

TIP = "a" * 40


def make(*, running="b" * 40, latest=TIP, stage_error=None, busy=False, preserve=False, spawn_ok=True,
         intent_error=False, events=None, qualified=True):
    ev = events if events is not None else []

    def stage(root, tip):
        if stage_error:
            raise stage_error
        ev.append(("stage", tip))

    def spawn(tip, pid):
        ev.append(("spawn", tip))
        return spawn_ok

    def write():
        if intent_error:
            raise OSError("no")
        ev.append(("intent",))
    r = U.InstalledRunner("/app", stage_root="/stage", installed_rev=lambda r: running, latest=lambda: latest,
                          stage=stage, spawn_apply=spawn, busy=lambda: busy, preserve=lambda: preserve,
                          intent=(write, lambda: ev.append(("clear",))), quit_app=lambda: ev.append(("quit",)),
                          qualified=qualified if callable(qualified) else (lambda _sha: qualified))
    return r, ev


def test_check_stages_ahead_so_available_means_ready():
    r, ev = make()
    snap = r.check()
    assert snap["state"] == "available" and snap["can_update"] and ev == [("stage", TIP)]


def test_ready_candidate_reports_semver_and_exact_build(tmp_path):
    candidate = tmp_path / TIP[:12]
    source = candidate / "src"
    source.mkdir(parents=True)
    (source / "version.py").write_text(
        "MAJOR = 3\nMINOR = 4\nPATCH = 5\n", encoding="utf-8",
    )
    runner = U.InstalledRunner(
        "/app", stage_root=tmp_path, installed_rev=lambda _root: "b" * 40,
        latest=lambda: TIP, stage=lambda _root, _tip: candidate, spawn_apply=lambda *_: True,
    )

    snapshot = runner.check()

    assert snapshot["state"] == "available"
    assert snapshot["target_version"] == f"v3.4.5+g{TIP[:12]}"


def test_unqualified_candidate_still_reports_version_but_cannot_apply(tmp_path):
    candidate = tmp_path / TIP[:12]
    source = candidate / "src"
    source.mkdir(parents=True)
    (source / "version.py").write_text(
        "MAJOR = 3\nMINOR = 4\nPATCH = 5\n", encoding="utf-8",
    )
    runner = U.InstalledRunner(
        "/app", stage_root=tmp_path, installed_rev=lambda _root: "b" * 40,
        latest=lambda: TIP, stage=lambda _root, _tip: candidate, spawn_apply=lambda *_: True,
        qualified=lambda _tip: False,
    )

    snapshot = runner.check()

    assert snapshot["state"] == "waiting" and not snapshot["can_update"]
    assert snapshot["target_version"] == f"v3.4.5+g{TIP[:12]}"


def test_check_current_offline_and_stage_failure():
    assert make(running=TIP)[0].check()["state"] == "current"
    assert make(latest=None)[0].check()["state"] == "failed"
    r, _ = make(stage_error=RuntimeError("disk full"))
    snap = r.check()
    assert snap["state"] == "failed" and not snap["can_update"]
    # #5677: the exception's own text never reaches the page; only its type is kept.
    assert "disk full" not in snap["message"] and snap["failure_reason"] == "RuntimeError"
    assert snap["failed_step"] == "prepare"


def test_check_stages_but_waits_for_green_verdict():
    r, ev = make(qualified=False)
    snap = r.check()
    assert snap["state"] == "waiting" and not snap["can_update"] and "safety check" in snap["message"]
    assert ev == [("stage", TIP)]
    assert r.apply()["ok"] is False and ("spawn", TIP) not in ev
    assert "waiting" in r.apply()["message"]


def test_check_never_advertises_ready_when_verdict_is_unknown():
    def boom(_sha):
        raise OSError("offline")

    r, _ = make(qualified=boom)
    assert r.check()["state"] == "waiting"


def test_waiting_update_becomes_ready_once_the_verdict_is_green():
    verdict = {"ok": False}
    r, ev = make(qualified=lambda _sha: verdict["ok"])
    assert r.check()["state"] == "waiting"
    verdict["ok"] = True
    assert r.check()["state"] == "available"
    assert r.apply()["ok"] is True and [e[0] for e in ev] == ["stage", "stage", "spawn", "quit"]


def test_apply_requires_a_ready_update():
    r, ev = make()
    assert r.apply()["ok"] is False and ev == []


def test_apply_idle_spawns_helper_then_quits():
    r, ev = make()
    r.check()
    assert r.apply()["ok"] is True
    assert [e[0] for e in ev] == ["stage", "spawn", "quit"] and r.snapshot()["state"] == "restarting"


def test_apply_playing_preserved_writes_intent_first():
    r, ev = make(busy=True, preserve=True)
    r.check()
    assert r.apply()["ok"] is True
    assert [e[0] for e in ev] == ["stage", "spawn", "intent", "quit"]


@pytest.mark.parametrize("unknown", [None, "", 0, "unknown"])
def test_apply_never_restarts_on_an_unknown_playback_answer(unknown):
    """Only an explicit False is proof of idle; None/odd values are unknown, even when confirmed."""
    r, ev = make(busy=unknown)
    r.check()
    for confirmed in (False, True):
        result = r.apply(confirmed=confirmed)
        assert result["ok"] is False and "could not be verified" in result["message"]
    assert [e[0] for e in ev] == ["stage"] and r.snapshot()["state"] == "available"


def test_apply_never_restarts_when_the_playback_probe_raises():
    r, ev = make()
    r._busy = lambda: 1 / 0
    r.check()
    assert r.apply(confirmed=True)["ok"] is False
    assert [e[0] for e in ev] == ["stage"]


def test_apply_playing_not_preservable_asks_then_proceeds_when_confirmed():
    r, ev = make(busy=True)
    r.check()
    first = r.apply()
    assert first["needs_confirmation"] and [e[0] for e in ev] == ["stage"] and r.snapshot()["state"] == "available"
    assert r.apply(confirmed=True)["ok"] is True and ev[-1] == ("quit",)


def test_apply_intent_failure_asks_instead_of_dropping_the_stream():
    r, ev = make(busy=True, preserve=True, intent_error=True)
    r.check()
    res = r.apply()
    assert res["needs_confirmation"] and ("quit",) not in ev and r.snapshot()["state"] == "available"


def test_apply_spawn_failure_clears_intent_and_does_not_quit():
    r, ev = make(busy=True, preserve=True, spawn_ok=False)
    r.check()
    assert r.apply()["ok"] is False
    assert ("intent",) not in ev and ("quit",) not in ev and r.snapshot()["state"] == "failed"


def test_spawn_apply_needs_the_helper_script(tmp_path):
    assert U.spawn_apply(tmp_path, TIP, 1) is False


def test_ready_apply_handle_terminates_and_reaps_cancelled_helper():
    class Process:
        def __init__(self):
            self.events = []
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.events.append("terminate")
            self.returncode = -15

        def wait(self, timeout):
            self.events.append(("wait", timeout))
            return self.returncode

        def kill(self):
            self.events.append("kill")

    process = Process()
    U.ApplyHandle(process).cancel()
    assert process.events == ["terminate", ("wait", 5)]


def test_concurrent_checks_claim_state_before_discovery():
    import threading
    r, ev = make()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def latest():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return TIP

    r._latest = latest
    worker = threading.Thread(target=r.check)
    worker.start()
    try:
        assert entered.wait(5)
        assert r.check()["state"] == "checking"
        assert len(calls) == 1
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert ev == [("stage", TIP)]


def test_discovery_exception_allows_retry():
    r, ev = make()

    def fail():
        raise OSError("offline")

    r._latest = fail
    assert r.check()["state"] == "failed"
    r._latest = lambda: TIP
    assert r.check()["state"] == "available"
    assert ev == [("stage", TIP)]


def test_apply_rechecks_exact_verdict_before_quitting():
    verdict = {"ok": True}
    r, ev = make(qualified=lambda _: verdict["ok"], busy=True, preserve=True)
    assert r.check()["state"] == "available"
    verdict["ok"] = False
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "waiting"
    assert ev == [("stage", TIP)]


def test_apply_preflight_failure_leaves_playback_and_gui_alone():
    r, ev = make(busy=True, preserve=True)
    assert r.check()["state"] == "available"
    r._preflight = lambda _: False
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "failed"
    assert ev == [("stage", TIP)]


def test_apply_rechecks_playback_after_slow_preflight():
    r, ev = make()
    playing = {"active": False}
    r._busy = lambda: playing["active"]

    def preflight(_):
        playing["active"] = True
        return True

    assert r.check()["state"] == "available"
    r._preflight = preflight
    assert r.apply()["needs_confirmation"]
    assert ev == [("stage", TIP)]
    assert r.snapshot()["state"] == "available"


def test_check_refuses_owned_cross_process_transaction():
    from contextlib import contextmanager

    @contextmanager
    def busy():
        raise OSError("owned")
        yield

    r, ev = make()
    r._transaction = busy
    assert r.check()["state"] == "failed"
    assert not ev


def test_spawn_failure_never_writes_restart_intent():
    r, ev = make(busy=True, preserve=True, spawn_ok=False)
    r.check()
    assert not r.apply()["ok"]
    assert ev == [("stage", TIP), ("spawn", TIP)]


def test_playback_start_during_helper_readiness_does_not_quit():
    r, ev = make()
    playing = {"active": False}
    cancelled = []
    r._busy = lambda: playing["active"]

    class Handle:
        def cancel(self):
            cancelled.append(True)

    def spawn(*_):
        playing["active"] = True
        return Handle()

    r._spawn = spawn
    r.check()
    assert not r.apply()["ok"]
    assert ev == [("stage", TIP)]
    assert r.snapshot()["state"] == "available"
    assert cancelled == [True]


def test_failed_playback_intent_cancels_ready_helper():
    r, ev = make(busy=True, preserve=True, intent_error=True)
    cancelled = []

    class Handle:
        def cancel(self):
            cancelled.append(True)

    r._spawn = lambda *_: Handle()
    r.check()
    result = r.apply()
    assert result["needs_confirmation"] and not any(e[0] == "quit" for e in ev)
    assert cancelled == [True]


def test_helper_start_exception_keeps_gui_running_and_allows_retry():
    r, ev = make(busy=True, preserve=True)
    original = r._spawn

    def fail(*_):
        raise OSError("helper pipe unavailable")

    r._spawn = fail
    assert r.check()["state"] == "available"
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "failed"
    assert ev == [("stage", TIP)]
    r._spawn = original
    assert r.check()["state"] == "available"
    assert r.apply()["ok"]
    assert [e[0] for e in ev] == ["stage", "stage", "spawn", "intent", "quit"]


def test_failed_restart_dispatch_cancels_helper_and_clears_playback_intent():
    r, ev = make(busy=True, preserve=True)

    class Handle:
        def cancel(self):
            ev.append(("cancel",))

    def fail():
        ev.append(("quit_failed",))
        raise RuntimeError("shutdown dispatch failed")

    r._spawn = lambda *_: Handle()
    r._quit = fail
    r.check()
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "failed"
    assert ev == [("stage", TIP), ("intent",), ("quit_failed",), ("cancel",), ("clear",)]
    r._quit = lambda: ev.append(("quit",))
    assert r.check()["state"] == "available"
    assert r.apply()["ok"]


def test_failed_idle_restart_dispatch_cancels_helper_without_touching_intent():
    r, ev = make()

    class Handle:
        def cancel(self):
            ev.append(("cancel",))

    def fail():
        raise RuntimeError("shutdown dispatch failed")

    r._spawn = lambda *_: Handle()
    r._quit = fail
    r.check()
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "failed"
    assert ev == [("stage", TIP), ("cancel",)]


def test_main_channel_never_discovers_or_stages_develop():
    r, ev = make()
    r.channel = "main"

    def unexpected(*_):
        raise AssertionError("develop discovery or lock must not run on main")

    r._latest = unexpected
    r._transaction = unexpected
    snap = r.check()
    assert snap["channel"] == "main"
    assert snap["state"] == "blocked" and not snap["can_update"]
    assert r.tip is None and ev == []
    # Even a stale available state must not start the develop installer.
    r.state, r.tip = "available", TIP
    assert not r.apply()["ok"] and ev == []


def test_apply_does_not_restart_already_running_candidate():
    r, ev = make()
    assert r.check()["state"] == "available"
    r._rev = lambda _root: TIP
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "current"
    assert ev == [("stage", TIP)]


@pytest.mark.skipif(sys.platform == "win32", reason="the installed updater and its systemd scope are Linux-only")
def test_managed_spawn_uses_loaded_helper_and_stable_install_root(tmp_path, monkeypatch):
    import os

    root = tmp_path / "install"
    source = root / "releases" / ("b" * 40)
    script = source / "setup" / "auto_update.py"
    script.parent.mkdir(parents=True)
    script.touch()
    calls = []

    class Child:
        def poll(self):
            return None

    def popen(args, **kwargs):
        calls.append((args, kwargs))
        os.write(kwargs["pass_fds"][0], b"R")
        return Child()

    monkeypatch.setattr(U.sys, "platform", "linux")
    monkeypatch.setattr(U.subprocess, "Popen", popen)
    assert isinstance(U.spawn_apply(root, TIP, 42, code_root=source), U.ApplyHandle)
    args, kwargs = calls[0]
    assert args[1:6] == [str(script), "--installed", str(root), "--apply", TIP]
    assert kwargs["cwd"] == str(root)
    assert kwargs["env"]["PYTHONPATH"].split(os.pathsep) == [
        str(source / "setup"), str(source / "src")]
    assert not U.spawn_apply(root, TIP, 42, code_root=tmp_path / "other")


def _outcome(path, phase, target=TIP, **extra):
    import json
    path.write_text(json.dumps({"schema": 1, "target": target, "phase": phase,
                                "at": 1796092301, **extra}), encoding="utf-8")
    path.chmod(0o600)


def test_manual_failure_is_visible_without_changing_update_eligibility(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "quit_timeout", private="never show this")
    runner, _ = make(qualified=False)
    runner._outcome_path = path
    snapshot = runner.check()
    assert snapshot["state"] == "waiting" and not snapshot["can_update"]
    assert "previous process did not exit" in snapshot["message"]
    assert TIP[:12] in snapshot["message"]
    assert "never show this" not in snapshot["message"]
    assert runner.snapshot()["message"] == snapshot["message"]


def test_manual_receipt_distinguishes_running_target_from_confirmation(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "not_confirmed")
    assert "Requested build is running now; helper did not confirm" in U.manual_attempt_message(path, TIP)
    assert "Relaunch was not confirmed" in U.manual_attempt_message(path, "b" * 40)
    _outcome(path, "confirmed")
    assert "requested build is running" in U.manual_attempt_message(path, TIP)
    assert "current build differs" in U.manual_attempt_message(path, "b" * 40)


def test_failed_receipt_is_hidden_once_a_later_build_was_activated(tmp_path):
    """A prepare failure is old news after the install moved on (#2368)."""
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "generation_prepare_failed", **{"from": "a" * 40})   # attempt at 1796092301 for TIP
    running = "b" * 40
    later, earlier = (running, 1796092301 + 60.0), (running, 1796092301 - 60.0)
    assert U.manual_attempt_message(path, running, later) is None
    assert "could not be prepared" in U.manual_attempt_message(path, running, earlier)
    assert "could not be prepared" in U.manual_attempt_message(path, running, ("c" * 40, 1796099999.0))
    assert "could not be prepared" in U.manual_attempt_message(path, running, None)   # unknown store
    assert "Requested build is running now" in U.manual_attempt_message(path, TIP, (TIP, 1796099999.0))


def test_failed_receipt_stays_visible_after_fallback_to_the_pre_attempt_build(tmp_path):
    """Launcher fallback relaunches build P; the install never moved (#2417)."""
    path = tmp_path / "last-manual-update.json"
    pre = "a" * 40
    _outcome(path, "install_failed", **{"from": pre})
    later = (pre, 1796092301 + 60.0)
    assert "Installation failed" in U.manual_attempt_message(path, pre, later)
    assert "Installation failed" in U.manual_attempt_report(path, pre, later)["message"]
    # A different later build is still treated as superseding the attempt.
    assert U.manual_attempt_message(path, "b" * 40, ("b" * 40, 1796092301 + 60.0)) is None
    # Legacy receipt without ``from``: cannot prove supersession, so never hide.
    _outcome(path, "install_failed")
    assert "Installation failed" in U.manual_attempt_message(path, pre, later)
    # Malformed ``from`` is ignored, not trusted.
    _outcome(path, "install_failed", **{"from": "nope"})
    assert U._read_receipt(path).get("from") is None


def test_check_drops_a_superseded_receipt_and_survives_an_unreadable_store(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "generation_prepare_failed", **{"from": "a" * 40})
    runner, _ = make()
    runner._outcome_path = path
    runner._activation = lambda: ("b" * 40, 1796092301 + 60.0)
    assert "could not be prepared" not in runner.check()["message"]
    runner._activation = lambda: None
    assert "could not be prepared" in runner.check()["message"]


def test_acknowledged_activation_reads_the_store_and_tolerates_absence(tmp_path, monkeypatch):
    import install_store
    target = tmp_path / "install.sqlite3"
    monkeypatch.setattr(install_store, "database_path", lambda *_a, **_k: target)
    assert U.acknowledged_activation() is None               # no store yet
    install_store.initialize(target)
    assert U.acknowledged_activation() is None               # nothing acknowledged
    install_store.record_successful_activation(build_revision="b" * 40, path=target)
    revision, epoch = U.acknowledged_activation()
    assert revision == "b" * 40 and epoch > 1796092301


def test_untrusted_or_oversized_manual_receipt_ignored(tmp_path):
    path = tmp_path / "last-manual-update.json"
    assert U.manual_attempt_message(path, TIP) is None
    _outcome(path, "raw private error")
    assert U.manual_attempt_message(path, TIP) is None
    _outcome(path, "confirmed", target="invalid")
    assert U.manual_attempt_message(path, TIP) is None
    _outcome(path, "confirmed", at=True)
    assert U.manual_attempt_message(path, TIP) is None
    _outcome(path, "confirmed", padding="x" * 5000)
    assert U.manual_attempt_message(path, TIP) is None
    _outcome(path, "confirmed")
    if sys.platform != "win32":
        path.chmod(0o644)
        assert U.manual_attempt_message(path, TIP) is None


def test_missing_receipt_does_not_change_normal_status(tmp_path):
    runner, _ = make(running=TIP)
    runner._outcome_path = tmp_path / "absent.json"
    assert runner.check()["message"] == "SmoothCast is up to date."


@pytest.fixture
def linux_host(monkeypatch):
    """These tests cover the Linux systemd path whatever host runs them."""
    monkeypatch.setattr(U, "_is_linux", lambda: True)
    monkeypatch.setattr(U, "_has_systemd_run", lambda: True)


@pytest.mark.skipif(sys.platform == "win32", reason="the installed updater and its systemd scope are Linux-only")
def test_scoped_command_gives_the_helper_its_own_unit(monkeypatch, linux_host):
    """#1879: the app's systemd scope must not be able to kill the apply helper."""
    monkeypatch.setattr(U, "_user_manager_group", lambda: "/user.slice/user-1000.slice/session-1.scope")
    monkeypatch.setenv("PYTHONPATH", "/app/setup:/app/src")
    command = ["/app/.venv/bin/python", "/app/setup/auto_update.py", "--apply", TIP]
    scoped = U._scoped_command("unit-1", command, root=Path("/app"),
                               env={"PYTHONPATH": "/app/setup:/app/src"})
    assert scoped is not None
    assert scoped[:1] == ["systemd-run"] and "--user" in scoped and "--collect" in scoped
    assert "--unit=unit-1" in scoped
    assert "--setenv=PYTHONPATH=/app/setup:/app/src" in scoped
    assert "--property=Type=notify" in scoped
    assert "--property=NotifyAccess=main" in scoped
    assert "--working-directory=/app" in scoped
    assert scoped[scoped.index("--") + 1:] == [*command, "--ready-notify"]


def test_scoped_command_declines_outside_a_session_manager(monkeypatch):
    monkeypatch.setattr(U, "_user_manager_group", lambda: "/system.slice/something")
    assert U._scoped_command("unit-1", ["true"], root=Path("/app"), env={}) is None
    monkeypatch.setattr(U, "_user_manager_group", lambda: None)
    assert U._scoped_command("unit-1", ["true"], root=Path("/app"), env={}) is None


def test_spawn_apply_prefers_a_helper_in_its_own_unit(tmp_path, monkeypatch, linux_host):
    class FakeProcess:
        def poll(self):
            return None

    monkeypatch.setattr(U, "_user_manager_group", lambda: "/user.slice/x")
    monkeypatch.setattr(U, "_scoped_command", lambda unit, cmd, **kw: ["systemd-run", f"--unit={unit}", *cmd])
    monkeypatch.setattr(U.subprocess, "Popen", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(U, "_unit_active", lambda unit: True)
    monkeypatch.setattr(U, "_stop_unit", lambda unit: None)
    root = tmp_path / "installed"
    (root / "setup").mkdir(parents=True)
    (root / "setup" / "auto_update.py").write_text("", encoding="utf-8")
    handle = U.spawn_apply(root, TIP, 4242)
    assert isinstance(handle, U.ApplyHandle) and handle.unit is not None
    assert handle.unit.startswith(U.APPLY_UNIT_PREFIX)


def test_cancelling_a_scoped_apply_stops_its_unit(monkeypatch):
    stopped = []
    monkeypatch.setattr(U, "_stop_unit", lambda unit: stopped.append(unit))
    U.ApplyHandle(unit="smoothcast-update-apply-1").cancel()
    assert stopped == ["smoothcast-update-apply-1"]


def test_manual_attempt_report_returns_validated_fields(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "health_refused")
    report = U.manual_attempt_report(path)
    assert report["target"] == TIP and report["phase"] == "health_refused"
    assert report["at"] == 1796092301 and TIP[:12] in report["message"]
    assert U.manual_attempt_report(tmp_path / "absent.json") is None


def test_update_status_cli_reports_bounded_outcome(tmp_path, capsys):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "transaction_unavailable", private="never show this")
    assert U.main([], path=path) == 0
    out = capsys.readouterr().out
    assert "Another update held the installation lock." in out
    assert TIP[:12] in out and "never show this" not in out


def test_update_status_cli_json_is_validated_and_private(tmp_path, capsys):
    import json
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "quit_timeout", private="never show this")
    assert U.main(["--json"], path=path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"target": TIP, "phase": "quit_timeout", "at": 1796092301,
                       "message": U.manual_attempt_message(path, None)}
    assert "never show this" not in payload["message"]


def test_update_status_cli_absent_or_untrusted_receipt_is_nonzero(tmp_path, capsys):
    path = tmp_path / "absent.json"
    assert U.main([], path=path) == 1
    assert "No manual update outcome is recorded." in capsys.readouterr().out
    _outcome(path, "confirmed", target="invalid")
    assert U.main(["--json"], path=path) == 1
    assert capsys.readouterr().out.strip() == "{}"


def test_update_status_cli_rejects_unknown_arguments(tmp_path, capsys):
    assert U.main(["--purge"], path=tmp_path / "x.json") == 2
    assert "usage:" in capsys.readouterr().err


def test_update_status_cli_default_path_is_private_state(monkeypatch, tmp_path):
    import paths
    if sys.platform == "win32":
        monkeypatch.setenv("APPDATA", str(tmp_path))
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert U.default_outcome_path() == paths.state_dir() / "last-manual-update.json"



def test_scoped_activation_is_not_ready_until_notified():
    from types import SimpleNamespace

    for state in (b"activating\n", b"failed\n", b"inactive\n"):
        assert not U._unit_active("unit", run=lambda *a, **kw:
                                  SimpleNamespace(returncode=0, stdout=state))
    assert U._unit_active("unit", run=lambda *a, **kw:
                          SimpleNamespace(returncode=0, stdout=b"active\n"))


def test_scoped_start_failure_never_falls_back_to_direct_spawn(tmp_path, monkeypatch, linux_host):
    class Refused:
        def poll(self):
            return 1

    calls = []
    monkeypatch.setattr(U, "_scoped_command", lambda *a, **kw: ["systemd-run"])
    monkeypatch.setattr(U.subprocess, "Popen",
                        lambda *a, **kw: calls.append(a) or Refused())
    monkeypatch.setattr(U, "_stop_unit", lambda unit: None)
    (tmp_path / "setup").mkdir()
    (tmp_path / "setup" / "auto_update.py").touch()
    assert U.spawn_apply(tmp_path, TIP, 4242) is False
    assert len(calls) == 1


def test_scoped_command_uses_loaded_generation_environment(monkeypatch, linux_host):
    monkeypatch.setattr(U, "_user_manager_group", lambda: "/user.slice/test.scope")
    monkeypatch.setenv("PYTHONPATH", "/obsolete")
    command = U._scoped_command("unit", ["python"], root=Path("/install"),
                                env={"PYTHONPATH": "/install/releases/current/setup"})
    assert "--setenv=PYTHONPATH=/install/releases/current/setup" in command
    assert "--setenv=PYTHONPATH=/obsolete" not in command


def test_check_requires_local_preflight_before_advertising_ready():
    r, ev = make()
    checked = []
    r._preflight = lambda tip: checked.append(tip) or False
    snap = r.check()
    assert snap["state"] == "failed" and not snap["can_update"]
    assert snap["message"] == U.NOT_VERIFIED and snap["failed_step"] == "verify"
    assert checked == [TIP]
    assert not r.apply()["ok"]
    assert ev == [("stage", TIP)]
    r._preflight = lambda tip: True
    assert r.check()["can_update"]


@pytest.mark.parametrize("reason", ["revision", "health"])
def test_specific_preflight_refusal_is_retryable_and_never_quits(reason, tmp_path):
    r, ev = make()
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "confirmed", target="c" * 40)
    r._outcome_path = path
    r._activation = lambda: None

    def refuse(_tip):
        raise U.PreflightRefused(reason)

    r._preflight = refuse
    snap = r.check()
    assert snap["state"] == "failed" and not snap["can_update"]
    # #5677: plain words on the page; the exact refusal is kept for the details panel.
    assert snap["message"] == U.NOT_VERIFIED
    assert snap["failure_reason"] == U.PreflightRefused.MESSAGES[reason]
    assert "Last manual update" not in snap["message"]
    assert snap["latest_revision"] == TIP and TIP[:12] not in snap["message"]
    assert not r.apply()["ok"]
    r._preflight = lambda _: True
    assert r.check()["can_update"]
    r._preflight = refuse
    result = r.apply()
    assert not result["ok"] and result["message"] == U.NOT_VERIFIED
    assert r.snapshot()["failure_reason"] == U.PreflightRefused.MESSAGES[reason]
    assert ev == [("stage", TIP), ("stage", TIP)]


def test_check_handles_preflight_exception_and_skips_unqualified_probe():
    r, _ = make(qualified=False)
    checked = []

    def probe(tip):
        checked.append(tip)
        raise OSError("runtime unavailable")

    r._preflight = probe
    assert r.check()["state"] == "waiting"
    assert checked == []
    r._qualified = lambda tip: True
    assert r.check()["state"] == "failed"
    assert checked == [TIP]


def test_deferred_apply_retains_same_target_version():
    verdict = {"ok": True}
    r, _ = make(qualified=lambda _: verdict["ok"])
    r.check()
    r.target_version = "v2.4.22+g" + TIP[:12]
    verdict["ok"] = False
    assert not r.apply()["ok"]
    assert r.snapshot()["state"] == "waiting"
    assert r.snapshot()["target_version"] == "v2.4.22+g" + TIP[:12]


def test_deeply_nested_receipt_does_not_block_update_or_cli(tmp_path, capsys):
    path = tmp_path / "last-manual-update.json"
    path.write_text("[" * 1800 + "0" + "]" * 1800, encoding="utf-8")
    path.chmod(0o600)
    assert U.manual_attempt_report(path) is None
    assert U.main(["--json"], path=path) == 1
    assert capsys.readouterr().out.strip() == "{}"
    runner, _ = make(running=TIP)
    runner._outcome_path = path
    assert runner.check()["state"] == "current"


def test_receipt_timestamp_uses_portable_utc_arithmetic(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _outcome(path, "confirmed", at=253402300798)
    assert U.manual_attempt_report(path)["when"] == "31 Dec 9999 23:59 UTC"


def test_receipt_aliases_are_ignored(tmp_path):
    import os
    path = tmp_path / "last-manual-update.json"
    target = tmp_path / "other.json"
    _outcome(target, "confirmed")
    try:
        path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert U.manual_attempt_report(path) is None
    path.unlink()
    try:
        os.link(target, path)
    except (OSError, NotImplementedError):
        pytest.skip("hardlinks unavailable")
    assert U.manual_attempt_report(path) is None


def test_replaced_receipt_is_not_reported(tmp_path, monkeypatch):
    path = tmp_path / "last-manual-update.json"
    replacement = tmp_path / "replacement.json"
    _outcome(path, "confirmed")
    _outcome(replacement, "quit_timeout")
    original = U.os.open

    def swap(name, flags, *args, **kwargs):
        if name == path:
            U.os.replace(replacement, path)
        return original(name, flags, *args, **kwargs)

    monkeypatch.setattr(U.os, "open", swap)
    assert U.manual_attempt_report(path) is None


@pytest.mark.parametrize("checkpoint", [1, 2, 3])
@pytest.mark.parametrize("probe", ["busy", "preserve"])
def test_unknown_playback_state_defers_and_cancels_ready_helper(checkpoint, probe):
    r, ev = make()
    calls = 0

    def status():
        nonlocal calls
        calls += 1
        if calls == checkpoint:
            raise RuntimeError("state temporarily unavailable")
        return probe == "preserve"

    class Handle:
        def cancel(self):
            ev.append(("cancel",))

    def spawn(*_):
        ev.append(("spawn", TIP))
        return Handle()

    if probe == "busy":
        r._busy = status
    else:
        r._busy = lambda: True
        r._preserve = status
    r._spawn = spawn
    assert r.check()["can_update"]
    result = r.apply(confirmed=True)
    assert not result["ok"]
    assert "Playback state" in result["message"]
    assert r.snapshot()["state"] == "available"
    assert ev == ([("stage", TIP), ("spawn", TIP), ("cancel",)]
                  if checkpoint == 3 else [("stage", TIP)])
    r._busy = lambda: False
    assert r.apply()["ok"]
    assert ev[-2:] == [("spawn", TIP), ("quit",)]


def test_unknown_playback_state_and_failed_helper_cleanup_require_recheck():
    r, ev = make()
    armed = False

    def busy():
        if armed:
            raise OSError("playback state unavailable")
        return False

    class Handle:
        def cancel(self):
            raise OSError("helper cancellation failed")

    def spawn(*_):
        nonlocal armed
        armed = True
        return Handle()

    r._busy = busy
    r._spawn = spawn
    assert r.check()["can_update"]
    result = r.apply(confirmed=True)
    assert not result["ok"] and "cleanup failed" in result["message"]
    assert r.snapshot()["state"] == "failed"
    assert not r.apply()["ok"]
    assert ev == [("stage", TIP)]


def test_fresh_busy_receipt_keeps_update_retryable(tmp_path, monkeypatch):
    import json
    import error_log

    codes = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: codes.append(kw["code"]))
    monkeypatch.setattr(U.time, "time", lambda: 1796341000)
    runner, events = make()
    path = tmp_path / "last-manual-update.json"
    runner._outcome_path = path
    runner.check()

    def spawn(*_):
        path.write_text(json.dumps({"schema": 1, "target": TIP,
                                   "phase": "transaction_unavailable", "at": 1796341000}))
        path.chmod(0o600)
        return False

    runner._spawn = spawn
    result = runner.apply()
    assert not result["ok"] and "Another update" in result["message"]
    assert runner.snapshot()["can_update"] and ("quit",) not in events
    assert codes == ["app.update_transaction_busy"]


def test_stale_or_wrong_target_receipt_does_not_explain_failure(tmp_path, monkeypatch):
    import json
    import error_log

    codes = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: codes.append(kw["code"]))
    monkeypatch.setattr(U.time, "time", lambda: 1796341000)
    path = tmp_path / "last-manual-update.json"
    for target, at in ((TIP, 1796340999), ("b" * 40, 1796341000)):
        path.write_text(json.dumps({"schema": 1, "target": target, "phase": "health_refused", "at": at}))
        path.chmod(0o600)
        assert U._report_start_failure(path, TIP, None, 1796341000) is None
    assert codes == ["app.update_helper_failed"] * 2


def test_unexpected_transaction_failure_releases_checking_state():
    from contextlib import contextmanager

    @contextmanager
    def broken():
        raise RuntimeError("transaction failed")
        yield

    runner, events = make()
    original = runner._transaction
    runner._transaction = broken
    assert runner.check()["state"] == "failed"
    assert not events
    runner._transaction = original
    assert runner.check()["state"] == "available"
    assert events == [("stage", TIP)]


def test_already_applied_candidate_clears_orange_action_without_spawning():
    runner, events = make()
    assert runner.check()["state"] == "available"
    runner._applied_revision = lambda: TIP
    result = runner.apply()
    assert result["ok"] and result["restarted"] is False
    assert runner.snapshot()["state"] == "current"
    assert not runner.snapshot()["can_update"]
    assert events == [("stage", TIP)]


def test_wrong_applied_receipt_does_not_clear_newer_candidate():
    runner, events = make()
    runner.check()
    runner._applied_revision = lambda: "c" * 40
    assert runner.snapshot()["state"] == "available"
    assert events == [("stage", TIP)]


@pytest.mark.parametrize("verdict, expected", [
    ({"scope": "none", "reason": "non_loaded_only"}, "none"),
    ({"scope": "none", "reason": "identical"}, "none"),
    ({"scope": "core", "reason": "loaded_path_changed"}, "core"),
    ({"scope": "core", "reason": "unreadable_running_tree"}, None),
    ({"scope": "none", "reason": "invalid_manifest"}, None),
    ({"scope": "none", "reason": "identical", "scope_for": "c" * 40}, None),
    ({"scope": "none", "reason": "identical", "scope_against": "d" * 40}, None),
])
def test_restart_scope_requires_exact_candidate_and_baseline(verdict, expected):
    runner, _ = make()
    runner._classify_scope = lambda tip: {
        "scope_for": tip, "scope_against": "b" * 40, **verdict}
    assert runner.check()["restart_scope"] == expected
    runner._latest = lambda: None
    assert runner.check()["restart_scope"] is None


def test_scope_not_published_before_successful_preflight():
    runner, _ = make()
    runner._preflight = lambda _: False
    runner._classify_scope = lambda _: pytest.fail("classification must follow preflight")
    snap = runner.check()
    assert snap["state"] == "failed" and snap["restart_scope"] is None


def test_scope_cannot_survive_moving_baseline():
    runner, _ = make()
    baseline = ["b" * 40]
    runner._rev = lambda _: baseline[0]

    def classify(tip):
        baseline[0] = "c" * 40
        return {"scope": "none", "reason": "identical",
                "scope_for": tip, "scope_against": "b" * 40}

    runner._classify_scope = classify
    assert runner.check()["restart_scope"] is None


def test_equivalent_candidate_uses_settlement_even_during_playback():
    from portal_update_runner import PersistentStageRunner
    inner, _ = make(busy=True)
    inner._classify_scope = lambda tip: {
        "scope_for": tip, "scope_against": "b" * 40,
        "scope": "none", "reason": "non_loaded_only"}
    settled, proofs = [], []

    def restart_required(tip):
        # #4817: the advisory "none" scope is not trusted on its own; the fresh
        # loaded-code proof is always consulted. An equivalent candidate simply
        # proves that no restart is due.
        proofs.append(tip)
        return False

    wrapper = PersistentStageRunner(
        inner, lambda: True, busy=lambda: True,
        settle=lambda tip: settled.append(tip) or False,
        restart_required=restart_required,
        bounce=lambda _: pytest.fail("must not bounce"),
        quit_app=lambda: pytest.fail("must not quit"))
    snap = wrapper.check()
    assert settled == [TIP]
    assert proofs == [TIP], "the fresh loaded-code proof is consulted before settling"
    assert snap["state"] == "deferred" and snap["needs_restart"] is False
    assert snap["bounce_blocked"] == "settlement_pending"
    inner._applied_revision = lambda: TIP
    assert wrapper.snapshot()["state"] == "current"
    assert wrapper.snapshot()["restart_scope"] is None


def test_failed_stage_preserves_freshness_evidence_without_enabling_apply():
    runner, events = make(stage_error=RuntimeError("disk full"))
    snap = runner.check()
    assert snap["state"] == "failed" and snap["behind"] == 1
    assert snap["running_revision"] == "b" * 40
    assert snap["latest_revision"] == TIP
    assert TIP[:12] not in snap["message"]  # #5677: revisions stay in their own fields
    assert not snap["can_update"] and not runner.apply()["ok"] and not events
    runner._latest = lambda: None
    snap = runner.check()
    assert snap["latest_revision"] is None and snap["candidate_label"] is None
    assert snap["running_revision"] == "b" * 40 and snap["state"] == "failed"


@pytest.mark.parametrize("invalid", ["", "unknown", "a" * 39, "z" * 40])
def test_invalid_remote_revision_never_stages_or_claims_current(invalid):
    runner, events = make(latest=invalid)
    snap = runner.check()
    assert snap["state"] == "failed" and snap["latest_revision"] is None
    assert not snap["can_update"] and not events


def test_unknown_running_revision_cannot_authorize_staging():
    runner, events = make(running=None)
    snap = runner.check()
    assert snap["state"] == "failed" and snap["running_revision"] is None
    assert not snap["can_update"] and not events


def test_current_requires_exact_running_and_remote_identity():
    runner, events = make(running=TIP)
    snap = runner.check()
    assert snap["state"] == "current" and not events
    assert snap["running_revision"] == snap["latest_revision"] == TIP
