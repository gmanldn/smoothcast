import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import finish_resolve as fr  # noqa: E402


def git(root, *a):
    return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "develop")
    git(tmp_path, "config", "user.email", "a@b.c")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "f").write_text("1")
    git(tmp_path, "add", "f")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "sc/issue-1-x")
    (tmp_path / "f").write_text("2")
    git(tmp_path, "commit", "-qam", "work")
    head = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-q", "develop")
    (tmp_path / "f").write_text("2")
    git(tmp_path, "commit", "-qam", "squashed work")  # same content, different SHA
    return head, git(tmp_path, "rev-parse", "HEAD")


def fake(rows):
    return mock.Mock(returncode=0, stdout=json.dumps(rows))


def test_squash_merge_resolved_by_pr(tmp_path):
    head, squash = repo(tmp_path)
    row = [{"headRefOid": head, "baseRefName": "develop", "mergeCommit": {"oid": squash}}]
    real = subprocess.run
    with mock.patch.object(fr.subprocess, "run",
                           side_effect=lambda cmd, **kw: fake(row) if cmd[0] == "gh" else real(cmd, **kw)):
        assert fr.integrated_head(tmp_path, "sc/issue-1-x", head, "develop") == squash


def test_unmerged_or_other_head_is_refused(tmp_path):
    head, squash = repo(tmp_path)
    real = subprocess.run
    for rows in ([], [{"headRefOid": "0" * 40, "baseRefName": "develop", "mergeCommit": {"oid": squash}}]):
        with mock.patch.object(fr.subprocess, "run",
                               side_effect=lambda cmd, r=rows, **kw: fake(r) if cmd[0] == "gh" else real(cmd, **kw)):
            assert fr.integrated_head(tmp_path, "sc/issue-1-x", head, "develop") == ""


def test_ancestor_head_needs_no_gh(tmp_path):
    head, squash = repo(tmp_path)
    assert fr.integrated_head(tmp_path, "b", squash, "develop") == squash
