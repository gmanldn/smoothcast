import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import prune_worktrees as pw  # noqa: E402


def g(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def setup(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    g(main, "init", "-q", "-b", "develop")
    g(main, "config", "user.email", "a@b.c")
    g(main, "config", "user.name", "t")
    (main / "f").write_text("1")
    g(main, "add", "f")
    g(main, "commit", "-qm", "base")
    g(main, "update-ref", "refs/remotes/origin/develop", "HEAD")
    return main


def add(main, tmp_path, n, commit=False):
    wt = tmp_path / f"smoothcast-issue-{n}-abc"
    g(main, "worktree", "add", "-q", "-b", f"sc/issue-{n}-abc", str(wt))
    if commit:
        (wt / "x").write_text("x")
        g(wt, "add", "x")
        g(wt, "commit", "-qm", "work")
    return wt


def test_verdicts(tmp_path):
    main = setup(tmp_path)
    merged, dirty, unpushed, closed, leased = (add(main, tmp_path, 1), add(main, tmp_path, 2),
                                               add(main, tmp_path, 3, True), add(main, tmp_path, 4, True),
                                               add(main, tmp_path, 5))
    (dirty / "junk").write_text("u")  # untracked counts as dirty
    closed_head = g(closed, "rev-parse", "HEAD")
    prs = {("sc/issue-4-abc", closed_head): "CLOSED"}
    here = tmp_path / "elsewhere"
    v = lambda wt, live: pw.classify(main, wt, here=here, owner=main.resolve(), live=live, prs=prs)[0]  # noqa: E731
    assert v(merged, set()) == "merged"
    assert v(dirty, set()) == "keep"
    assert v(unpushed, set()) == "keep"
    assert v(closed, set()) == "closed-pr"
    assert v(leased, {5}) == "keep"
    assert v(merged, None) == "keep"  # unknown lease state


def test_dry_run_removes_nothing_and_apply_only_removable(tmp_path, monkeypatch):
    main = setup(tmp_path)
    merged, unpushed = add(main, tmp_path, 1), add(main, tmp_path, 3, True)
    monkeypatch.setattr(pw, "pr_index", lambda root: {})
    monkeypatch.setattr(pw, "_run", lambda root, *a, _r=pw._run: _r(root, *a) if a[0] != "fetch" else None)
    pw.prune(main, apply=False, here=tmp_path / "e", live=set())
    assert merged.exists()
    pw.prune(main, apply=True, here=tmp_path / "e", live=set())
    assert not merged.exists() and unpushed.exists()
