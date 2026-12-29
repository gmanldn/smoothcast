"""start --files without a number picks a ticket whose scope matches, never an arbitrary one."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

pytestmark = pytest.mark.usefixtures("no_live_pull_requests")


def _setup(monkeypatch, candidates):
    calls = []
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "ranked_candidates", lambda a: (candidates, [], [], set(), "me"))

    def pick(args, number):
        calls.append(number)
        return 0

    monkeypatch.setattr(agent, "_start_ticket", pick)
    return calls


def _run(argv):
    return agent.cmd_start(agent.build_parser().parse_args(argv))


def test_files_pick_best_ranked_ticket_with_intersecting_scope(monkeypatch):
    cands = [(100, 1, {}, {"src/a.py"}, ()), (90, 2, {}, {"src/x.py", "src/y.py"}, ()),
             (80, 3, {}, {"src/x.py"}, ())]
    calls = _setup(monkeypatch, cands)
    assert _run(["start", "--files", "src/x.py, src/z.py"]) == 0
    assert calls == [2]


def test_files_without_match_claims_nothing_and_offers_new(monkeypatch, capsys):
    calls = _setup(monkeypatch, [(100, 1, {}, {"src/a.py"}, ()), (90, 2, {}, set(), ())])
    assert _run(["start", "--files", "src/x.py"]) != 0
    assert calls == []
    out = capsys.readouterr().out
    assert 'start --new "title" --files src/x.py' in out


def test_files_skip_dependency_blocked_matches(monkeypatch):
    calls = _setup(monkeypatch, [(100, 1, {}, {"src/x.py"}, (7,)), (90, 2, {}, {"src/x.py"}, ())])
    assert _run(["start", "--files", "src/x.py"]) == 0
    assert calls == [2]


def test_explicit_number_and_slot_dispatch_unchanged(monkeypatch):
    cands = [(100, n, {}, {f"src/{n}.py"} if n else set(), ()) for n in range(1, 21)]
    calls = _setup(monkeypatch, cands)
    assert _run(["start", "5", "--files", "src/nomatch.py"]) == 0
    assert _run(["start", "--worker-slot", "20"]) == 0
    assert calls == [5, 20]


def test_files_match_retries_next_match_on_definite_contention(monkeypatch):
    cands = [(100, 1, {}, {"src/x.py"}, ()), (90, 2, {}, {"src/x.py"}, ())]
    calls = []
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "ranked_candidates", lambda a: (cands, [], [], set(), "me"))

    def pick(args, number):
        calls.append(number)
        args.retry_selection = number == 1
        return 3 if number == 1 else 0

    monkeypatch.setattr(agent, "_start_ticket", pick)
    assert _run(["start", "--files", "src/x.py"]) == 0
    assert calls == [1, 2]
