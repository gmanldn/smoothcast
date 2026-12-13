"""Per-command GitHub REST call budgets, measured on one recording fake (#6994).

The 5,000/hr token is shared by every agent, so a command that quietly grows a
call fails here. Counts are by endpoint family, never against production.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
import ticket_digest as td

# Upper bounds per command: measured today plus none spare. Raise only with a reason.
BUDGET = {"board": 4, "digest --next": 3}


def family(argv):
    path = next((a for a in argv if "/" in a and not a.startswith("-")), argv[1] if len(argv) > 1 else "")
    verb = "POST" if "-f" in argv or "--input" in argv else next(
        (argv[i + 1] for i, a in enumerate(argv) if a == "-X"), "GET")
    path = re.sub(r"\?.*", "", path)
    path = re.sub(r"/\d+", "/#", path)
    return f"{verb} {argv[0]} {path}" if argv[0] != "api" else f"{verb} {path}"


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    calls = Counter()

    def fake(argv, timeout=30):
        calls[family(list(argv))] += 1
        return json.dumps([])

    monkeypatch.setenv("SC_FEED_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(td, "_run_gh", fake)
    agent._feed_memo.clear()
    agent._feed_dir_cache.clear()
    monkeypatch.setattr(agent, "FEED_SHARED_TTL_S", 0)
    return calls


def test_board_stays_inside_its_call_budget(recorder, capsys):
    agent.cmd_board(None)
    total = sum(recorder.values())
    print("board", total, dict(recorder))
    assert 0 < total <= BUDGET["board"], dict(recorder)


def test_digest_next_stays_inside_its_call_budget(recorder, capsys):
    td.main(["--next"])
    total = sum(recorder.values())
    print("digest --next", total, dict(recorder))
    assert 0 < total <= BUDGET["digest --next"], dict(recorder)
