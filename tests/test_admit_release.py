"""The owner's release PR merge (#9285), against real Git and the real hosted identity gate."""
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import admit_release as admit  # noqa: E402
import check_pr_identity as guard  # noqa: E402
import integration_queue as queue  # noqa: E402

TAG = "v2.9.0"
BRANCH = f"release/{TAG}"


class FakeGitHub:
    """GitHub's part: reopening the PR runs the real gate with whatever the variable holds then."""

    def __init__(self, git, head, branch=BRANCH):
        self.git, self.head, self.branch = git, head, branch
        self.state, self.variable, self.merged = "open", None, False
        self.rows = [{"id": 1, "status": "completed", "conclusion": "failure"}]
        self.log, self.errors = [], []
        self.before_verdict = self.before_merge = lambda: None

    def pull_requests(self):
        return [{"number": 7, "headRefName": self.branch, "headRefOid": self.head,
                 "isCrossRepository": False}] if self.state == "open" else []

    def checks(self, head):
        return list(self.rows)

    def set_variable(self, value):
        self.variable = value
        self.log.append("set")

    def clear_variable(self):
        self.variable = None
        self.log.append("clear")

    def close(self, number):
        self.state = "closed"

    def reopen(self, number):
        self.state = "open"
        self.before_verdict()
        base = self.git("ls-remote", "origin", "refs/heads/develop").split()[0]
        try:
            guard.validate(base, self.head, self.branch, release_authorization=self.variable)
            verdict = "success"
        except (guard.VersionHistoryError, ValueError, RuntimeError) as exc:
            self.errors.append(str(exc))
            verdict = "failure"
        self.rows.append({"id": len(self.rows) + 1, "status": "completed", "conclusion": verdict})

    def merge(self, number, head):
        self.before_merge()
        assert head == self.head and self.rows[-1]["conclusion"] == "success"
        base = self.git("ls-remote", "origin", "refs/heads/develop").split()[0]
        merge = self.git("commit-tree", f"{head}^{{tree}}", "-p", base, "-p", head, "-m", "merge PR")
        self.git("push", "-q", "origin", f"{merge}:refs/heads/develop")
        self.merged, self.state = True, "merged"


@pytest.fixture
def release(tmp_path, monkeypatch):
    """What promote.py --apply leaves behind: tag, release branch, develop and the Runner's receipt."""
    work, remote = tmp_path / "work", tmp_path / "origin.git"
    (work / "src").mkdir(parents=True)
    monkeypatch.chdir(work)

    def git(*args, check=True):
        return subprocess.run(["git", *args], cwd=work, text=True, capture_output=True, check=check).stdout.strip()

    def commit(minor, patch):
        (work / "src/version.py").write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "develop")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("hash-object", "-w", "-t", "tree", "--stdin")  # the empty tree a lease commit names
    commit(8, 100)
    git("checkout", "-qb", "candidate")
    candidate = commit(9, 0)
    git("tag", "-a", TAG, candidate, "-m", "fixture release")
    git("checkout", "-q", "develop")
    (work / "newer.txt").write_text("newer develop", encoding="utf-8")
    base = commit(8, 101)
    git("checkout", "-q", "--detach")
    git("merge", "--no-ff", "--no-commit", candidate, check=False)
    commit(9, 0)
    head = commit(9, 1)
    git("init", "-q", "--bare", str(remote))
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", f"{base}:refs/heads/develop", f"{head}:refs/heads/{BRANCH}", f"refs/tags/{TAG}")
    receipt = tmp_path / "promotion_receipt.json"
    row = {"tag": TAG, "tag_object": git("rev-parse", f"refs/tags/{TAG}"), "head": candidate, "merge": head,
           "branch": BRANCH, "phase": "published", "release_checks": {"ready": True, "commit": candidate}}
    receipt.write_text(json.dumps(row), encoding="utf-8")
    monkeypatch.setattr(admit, "SETTLE", 0)
    return git, FakeGitHub(git, head), receipt, row


def run(github, receipt, *extra):
    return admit.main(["--tag", TAG, "--receipt", str(receipt), *extra], github=github)


def free(github):
    """No admission value and no live promotion lease are left behind."""
    _sha, record = queue.lease_read()
    return github.variable is None and (record is None or record["expires"] <= time.time())


def test_without_an_admission_the_required_check_refuses_the_release_pr(release):
    _git, github, _receipt, _row = release
    github.reopen(7)
    assert github.rows[-1]["conclusion"] == "failure" and "release admission" in github.errors[-1]


