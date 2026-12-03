"""UpdateRunner against real git repositories: every blocked path says what to do (#711)."""
import shutil
import subprocess

import pytest

import update_action as ua

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git required")


def _sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def pair(tmp_path):
    o = tmp_path / "origin"
    o.mkdir()
    _sh(o, "git", "init", "-q", "-b", "develop")
    for d in (o,):
        _sh(d, "git", "config", "user.email", "t@example.invalid")
        _sh(d, "git", "config", "user.name", "t")
    (o / "a.txt").write_text("1")
    (o / "sc.py").write_text("")
    _sh(o, "git", "add", ".")
    _sh(o, "git", "commit", "-qm", "one")
    _sh(tmp_path, "git", "clone", "-q", str(o), "clone")
    c = tmp_path / "clone"
    _sh(c, "git", "config", "user.email", "t@example.invalid")
    _sh(c, "git", "config", "user.name", "t")
    (o / "a.txt").write_text("2")
    _sh(o, "git", "commit", "-qam", "two")
    return o, c


def _runner(c):
    calls = {"quit": 0, "relaunch": 0}
    r = ua.UpdateRunner(c, quit_app=lambda: calls.__setitem__("quit", calls["quit"] + 1),
                        relaunch=lambda: calls.__setitem__("relaunch", calls["relaunch"] + 1) or True)
    return r, calls


def test_clean_checkout_updates_and_requests_restart(pair):
    _, c = pair
    r, calls = _runner(c)
    assert r.check()["state"] == "available"
    assert r.apply()["ok"] is True
    assert (c / "a.txt").read_text() == "2" and calls == {"quit": 1, "relaunch": 1}
    assert r.snapshot()["state"] == "restarting"


def test_dirty_tracked_file_is_blocked_naming_file_and_recovery(pair):
    _, c = pair
    (c / "a.txt").write_text("mine")
    r, _ = _runner(c)
    s = r.check()
    assert s["state"] == "blocked" and not s["can_update"]
    assert "a.txt" in s["message"] and "git stash" in s["message"]
    _sh(c, "git", "stash", "-q")
    assert r.check()["state"] == "available"  # recoverable: the button works again


def test_untracked_file_does_not_block_update(pair):
    _, c = pair
    (c / "scratch.log").write_text("x")
    r, _ = _runner(c)
    assert r.check()["state"] == "available" and r.apply()["ok"] is True


def test_untracked_collision_fails_visibly_then_recovers(pair):
    o, c = pair
    (o / "new.txt").write_text("up")
    _sh(o, "git", "add", ".")
    _sh(o, "git", "commit", "-qm", "three")
    (c / "new.txt").write_text("local")
    r, calls = _runner(c)
    assert r.check()["state"] == "available"
    out = r.apply()
    assert out["ok"] is False and r.snapshot()["state"] == "failed" and "check again" in out["message"]
    assert calls["quit"] == 0
    (c / "new.txt").unlink()
    assert r.check()["state"] == "available"


def test_wrong_branch_names_branch_and_fix(pair):
    _, c = pair
    _sh(c, "git", "checkout", "-q", "-b", "feat")
    s = _runner(c)[0].check()
    assert s["state"] == "blocked" and "'feat'" in s["message"] and "git switch develop" in s["message"]


def test_detached_head_is_explained(pair):
    _, c = pair
    _sh(c, "git", "checkout", "-q", "--detach")
    s = _runner(c)[0].check()
    assert s["state"] == "blocked" and "detached" in s["message"]


def test_diverged_is_blocked_at_check_not_after_clicking(pair):
    _, c = pair
    (c / "b.txt").write_text("l")
    _sh(c, "git", "add", ".")
    _sh(c, "git", "commit", "-qm", "local")
    r, calls = _runner(c)
    s = r.check()
    assert s["state"] == "blocked" and not s["can_update"] and "local commit" in s["message"]
    assert r.apply()["ok"] is False and calls["quit"] == 0


def test_git_missing_is_failed_with_install_hint_and_retryable(pair, monkeypatch):
    _, c = pair
    r, _ = _runner(c)
    monkeypatch.setattr(ua.shutil, "which", lambda _n: None)
    s = r.check()
    assert s["state"] == "failed" and "Git is not installed" in s["message"]
    monkeypatch.undo()
    assert r.check()["state"] == "available"


def test_git_timeout_is_failed_not_wedged(pair):
    _, c = pair

    def slow(repo, args, timeout=30):
        if args[0] == "fetch":
            return None  # what _git returns on TimeoutExpired
        return ua._git(repo, args, timeout)

    r = ua.UpdateRunner(c, git=slow)
    s = r.check()
    assert s["state"] == "failed" and "network" in s["message"]
    r._git = ua._git
    assert r.check()["state"] == "available"
