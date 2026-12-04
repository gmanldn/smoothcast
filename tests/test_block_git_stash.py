"""#3562: worktrees share one refs/stash, so the hook refuses stash writes but not reads."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "claude_hooks"))
import block_git_stash as hook  # noqa: E402


@pytest.mark.parametrize("command", [
    "git stash", "git stash push -q scripts/agent.py", "git stash pop -q", "git stash apply",
    "git stash drop", "git stash -u", "git -C /tmp/wt stash save wip", "cd /wt && git stash",
    "git status; git stash pop", "GIT_DIR=x git stash", "/usr/bin/git stash clear",
    "ruff check . && git stash push -q f && pytest; git stash pop -q",
])
def test_stash_writes_are_blocked(command):
    assert hook.blocked(command)


@pytest.mark.parametrize("command", [
    "git stash list", "git stash show -p stash@{0}", "git status", "git log --grep stash",
    "echo 'never git stash here'", "grep -n stash docs/agents/workflow.md", "",
])
def test_reads_and_mentions_are_allowed(command):
    assert not hook.blocked(command)


def test_hook_protocol_exit_two_with_reason_and_fails_open():
    def run(payload: str):
        return subprocess.run([sys.executable, str(ROOT / "scripts/claude_hooks/block_git_stash.py")],
                              input=payload, capture_output=True, text=True, timeout=30)
    refused = run(json.dumps({"tool_input": {"command": "git stash pop"}}))
    assert refused.returncode == 2 and "refs/stash" in refused.stderr
    assert run(json.dumps({"tool_input": {"command": "git stash list"}})).returncode == 0
    assert run("not json").returncode == 0


def test_settings_wire_both_guards_to_bash():
    settings = json.loads((ROOT / ".claude/settings.json").read_text("utf-8"))
    commands = [h["command"] for e in settings["hooks"]["PreToolUse"] if e["matcher"] == "Bash"
                for h in e["hooks"]]
    assert any("block_gui_launch.py" in c for c in commands)
    assert any("block_git_stash.py" in c for c in commands)


def test_ship_and_start_warn_about_this_branchs_shared_stash_entries(monkeypatch, capsys):
    sys.path.insert(0, str(ROOT / "scripts"))
    import agent
    listing = ("stash@{0}: WIP on sc/issue-9-aaa: 1234567 mine\n"
               "stash@{1}: On sc/issue-9-aaa: named\n"
               "stash@{2}: WIP on sc/issue-10-bbb: 89abcde someone else\n"
               "stash@{3}: WIP on (no branch): 0000000 unattributable\n")
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, listing, ""))
    assert len(agent.own_stash_entries("sc/issue-9-aaa")) == 2
    assert agent.own_stash_entries("sc/issue-11-ccc") == []
    assert agent.own_stash_entries(None) == []
    agent.warn_own_stash("sc/issue-9-aaa")
    out = capsys.readouterr().out
    assert "WARNING: 2 shared git stash entries" in out and "never stash" in out
    agent.warn_own_stash("sc/issue-11-ccc")
    assert capsys.readouterr().out == ""
