"""#2433: triage skips claimed, overlapping, landed and human-blocked tickets."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_pick as pick


def issue(number, labels=(), title="t"):
    return {"number": number, "title": title, "body": "", "labels": list(labels)}


def claim(number, files=(), agent="other"):
    return {"issue": number, "agent": agent, "files": set(files), "kind": "claim"}


def run(issues, claims=(), landed=frozenset(), files=None, **kw):
    files = files or {}
    return pick.triage(issues, list(claims), set(landed), "me",
                       files_of=lambda i: set(files.get(i["number"], ())), **kw)


def test_skips_labels_landed_and_claimed_and_counts_reasons():
    picks, skipped = run(
        [issue(1, ["P0", "awaiting-verification"]), issue(2, ["P0"]), issue(3, ["P0"]),
         issue(4, ["P1", "needs-human-decision"]), issue(5, ["P1"])],
        claims=[claim(3)], landed={2})
    assert [p["number"] for p in picks] == [5]
    assert sum(skipped.values()) == 4


def test_file_overlap_with_a_live_claim_is_skipped_but_tests_and_docs_do_not_block():
    picks, _ = run([issue(1, ["P0"]), issue(2, ["P0"])],
                   claims=[claim(9, ["src/streamer.py"])],
                   files={1: ["src/streamer.py"], 2: ["tests/test_x.py", "docs/a.md"]})
    assert [p["number"] for p in picks] == [2]


def test_ranks_priority_then_now_then_small_scope_and_honours_limit_and_lane():
    issues = [issue(1, ["P1", "now"]), issue(2, ["P0", "next"]), issue(3, ["P0", "now"]),
              issue(4, ["P0", "now"])]
    files = {3: ["src/a.py", "src/b.py"], 4: ["src/portal_x.py"]}
    picks, _ = run(issues, files=files, limit=3)
    assert [p["number"] for p in picks] == [4, 3, 2]
    lane, skipped = run(issues, files=files, lane="portal")
    assert [p["number"] for p in lane] == [4, 2, 1]  # 3 has files, none in the lane
    assert sum(skipped.values()) == 1


def test_landed_numbers_reads_fix_and_close_phrases_only():
    text = "fix(x): thing (Fixes #12)\nCloses #13 and resolved #14\nRefs #99 mentions only"
    assert pick.landed_numbers(text) == {12, 13, 14}


def test_normalize_issues_drops_unusable_rows_and_tolerates_null_fields():
    text = ('[null, 3, {"number": "7"}, {"number": true}, {"number": 8, "title": null, "body": null,'
            ' "labels": null}, {"number": 9, "title": "t", "labels": [null, {"name": 4}, {"name": "now"}, "x"]}]')
    rows = pick.normalize_issues(text)
    assert [r["number"] for r in rows] == [8, 9]
    assert rows[0]["title"] == "" and rows[0]["labels"] == [] and rows[0]["body"] == ""
    assert rows[1]["labels"] == ["now"]
    picks, _ = pick.triage(rows, [], set(), "me", files_of=lambda issue: set())
    assert [p["number"] for p in picks] == [9, 8]


def test_normalize_issues_exits_cleanly_on_malformed_or_non_list_json():
    import pytest
    for bad in ("{not json", '{"number": 1}', '"text"'):
        with pytest.raises(SystemExit) as info:
            pick.normalize_issues(bad)
        assert "gh issue list" in str(info.value)
    assert pick.normalize_issues("") == []


def test_a_ticket_with_an_open_sc_issue_pr_is_never_offered():
    picks, skipped = run([issue(1, ["P0"]), issue(2, ["P1"])],
                         pending={1: [(3500, "sc/issue-1-abc")]})
    assert [p["number"] for p in picks] == [2]
    assert skipped["an open ticket PR already delivers it"] == 1


def test_unavailable_reason_names_the_pr_or_the_live_claim_and_spares_my_own():
    pending = {7: [(3500, "sc/issue-7-abc")]}
    assert "pending PR #3500" in pick.unavailable_reason(7, set(), "me", [], pending)
    assert "already claimed by other" in pick.unavailable_reason(8, set(), "me", [claim(8)], {})
    assert pick.unavailable_reason(8, set(), "me", [claim(8, agent="me")], {}) is None
    assert pick.unavailable_reason(9, set(), "me", [claim(8)], {}) is None


def test_expired_claims_free_the_ticket_and_live_ones_hold_it():
    from datetime import timedelta
    import agent
    now = agent.utcnow()
    events = [{"issue": 5, "agent": "other", "kind": "claim", "files": set(), "ttl": 30,
               "at": now - timedelta(minutes=31)},
              {"issue": 6, "agent": "other", "kind": "claim", "files": set(), "ttl": 30,
               "at": now - timedelta(minutes=5)}]
    live = agent.active_claims(events, now)
    picks, _ = run([issue(5, ["P0"]), issue(6, ["P0"])], claims=live)
    assert [p["number"] for p in picks] == [5]
