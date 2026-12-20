"""release finds the claim holder by ticket (#2315); start reports related work. No network."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
from test_agent_coordination import NOW, marker_comment


def _live(*holders):
    return [marker_comment(i + 1, 77, 5, who, ["src/a.py"]) for i, who in enumerate(holders)]


def test_local_holders_include_sibling_worktrees_but_never_foreign_claims(monkeypatch):
    monkeypatch.setattr(agent, "issue_comments", lambda n: _live("agent-sibling", "agent-foreign", "agent-me"))
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "local_agent_ids", lambda: {"agent-sibling", "agent-other"})
    assert agent.local_holders(77, "agent-me") == ["agent-me", "agent-sibling"]


def test_release_posts_for_every_local_holder_not_the_calling_worktree(monkeypatch, capsys):
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-caller")
    monkeypatch.setattr(agent, "local_holders", lambda n, me: ["agent-old"])
    posted = []
    monkeypatch.setattr(agent, "release", lambda n, note, as_agent=None: posted.append((n, as_agent)))
    assert agent.cmd_release(SimpleNamespace(number=77, note="done")) == 0
    assert posted == [(77, "agent-old")]
    assert "agent-old" in capsys.readouterr().out


def test_release_with_no_local_claim_falls_back_to_the_caller(monkeypatch):
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-caller")
    monkeypatch.setattr(agent, "local_holders", lambda n, me: [])
    posted = []
    monkeypatch.setattr(agent, "release", lambda n, note, as_agent=None: posted.append(as_agent))
    agent.cmd_release(SimpleNamespace(number=5, note="x"))
    assert posted == ["agent-caller"]


def test_local_agent_ids_read_every_worktree_identity(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    (git / "worktrees" / "a").mkdir(parents=True)
    (git / "worktrees" / "b").mkdir(parents=True)
    (git / "worktrees" / "a" / "sc-agent-id").write_text("agent-aaa\n")
    (git / "worktrees" / "b" / "sc-agent-id").write_text("agent-bbb\n")
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=".git\n"))
    assert agent.local_agent_ids() == {"agent-aaa", "agent-bbb"}


def test_related_work_lists_open_prs_commits_and_similar_issues(monkeypatch):
    def runner(*args):
        if args[0] == "pr":
            return SimpleNamespace(stdout=json.dumps([{"number": 9, "title": "feat: tracker book"}]))
        return SimpleNamespace(stdout=json.dumps([{"number": 5, "title": "same topic"}, {"number": 77, "title": "me"}]))

    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="abc123 feat: x (#77)\n", returncode=0)
                        if a and a[0][:2] == ["git", "log"] else real(*a, **k))
    lines = agent.related_work(77, {"title": "Managed tracker harvesting pipeline"}, runner=runner)
    assert any("open PR #9" in line for line in lines)
    assert any("recent develop commit: abc123" in line for line in lines)
    assert any("similar open issue #5" in line for line in lines)
    assert not any("#77:" in line for line in lines)


def test_related_work_survives_garbage_from_gh(monkeypatch):
    bad = lambda *a: SimpleNamespace(stdout="not json")  # noqa: E731
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=1))
    assert agent.related_work(1, {"title": "Whatever words here"}, runner=bad) == []


def test_coordinator_live_only_while_the_lease_is_unexpired(monkeypatch):
    import json as _json
    monkeypatch.setattr(agent.agent_network, "remote_command", lambda *a, **k: SimpleNamespace(returncode=0))
    real = subprocess.run
    body = {"v": _json.dumps({"holder": "h", "expires": 2000})}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=body["v"], returncode=0)
                        if a and a[0][:2] == ["git", "show"] else real(*a, **k))
    assert agent.coordinator_live(now=1000) is True
    assert agent.coordinator_live(now=2000) is False          # expired
    body["v"] = "not json"
    assert agent.coordinator_live(now=1000) is False           # malformed lease: classic path


def test_no_lease_ref_means_classic_shipping(monkeypatch):
    monkeypatch.setattr(agent.agent_network, "remote_command", lambda *a, **k: SimpleNamespace(returncode=128))
    assert agent.coordinator_live(now=1) is False