def test_the_owner_command_is_accepted_by_the_real_gate_and_leaves_nothing_behind(release):
    git, github, receipt, _row = release
    assert run(github, receipt, "--apply") == 0, github.errors
    assert github.merged and github.log == ["set", "clear"] and free(github)
    git("fetch", "-q", "origin", "develop")
    assert "PATCH = 1" in git("show", "FETCH_HEAD:src/version.py")
    assert git("show", "FETCH_HEAD:newer.txt") == "newer develop"


def test_the_default_changes_nothing(release, capsys):
    git, github, receipt, _row = release
    before = git("ls-remote", "origin")
    assert run(github, receipt) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert git("ls-remote", "origin") == before and github.log == [] and github.state == "open"


@pytest.mark.parametrize("change", [{"release_checks": {"ready": False}}, {"tag_object": "a" * 40},
                                    {"head": "a" * 40}, {"merge": "a" * 40}, {"phase": "intent"}])
def test_a_receipt_for_another_publication_is_refused_before_any_write(release, capsys, change):
    _git, github, receipt, row = release
    receipt.write_text(json.dumps({**row, **change}), encoding="utf-8")
    assert run(github, receipt, "--apply") == 1
    assert "receipt" in capsys.readouterr().err and github.log == [] and not github.merged


def move_develop(git):
    git("checkout", "-q", "--detach", "develop")
    git("commit", "-q", "--allow-empty", "-m", "another ticket")
    git("push", "-q", "origin", "HEAD:refs/heads/develop")
    return git("rev-parse", "HEAD")


def test_a_moved_develop_is_refused_and_the_rebuilt_pr_is_admitted(release, capsys):
    git, github, receipt, row = release
    base = move_develop(git)
    assert run(github, receipt, "--apply") == 1
    assert "develop moved" in capsys.readouterr().err and github.log == []
    import reconstruct_release
    branch = f"{BRANCH}-reconcile-{base}"
    made = reconstruct_release.reconstruct(Path.cwd(), base, row["head"], row["tag_object"], branch)
    git("push", "-q", "origin", f"{made['head']}:refs/heads/{branch}")
    rebuilt = FakeGitHub(git, made["head"], branch)
    assert run(rebuilt, receipt, "--apply") == 0, rebuilt.errors
    assert rebuilt.merged and free(rebuilt)


def test_a_busy_coordinator_is_never_interrupted(release, capsys):
    _git, github, receipt, _row = release
    assert queue.lease_acquire("another-host:1")
    assert run(github, receipt, "--apply") == 1
    assert "coordinator is busy" in capsys.readouterr().err
    assert github.log == [] and queue.lease_read()[1]["holder"] == "another-host:1"


@pytest.mark.parametrize("when", ["before_verdict", "before_merge"])
def test_a_failure_part_way_never_leaves_the_admission_set(release, when):
    git, github, receipt, _row = release

    def fail():
        if when == "before_verdict":
            move_develop(git)
        else:
            raise queue.Refused("GitHub refused the merge")
    setattr(github, when, fail)
    assert run(github, receipt, "--apply") == 1
    assert not github.merged and github.state == "open" and free(github)


def test_a_failed_reopen_is_tried_again(release):
    _git, github, receipt, _row = release
    real, calls = github.reopen, []

    def flaky(number):
        calls.append(number)
        if len(calls) == 1:
            raise queue.Refused("network")
        real(number)
    github.reopen = flaky
    assert run(github, receipt, "--apply") == 1
    assert len(calls) == 2 and github.state == "open" and free(github) and not github.merged


def test_the_command_reads_the_check_and_variable_the_workflow_uses():
    workflow = (ROOT / ".github/workflows/pr-identity.yml").read_text(encoding="utf-8")
    assert f"name: {admit.CHECK}\n" in workflow and f"vars.{admit.VARIABLE}" in workflow
    assert "types: [opened, synchronize, reopened," in workflow


def test_the_release_steps_admit_the_pr_before_the_tag_commit_goes_to_main():
    flow = (ROOT / "docs/RELEASE_FLOW.md").read_text(encoding="utf-8")
    steps = flow.split("to a published release\n", 1)[1].split("\n## ", 1)[0]
    order = [steps.index(part) for part in (
        "stop smoothcast-integration.service", "promote.py --apply", "admit_release.py --tag v2.9.0 --apply",
        "start smoothcast-integration.service", "--base main")]
    assert order == sorted(order) and "If develop moved" in steps and "reconstruct_release.py" in steps
