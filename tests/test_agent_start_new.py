"""#2341: ``agent.py start --new`` files its own issue and claims only that."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def _done(out="", err="", code=0):
    return subprocess.CompletedProcess([], code, out, err)


def test_create_issue_passes_title_and_labels_and_returns_number(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "gh_cli", lambda *a: seen.append(a) or _done("https://github.com/o/r/issues/77\n"))
    assert agent.create_issue("  fix   the thing ", "P1, enhancement") == 77
    args = seen[0]
    assert args[args.index("--title") + 1] == "fix the thing"
    assert [args[i + 1] for i, v in enumerate(args) if v == "--label"] == ["P1", "enhancement"]


def test_create_issue_failure_and_empty_title_exit(monkeypatch):
    monkeypatch.setattr(agent, "gh_cli", lambda *a: _done("", "boom", 1))
    with pytest.raises(SystemExit):
        agent.create_issue("x")
    with pytest.raises(SystemExit):
        agent.create_issue("   ")


def test_start_new_claims_only_the_created_issue(monkeypatch):
    claimed = []
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "create_issue", lambda title, labels="P1": 4242)
    monkeypatch.setattr(agent, "_start_ticket", lambda a, n: claimed.append(n) or 0)
    monkeypatch.setattr(agent, "ranked_candidates", lambda a: pytest.fail("must not auto-pick"))
    ns = argparse.Namespace(number=None, new="ad hoc", new_label="P1", files="")
    assert agent.cmd_start(ns) == 0
    assert claimed == [4242]


def test_start_new_rejects_an_explicit_number(monkeypatch):
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    with pytest.raises(SystemExit):
        agent.cmd_start(argparse.Namespace(number=5, new="x", new_label="P1", files=""))


def test_new_tickets_respect_the_2_8_scope_freeze(capsys):
    assert agent.frozen_scope_labels("release-2.8.0, P0, enhancement") == ["release-2.9.0", "P0", "enhancement"]
    assert "frozen" in capsys.readouterr().out
    for exempt in ("bug", "regression", "2.8-must-ship"):
        assert agent.frozen_scope_labels(f"release-2.8.0,P0,{exempt}") == ["release-2.8.0", "P0", exempt]
    assert agent.frozen_scope_labels("P1, enhancement, P1,") == ["P1", "enhancement"]
    assert capsys.readouterr().out == ""
