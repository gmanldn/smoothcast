import pytest

import update_action as ua


def fake_git(**answers):
    def run(repo, args, timeout=30):
        key = " ".join(args)
        for k, v in answers.items():
            if key.startswith(k.replace("_", " ")):
                return v
        return ""
    return run


def runner(tmp_path, **kw):
    g = kw.pop("git", None) or fake_git(rev_parse__is_inside_work_tree="true")
    return ua.UpdateRunner(tmp_path, git=g, **kw)


def git_table(behind="2", branch="develop", dirty="", fetch="", merge=""):
    def run(repo, args, timeout=30):
        a = " ".join(args)
        table = {"rev-parse --is-inside-work-tree": "true", "rev-parse --abbrev-ref HEAD": branch,
                 "status --porcelain": dirty, "fetch --quiet origin develop": fetch,
                 "rev-list --count HEAD..origin/develop": behind,
                 "merge --ff-only origin/develop": merge}
        return table.get(a)
    return run


def test_available_then_apply_restarts(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), relaunch=lambda: log.append("relaunch") or True,
                        quit_app=lambda: log.append("quit"))
    assert r.check()["can_update"] and r.snapshot()["behind"] == 2
    assert r.apply()["ok"] and log == ["relaunch", "quit"] and r.state == "restarting"


def test_available_update_exposes_exact_target_version(tmp_path):
    revision = "c" * 40
    version_source = "MAJOR = 3\nMINOR = 4\nPATCH = 5\n"

    def git(repo, args, timeout=30):
        commands = {
            ("rev-parse", "--is-inside-work-tree"): "true",
            ("rev-parse", "--abbrev-ref", "HEAD"): "develop",
            ("status", "--porcelain"): "",
            ("fetch", "--quiet", "origin", "develop"): "",
            ("rev-list", "--count", "HEAD..origin/develop"): "1",
            ("rev-parse", "origin/develop"): revision,
            ("show", f"{revision}:src/version.py"): version_source,
        }
        return commands.get(tuple(args))

    snapshot = ua.UpdateRunner(tmp_path, git=git).check()
    assert snapshot["state"] == "available"
    assert snapshot["target_version"] == f"v3.4.5+g{revision[:12]}"


def test_front_page_update_button_is_in_the_global_header():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    panel = (src / "panel_ui.py").read_text(encoding="utf-8")
    room = (src / "cast_ui.py").read_text(encoding="utf-8")
    mesh = (src / "mesh_ui.py").read_text(encoding="utf-8")
    assert "self._update_button = update_button.UpdateButton(self)" in panel
    assert "header.pack_end(self._update_button.button)" in panel
    assert "mesh_ui.build_button(self)" in room
    assert "update_button.UpdateButton" not in mesh


def test_up_to_date_and_dirty_checkout_never_offer_update(tmp_path):
    assert not ua.UpdateRunner(tmp_path, git=git_table(behind="0")).check()["can_update"]
    r = ua.UpdateRunner(tmp_path, git=git_table(dirty=" M x"))
    snap = r.check()
    assert not snap["can_update"] and "local changes" in snap["message"]
    assert "not on the develop" in ua.UpdateRunner(tmp_path, git=git_table(branch="topic")).check()["message"]


@pytest.mark.parametrize("behind", [None, "", "unknown", "-1"])
def test_unreadable_remote_comparison_is_a_failure_not_up_to_date(tmp_path, behind):
    r = ua.UpdateRunner(tmp_path, git=git_table(behind=behind))
    snapshot = r.check()
    assert snapshot["state"] == "failed"
    assert not snapshot["can_update"]
    assert "Could not confirm which build is latest" in snapshot["message"]
    assert not r.apply()["ok"]


def test_playing_requires_confirmation(tmp_path):
    r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, relaunch=lambda: True)
    r.check()
    first = r.apply()
    assert first["needs_confirmation"] and r.state == "available"
    assert r.apply(confirmed=True)["ok"]


def test_failures_are_reported_and_not_restarted(tmp_path):
    quits = []
    r = ua.UpdateRunner(tmp_path, git=git_table(fetch=None), quit_app=lambda: quits.append(1))
    assert r.check()["state"] == "failed"
    r = ua.UpdateRunner(tmp_path, git=git_table(merge=None), quit_app=lambda: quits.append(1))
    r.check()
    assert not r.apply()["ok"] and r.state == "failed" and not quits
    assert not ua.UpdateRunner(tmp_path, git=git_table()).apply()["ok"]


def test_relaunch_failure_does_not_quit(tmp_path):
    quits = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), relaunch=lambda: False, quit_app=lambda: quits.append(1))
    r.check()
    assert not r.apply()["ok"] and not quits and "reopen" in r.message


def test_spawn_relaunch_needs_launcher(tmp_path):
    assert ua.spawn_relaunch(tmp_path) is False


