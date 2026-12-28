"""#2433: dispatch skips landed and owner-only tickets and says why."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_dispatch as d


def log(*records):
    return "".join(f"{sha}\x1f{ts}\x1f{body}\x1e\n" for sha, ts, body in records)


def comment(body, when):
    return {"body": body, "created_at": when}


def test_parse_log_separates_closers_from_refs():
    closers, refs = d.parse_log(log(("a" * 40, 200, "fix: x\n\nFixes #7"),
                                    ("b" * 40, 300, "slice (Refs #8)")))
    assert closers == {7: (200.0, "a" * 10)}
    assert refs == {8: 300.0}


def test_refs_alone_never_marks_landed():
    assert d.assess(8, set(), [], d.parse_log(log(("b" * 40, 300, "Refs #8")))[0]) is None


def test_fixes_commit_newer_than_handover_is_landed_older_is_not():
    closers = {7: (200.0, "abc")}
    old = [comment("Handover: more", "1970-01-01T00:01:00Z")]   # t=60 < 200
    new = [comment("Handover: more", "1970-01-01T00:10:00Z")]   # t=600 > 200
    assert d.assess(7, set(), old, closers).bucket == "landed"
    assert d.assess(7, set(), new, closers) is None


def test_owner_labels_and_hardware_handover_are_owner_bucket():
    for label in ("needs-human", "awaiting-verification", "verify-close"):
        assert d.assess(1, {label}, [], {}).bucket == "owner"
    v = d.assess(2, set(), [comment("Handover: only hardware check on a real receiver remains",
                                    "2026-01-01T00:00:00Z")], {})
    assert v.bucket == "owner" and "hardware" in v.evidence


def test_latest_handover_wins():
    cs = [comment("Handover: needs the owner", "2026-01-01T00:00:00Z"),
          comment("Handover: implement the parser slice", "2026-01-02T00:00:00Z")]
    assert d.assess(3, set(), cs, {}) is None


# --- #3270: swarm dispatch rules -------------------------------------------------

def handover(agent, empty, n):
    return {"id": n, "created_at": f"2026-12-04T0{n}:00:00Z",
            "body": f"Progress: x\nHandover: y\n{d.handover_marker(agent, empty)}"}


def test_handover_marker_round_trips_and_plain_handovers_are_not_empty():
    assert d.handover_marker("agent-1", True) == "<!-- sc-handover v1 agent=agent-1 empty=1 -->"
    assert d.empty_streak([handover("a", True, 1)]) == ["a"]
    assert d.empty_streak([handover("a", False, 1)]) == []


def test_two_distinct_agents_reporting_nothing_shipped_stop_dispatch():
    both = [handover("a", True, 1), handover("b", True, 2)]
    verdict = d.assess(5, set(), both, {})
    assert verdict and verdict.bucket == "owner" and "nothing shipped" in verdict.reason


def test_same_agent_twice_or_a_shipped_handover_in_between_does_not_stop():
    assert d.assess(5, set(), [handover("a", True, 1), handover("a", True, 2)], {}) is None
    assert d.assess(5, set(), [handover("a", True, 1), handover("b", False, 2), handover("c", True, 3)], {}) is None


def test_cooldown_blocks_same_agent_briefly_after_release_or_skip():
    assert d.in_cooldown({5: 1000.0}, 5, now=1000.0 + 60, minutes=10)
    assert not d.in_cooldown({5: 1000.0}, 5, now=1000.0 + 601, minutes=10)
    assert not d.in_cooldown({}, 5, now=1.0)


def test_hot_cap_allows_one_ticket_per_hot_file_and_penalises_hot_overlap():
    hot = {"src/portal.py"}
    live = [{"issue": 1, "files": {"src/portal.py"}}]
    assert d.hot_blocked(2, {"src/portal.py", "src/a.py"}, hot, live)
    assert not d.hot_blocked(1, {"src/portal.py"}, hot, live)          # own claim
    assert not d.hot_blocked(2, {"src/a.py"}, hot, live)
    assert not d.hot_blocked(2, {"src/portal.py"}, hot, [])
    assert d.spread_penalty({"src/portal.py", "src/b.py"}, hot, {"src/b.py"}) > d.spread_penalty({"src/c.py"}, hot, set())
    assert d.spread_penalty({"src/c.py"}, hot, set()) == 0


def test_explain_lists_each_reason():
    assert d.explain(7, "owner", "two agents reported nothing shipped") == \
        "#7 not dispatched (owner): two agents reported nothing shipped"
    assert d.owner_queue([(3, d.Verdict("landed", "r", "e")), (4, d.Verdict("owner", "q", "ev"))]) == \
        ["#3 landed: r [e]", "#4 owner: q [ev]"]


def test_next_parser_accepts_owner_queue_flag():
    import agent
    assert agent.build_parser().parse_args(["next", "--owner-queue"]).owner_queue is True


def test_release_log_round_trips_and_expires(tmp_path):
    log = tmp_path / "released.json"
    d.note_released(log, 7, now=1000.0)
    assert d.load_released(log, now=1100.0) == {7: 1000.0}
    assert d.load_released(log, now=1000.0 + 601) == {}
    log.write_text("not json")
    assert d.load_released(log, now=1.0) == {}


# #9357: the merged sentence that closed a ticket, verbatim. GitHub ignores the negation.
_HELD_OPEN = "This does not close #9062: it stays open for the private runner.\n\nRefs #9062"


def test_negated_sentence_is_not_landed_anywhere(monkeypatch):
    import agent
    import agent_pick
    closers, refs = d.parse_log(log(("6" * 40, 200, _HELD_OPEN)))
    assert closers == {} and refs == {9062: 200.0}
    assert agent_pick.landed_numbers(_HELD_OPEN) == set()
    monkeypatch.setattr(agent, "git", lambda *a, **k: f"{'6' * 40}\x1f{_HELD_OPEN}\x1e\n")
    assert agent.closing_commits(9062, "a..b") == set()


@pytest.mark.parametrize("text", [
    *(f"{word} #5" for word in ("close", "closes", "closed", "fix", "fixes", "fixed",
                                "resolve", "resolves", "Resolved")),
    "Not a refactor: fixes #5", "does not regress and fixes #5", "not only fixes #5",
    "kept or not\n\nFixes #5", "This does not close #6. Fixes #5",
])
def test_real_closing_references_are_still_detected(text, monkeypatch):
    import agent
    import agent_pick
    assert set(d.parse_log(log(("c" * 40, 200, text)))[0]) == {5}
    assert agent_pick.landed_numbers(text) == {5}
    monkeypatch.setattr(agent, "git", lambda *a, **k: f"{'c' * 40}\x1f{text}\x1e\n")
    assert agent.closing_commits(5, "a..b") == {"c" * 40}


@pytest.mark.parametrize("text", [
    "doesn't fix #5", "will never resolve #5", "cannot close #5", "not yet fixed #5",
    "does **not** close #5", "this does not\nclose #5", "lands without closes #5",
])
def test_negated_forms_are_not_landed(text):
    assert d.parse_log(log(("c" * 40, 200, text)))[0] == {}


@pytest.mark.parametrize("text", [
    _HELD_OPEN, "fix: #5 crash", "Closes: #5", "FIXES owner/repo#5", "resolve\n#5",
    "closed https://github.com/owner/repo/issues/5",
])
def test_ship_guard_refuses_what_github_acts_on(text, monkeypatch, capsys):
    import agent
    monkeypatch.setattr(agent, "git", lambda *a, **k: f"abc1234\x1f{text}\x1e\n")
    assert agent.closing_text_refused() is True
    assert "commit abc1234" in capsys.readouterr().out
    assert agent.closing_text_refused({"PR body": text}, commits=False) is True


def test_ship_guard_passes_plain_references(monkeypatch):
    import agent
    text = "fix: a prefix #5 and hotfix (Refs #5)\n\nRefs #5\nFast-gate: fixtures #5"
    monkeypatch.setattr(agent, "git", lambda *a, **k: f"abc1234\x1f{text}\x1e\n")
    assert agent.closing_text_refused({"PR title": "fix: x", "PR body": None}) is False


@pytest.mark.parametrize("subject", ["test: gate it\n\nThis does not close #5.", "fix: #5 crash"])
def test_queued_submission_refuses_before_any_push(subject, monkeypatch):
    import agent
    source = "a" * 40
    branch = "sc/issue-5-x"
    task = {"issue": 5, "branch": branch}
    answers = {("branch", "--show-current"): branch, ("status", "--porcelain"): "",
               ("rev-parse", "HEAD"): source}
    monkeypatch.setattr(agent, "queued_receipt",
                        lambda t: {"sha": source, "remote_sha": "", "pr": None})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a: True)
    monkeypatch.setattr(agent, "branch_diff", lambda: [])
    monkeypatch.setattr(agent, "queue_json", lambda *a: [])
    monkeypatch.setattr(agent, "git", lambda *a, **k: (
        f"abc1234\x1f{subject}\x1e\n" if "origin/develop..HEAD" in a else
        subject.split("\n")[0] if a[0] == "log" else answers.get(a, "")))

    def publish(*_args, **_kwargs):
        raise AssertionError("published despite a closing keyword")

    real_run = agent.subprocess.run
    monkeypatch.setattr(agent.subprocess, "run", lambda cmd, *a, **k: (
        publish() if "ls-remote" in cmd else real_run(cmd, *a, **k)))
    monkeypatch.setattr(agent.agent_network, "remote_command", publish)
    monkeypatch.setattr(agent, "gh_cli", publish)
    assert agent.resume_queued_shipment(task) == 2
