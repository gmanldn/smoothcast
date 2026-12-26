"""#8968: ``agent.py adopt N`` takes over only a provably idle, unowned PR (real git, fake GitHub)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
import agent_adopt

BRANCH = "sc/issue-7-hosted"


def iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def comment(cid: int, body: str, minutes_ago: float) -> dict:
    return {"id": cid, "issue": 7, "body": body, "created_at": iso(minutes_ago),
            "updated_at": iso(minutes_ago), "author_association": "OWNER"}


def claim(cid: int, who: str, minutes_ago: float, ttl: int = 30) -> dict:
    return comment(cid, f"Claim: {who}\n{agent.claim_marker(who, ['src/x.py'], ttl)}", minutes_ago)


class World:
    def __init__(self, tmp: Path, monkeypatch):
        self.origin, self.root, self.pool = tmp / "origin.git", tmp / "root", tmp / "pool"
        self.sh(tmp, "init", "-q", "--bare", "-b", "develop", str(self.origin))
        self.sh(tmp, "clone", "-q", str(self.origin), str(self.root))
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid")):
            self.sh(self.root, "config", key, value)
        self.commit("src/version.py", "1\n", "base", 500)
        self.sh(self.root, "push", "-q", "origin", "HEAD:develop")
        self.sh(self.root, "checkout", "-q", "-b", "author")
        self.commit("src/x.py", "x\n", "feat: hosted work (Refs #7)", 120)
        self.publish()
        self.comments, self.pushes, self.posted, self.released, self.claimed = [], [self.push_row(120)], [], [], []
        self.prs = [(11, BRANCH)]
        self.repo_name = agent.REPO
        self.confirm = True
        monkeypatch.setattr(agent, "ROOT", self.root)
        monkeypatch.setenv("SC_WORKTREE_POOL", str(self.pool))
        monkeypatch.delenv("SC_AGENT", raising=False)
        monkeypatch.setattr(agent, "gh", self.gh)
        monkeypatch.setattr(agent, "load_issue", lambda n: {"state": "open", "title": "t", "body": ""})
        monkeypatch.setattr(agent, "open_ticket_prs", lambda: {7: list(self.prs)} if self.prs else {})
        monkeypatch.setattr(agent, "issue_comments", lambda n: list(self.comments))
        monkeypatch.setattr(agent, "issue_context_packet", lambda *a: "brief")
        monkeypatch.setattr(agent, "cmd_claim", self.claim)
        monkeypatch.setattr(agent, "release", lambda n, note: self.released.append(note))
        # Adopt never prints git's stderr; keep it so an unexpected refusal here is diagnosable (#9956).
        self.git_errors: list[str] = []
        remote = agent.agent_network.remote_command

        def recorded(args, **kw):
            done = remote(args, **kw)
            if done.returncode:
                self.git_errors.append(done.stderr)
            return done

        monkeypatch.setattr(agent.agent_network, "remote_command", recorded)

    @staticmethod
    def sh(cwd, *args, env=None) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, path: str, text: str, subject: str, minutes_ago: float) -> str:
        file = self.root / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(text)
        self.sh(self.root, "add", path)
        import os
        when = iso(minutes_ago)
        self.sh(self.root, "commit", "-q", "-m", subject,
                env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})
        return self.sh(self.root, "rev-parse", "HEAD")

    def publish(self) -> None:
        self.head = self.sh(self.root, "rev-parse", "HEAD")
        self.sh(self.root, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
        # The adopting host has seen the branch's objects but keeps no local branch for it.
        self.sh(self.root, "checkout", "-q", "--detach")
        self.sh(self.root, "branch", "-q", "-D", "author")
        self.sh(self.root, "checkout", "-q", "-b", "author")

    def push_row(self, minutes_ago: float, before: str = "0" * 40, kind: str = "branch_creation") -> dict:
        return {"timestamp": iso(minutes_ago), "before": before, "after": self.head, "activity_type": kind}

    def gh(self, *args):
        if args[0] == "-X":
            self.posted.append(args[-1])
            return {"id": 5} if self.confirm else None
        if "/activity?" in args[0]:
            return self.pushes
        return {"state": "open", "base": {"ref": "develop"},
                "head": {"ref": BRANCH, "sha": self.head, "repo": {"full_name": self.repo_name}}}

    def claim(self, a) -> int:
        self.claimed.append(a)
        a.effective_ttl = 30
        return 0

    def adopt(self) -> int:
        return agent.main(["adopt", "7", "--why", "hosted session  ended"])

    def trees(self) -> list[Path]:
        return list(self.pool.glob("*")) if self.pool.exists() else []


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def assert_refused(world, capsys, why: str) -> None:
    assert world.adopt() == 3
    out = capsys.readouterr().out
    assert why in out, f"{out}git stderr: {world.git_errors}"
    assert not world.trees() and not world.posted


def test_adopts_idle_pr_without_touching_the_remote(world):
    before = world.sh(world.origin, "for-each-ref")
    assert world.adopt() == 0
    (tree,) = world.trees()
    assert world.sh(tree, "rev-parse", "HEAD") == world.head
    assert world.sh(tree, "branch", "--show-current") == BRANCH
    assert world.sh(world.origin, "for-each-ref") == before
    admin = Path(world.sh(tree, "rev-parse", "--absolute-git-dir"))
    journal = json.loads((admin / "sc-agent-task.json").read_text())
    assert (journal["issue"], journal["branch"], journal["files"]) == (7, BRANCH, ["src/x.py"])
    identity = (admin / "sc-agent-id").read_text().strip()
    (body,) = world.posted
    assert identity in body and "Why: hosted session ended" in body and world.head in body
    assert world.claimed[0].files == "src/x.py" and not world.released


def test_live_claim_refuses_before_claiming(world, capsys):
    world.comments = [claim(1, "other", 50, ttl=180)]
    assert_refused(world, capsys, "live claim")
    assert not world.claimed


def test_recent_claim_and_release_refuse(world, capsys):
    world.comments = [claim(1, "other", 10), comment(2, "Released: other. done\n<!-- sc-release v1 agent=other -->", 5)]
    assert_refused(world, capsys, "claim activity")


def test_recent_progress_refuses(world, capsys):
    world.comments = [comment(1, "Progress: half done", 5)]
    assert_refused(world, capsys, "progress")


def test_a_deferred_start_does_not_count_as_author_activity(world):
    reason = agent.pending_pr_reason([(11, BRANCH)])
    world.comments = [claim(1, "me-1", 5), comment(2, f"Released: me-1. {reason}\n<!-- sc-release v1 agent=me-1 -->", 5)]
    assert world.adopt() == 0


def test_recent_source_commit_refuses(world, capsys):
    world.commit("src/y.py", "y\n", "more", 3)
    world.publish()
    world.pushes = [world.push_row(120)]
    assert_refused(world, capsys, "less than 30 minutes old")


def test_coordinator_patch_commit_does_not_count(world):
    old = world.head
    world.commit("src/version.py", "2\n", f"chore(version): advance {agent.ship_patch.MARKER}", 2)
    world.publish()
    world.pushes = [world.push_row(2, before=old, kind="push"), world.push_row(120)]
    assert world.adopt() == 0


def test_coordinator_develop_merge_does_not_count(world):
    author = world.head
    world.sh(world.root, "checkout", "-q", "-B", "dev", "origin/develop")
    world.commit("src/other.py", "o\n", "other ticket", 2)
    world.sh(world.root, "push", "-q", "origin", "HEAD:develop")
    world.sh(world.root, "checkout", "-q", "-B", "author", author)
    world.sh(world.root, "merge", "-q", "--no-ff", "-m", agent.INTEGRATION_MERGE, "dev")
    world.publish()
    world.pushes = [world.push_row(2, before=author, kind="push")]
    assert world.adopt() == 0


def test_patch_subject_that_edits_source_is_the_authors(world, capsys):
    world.commit("src/y.py", "y\n", f"sneaky {agent.ship_patch.MARKER}", 3)
    world.publish()
    assert_refused(world, capsys, "less than 30 minutes old")


def test_failed_fetch_names_the_ref_and_kind_but_not_gits_text(world, capsys):
    world.sh(world.root, "remote", "set-url", "origin", str(world.pool / "gone.git"))
    assert_refused(world, capsys, "(fetch -q origin develop: exit 128, ")
    assert "gone.git" in world.git_errors[0]


@pytest.mark.parametrize("rows,why", [
    (lambda w: [w.push_row(5)], "pushed to"),                       # old commit dates, fresh push
    (lambda w: [w.push_row(5, before="1" * 40, kind="force_push")], "force_push"),
    (lambda w: [], "push history"),
    (lambda w: None, "push history"),
    (lambda w: [{**w.push_row(5), "timestamp": "?"}], "timestamp"),
])
def test_push_history_fails_closed(world, capsys, rows, why):
    world.pushes = rows(world)
    assert_refused(world, capsys, why)


def test_forks_and_ambiguous_prs_refuse(world, capsys):
    world.repo_name = "someone/fork"
    assert_refused(world, capsys, "same-repository")
    world.prs = [(11, BRANCH), (12, "sc/issue-7-two")]
    assert_refused(world, capsys, "found 2")
    world.prs = []
    assert_refused(world, capsys, "found 0")


def test_existing_worktree_refuses(world, capsys, tmp_path):
    world.sh(world.root, "worktree", "add", "-q", "-b", "sc/issue-7-mine", str(tmp_path / "mine"))
    assert_refused(world, capsys, "already has a worktree")


def test_differing_local_branch_is_left_alone(world, capsys):
    world.sh(world.root, "branch", BRANCH, "origin/develop")
    assert_refused(world, capsys, "differs from the PR head")
    assert world.sh(world.root, "rev-parse", BRANCH) != world.head


def test_change_during_claim_releases_and_creates_nothing(world, capsys, monkeypatch):
    def race(a):
        world.comments = [claim(1, "rival", 0)]
        return world.claim(a)
    monkeypatch.setattr(agent, "cmd_claim", race)
    assert_refused(world, capsys, "live claim")
    assert world.released == ["adopt aborted: Refused"]


def test_lost_claim_creates_nothing(world, monkeypatch):
    monkeypatch.setattr(agent, "cmd_claim", lambda a: 3)
    assert world.adopt() == 3
    assert not world.trees() and not world.posted


def test_unrecorded_adoption_is_undone(world, capsys):
    world.confirm = False
    assert world.adopt() == 3
    assert not world.trees() and world.released == ["adopt aborted: Refused"]
    assert not world.sh(world.root, "branch", "--list", BRANCH)


def test_blank_reason_is_rejected(world):
    assert agent.main(["adopt", "7", "--why", "  "]) == 2
    assert agent_adopt.IDLE == timedelta(minutes=30)


@pytest.mark.parametrize("history", ["bookkeeping_then_work", "work_then_bookkeeping", "orphan"])
def test_bookkeeping_release_does_not_hide_other_claim_activity(world, capsys, history):
    who = "reused-agent"
    reason = agent.pending_pr_reason([(11, BRANCH)])

    def released(cid, note, minutes):
        return comment(cid, f"Released: {who}. {note}\n<!-- sc-release v1 agent={who} -->", minutes)

    if history == "bookkeeping_then_work":
        world.comments = [claim(1, who, 120), released(2, reason, 119),
                          claim(3, who, 10), released(4, "finished work", 5)]
    elif history == "work_then_bookkeeping":
        world.comments = [claim(1, who, 12), released(2, "finished work", 11),
                          claim(3, who, 5), released(4, reason, 4)]
    else:
        world.comments = [released(1, reason, 5)]
    assert_refused(world, capsys, "claim activity")
    assert not world.claimed
