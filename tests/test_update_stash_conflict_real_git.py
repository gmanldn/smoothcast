"""Real git: a stashed local edit that conflicts with the update must never be left as
conflict markers in source files when the restart fails (#711)."""
import subprocess

import update_action as ua


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": str(repo)}).stdout


def make(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    git(work, "checkout", "-q", "-b", "develop")
    (work / "app.py").write_text("line = 1\n")
    git(work, "add", "app.py")
    git(work, "commit", "-qm", "base")
    git(work, "push", "-q", "origin", "develop")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "app.py").write_text("line = 2\n")
    git(other, "commit", "-qam", "upstream")
    git(other, "push", "-q", "origin", "develop")
    (work / "app.py").write_text("line = 99\n")      # the user's own edit to the same line
    return work


def test_failed_restart_never_leaves_conflict_markers_in_source(tmp_path):
    work = make(tmp_path)
    r = ua.UpdateRunner(work, git=lambda repo, args, timeout=30: _run(repo, args), relaunch=lambda: False)
    assert r.check()["state"] == "blocked"
    out = r.stash_and_update(confirmed=True)
    text = (work / "app.py").read_text()
    assert "<<<<<<<" not in text and "=======" not in text, text
    assert out["ok"] is False
    assert text == "line = 2\n"                       # the updated source, intact
    assert "line = 99" in git(work, "stash", "show", "-p", "stash@{0}")   # the edit is still safe
    assert git(work, "status", "--porcelain", "--untracked-files=no") == ""


def _run(repo, args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None