def test_spawn_relaunch_detaches_through_canonical_launcher(tmp_path, monkeypatch):
    from pathlib import Path
    import sys

    launcher = tmp_path / "sc.py"
    launcher.write_text("# test launcher\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(ua.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))

    assert ua.spawn_relaunch(tmp_path, delay=0.25)
    assert len(calls) == 1
    args, options = calls[0]
    assert args[0] == ["sh", "-c", 'sleep 0.25; exec "$0" "$1"', sys.executable, str(launcher)]
    assert options["cwd"] == Path(tmp_path)
    assert options["start_new_session"] is True
    assert options["stdin"] is ua.subprocess.DEVNULL
    assert options["stdout"] is ua.subprocess.DEVNULL
    assert options["stderr"] is ua.subprocess.DEVNULL


def test_portal_page_has_update_button_and_routes():
    import portal
    import portal_update_http
    src = open(portal.__file__).read()
    assert 'id="updateBtn"' in src and "portal_update_http.route" in src
    assert portal_update_http.PATHS == {"/api/update"}


def test_dirty_or_off_branch_checkout_is_blocked_with_a_reason_not_silently_current(tmp_path):
    dirty = ua.UpdateRunner(tmp_path, git=git_table(dirty=" M x")).check()
    assert dirty["state"] == "blocked" and not dirty["can_update"]
    assert "local changes" in dirty["message"] and "stash" in dirty["message"]
    off = ua.UpdateRunner(tmp_path, git=git_table(branch="topic")).check()
    assert off["state"] == "blocked" and "not on the develop branch" in off["message"]


def test_installer_managed_copy_stays_quietly_current(tmp_path):
    def not_a_checkout(repo, args, timeout=30):
        return None
    snap = ua.UpdateRunner(tmp_path, git=not_a_checkout).check()
    assert snap["state"] == "current" and "installer" in snap["message"]


def test_blocked_checkout_recovers_when_the_tree_is_clean(tmp_path):
    state = {"dirty": " M x"}

    def run(repo, args, timeout=30):
        return git_table(dirty=state["dirty"])(repo, args, timeout)
    r = ua.UpdateRunner(tmp_path, git=run)
    assert r.check()["state"] == "blocked"
    state["dirty"] = ""
    assert r.check()["state"] == "available"


def test_preservable_stream_updates_without_confirmation_and_writes_intent(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, preserve=lambda: True,
                        intent=(lambda: log.append("intent"), lambda: log.append("clear")),
                        relaunch=lambda: log.append("relaunch") or True, quit_app=lambda: log.append("quit"))
    r.check()
    assert r.apply()["ok"] and log == ["intent", "relaunch", "quit"]
    assert "playback continues" in r.message


def test_unpreservable_or_intentless_stream_still_confirms(tmp_path):
    for kw in ({"preserve": lambda: False, "intent": (lambda: None, lambda: None)},
               {"preserve": lambda: True, "intent": None}):
        r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, relaunch=lambda: True, **kw)
        r.check()
        assert r.apply()["needs_confirmation"]


def test_failed_relaunch_clears_intent(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, preserve=lambda: True,
                        intent=(lambda: log.append("intent"), lambda: log.append("clear")), relaunch=lambda: False)
    r.check()
    assert not r.apply()["ok"] and log == ["intent", "clear"]


def test_installed_copy_hands_a_preservable_stream_to_bounce(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, preserve=lambda: True,
                        bounce=lambda handoff, delay: log.append(("bounce", handoff, delay)) or True,
                        quit_app=lambda: log.append("quit"))
    r.check()
    assert r.apply()["ok"] and log == [("bounce", True, 0.0)]       # bounce.py quits the primary itself


def test_installed_copy_idle_quits_then_bounces_after_delay(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), bounce=lambda h, d: log.append(("bounce", h, d)) or True,
                        quit_app=lambda: log.append("quit"))
    r.check()
    assert r.apply()["ok"] and log == [("bounce", False, 5.0), "quit"]


def test_installed_copy_refuses_unpreservable_playback(tmp_path):
    log = []
    r = ua.UpdateRunner(tmp_path, git=git_table(), busy=lambda: True, preserve=lambda: False,
                        bounce=lambda h, d: log.append(1) or True)
    r.check()
    result = r.apply(confirmed=True)
    assert not result["ok"] and "Stop it" in result["message"] and log == [] and r.state == "available"


def test_spawn_bounce_needs_the_script(tmp_path):
    assert ua.spawn_bounce(tmp_path, handoff=True) is False


def test_concurrent_check_callers_share_the_in_flight_check(tmp_path):
    import threading

    entered = threading.Event()
    release = threading.Event()
    calls = []

    def git(repo, args, timeout=30):
        if args == ["rev-parse", "--is-inside-work-tree"]:
            return "true"
        if args == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return "develop"
        if args == ["status", "--porcelain"]:
            return ""
        if args == ["fetch", "--quiet", "origin", "develop"]:
            calls.append("fetch")
            entered.set()
            assert release.wait(2)
            return ""
        if args == ["rev-list", "--count", "HEAD..origin/develop"]:
            return "0"
        return None

    r = ua.UpdateRunner(tmp_path, git=git)
    first = threading.Thread(target=r.check)
    first.start()
    assert entered.wait(2)
    second = r.check()
    assert second["state"] == "checking"
    release.set()
    first.join(2)
    assert not first.is_alive()
    assert calls == ["fetch"]
    assert r.snapshot()["state"] == "current"
