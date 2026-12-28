"""Agent coordination core: claims, conflicts, ranking, test selection (no network)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

pytestmark = pytest.mark.usefixtures("no_live_pull_requests")

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def comment(cid, issue, minutes_ago, body):
    return {"id": cid, "issue": issue, "created_at": iso(minutes_ago), "body": body}


def marker_comment(cid, issue, minutes_ago, who, files, ttl=90):
    return comment(cid, issue, minutes_ago, "Claim\n" + agent.claim_marker(who, files, ttl, (NOW - timedelta(minutes=minutes_ago)).timestamp()))


def claims(*comments):
    return agent.active_claims(agent.parse_events(list(comments)), NOW)


def test_structured_claim_is_live_until_ttl_then_expires():
    live = claims(marker_comment(1, 10, 20, "a1", ["src/x.py"], ttl=30))
    assert [(c["issue"], c["agent"]) for c in live] == [(10, "a1")]
    assert claims(marker_comment(1, 10, 40, "a1", ["src/x.py"], ttl=30)) == []


def test_malformed_claim_ttl_is_conservative_bounded_and_nonfatal():
    """One malformed GitHub comment must not abort every agent pick/ship."""
    assert agent.safe_claim_ttl(None) == 90
    assert agent.safe_claim_ttl("garbled") == agent.TTL_MAX
    assert agent.safe_claim_ttl("9" * 5000) == agent.TTL_MAX
    assert agent.safe_claim_ttl("-999") == agent.TTL_MIN
    malformed = marker_comment(1, 10, 150, "misconfigured", ["src/x.py"])
    malformed["body"] = malformed["body"].replace("ttl=90", "ttl=not-a-number")
    live = claims(malformed)
    assert len(live) == 1 and live[0]["ttl"] == agent.TTL_MAX
    expired = marker_comment(2, 10, 190, "misconfigured", ["src/x.py"])
    expired["body"] = expired["body"].replace("ttl=90", "ttl=not-a-number")
    assert claims(expired) == []


def test_client_future_heartbeat_cannot_create_permanent_claim():
    stale = marker_comment(13, 584, 120, "clock-skewed", ["src/a.py"], ttl=90)
    future = int((NOW + timedelta(days=180)).timestamp())
    stale["body"] = stale["body"].replace(
        "beat=" + str(int((NOW - timedelta(minutes=120)).timestamp())),
        f"beat={future}"
    )
    assert claims(stale) == []  # GitHub created_at wins over client beat.

    renewed = dict(stale, updated_at=iso(2))
    assert [x["agent"] for x in claims(renewed)] == ["clock-skewed"]

    published_release = comment(
        14, 584, 5, "Released\n<!-- sc-release v1 agent=clock-skewed -->")
    assert claims(renewed, published_release) == []  # Comment-ID order wins.


def test_release_marker_ends_only_that_agents_claim():
    release = comment(3, 10, 5, "Released\n<!-- sc-release v1 agent=a1 -->")
    live = claims(marker_comment(1, 10, 20, "a1", ["src/x.py"]),
                  marker_comment(2, 10, 19, "a2", ["src/y.py"]), release)
    assert [c["agent"] for c in live] == ["a2"]


def test_untrusted_commenters_cannot_forge_claims_or_releases():
    """Public issues accept comments from anyone; only writers arbitrate leases."""
    real = dict(marker_comment(1, 10, 20, "a1", ["src/x.py"]), author_association="OWNER")
    forged_release = dict(comment(3, 10, 5, "Released\n<!-- sc-release v1 agent=a1 -->"),
                          author_association="NONE")
    assert [c["agent"] for c in claims(real, forged_release)] == ["a1"]
    forged_claim = dict(marker_comment(4, 11, 2, "evil", ["src/y.py"], ttl=agent.TTL_MAX),
                        author_association="FIRST_TIME_CONTRIBUTOR")
    assert claims(forged_claim) == []
    legacy = dict(comment(5, 12, 2, "Claim: taking this"), author_association="CONTRIBUTOR")
    assert claims(legacy) == []
    for assoc in ("OWNER", "MEMBER", "COLLABORATOR", "owner"):
        ok = dict(marker_comment(6, 13, 2, "w", ["src/z.py"]), author_association=assoc)
        assert [c["agent"] for c in claims(ok)] == ["w"]
    assert agent.trusted_author({"author_association": None}) is True
    assert agent.trusted_author({"author_association": ""}) is False


def test_legacy_free_text_claims_and_releases_are_understood():
    text = "Claim: Claude on develop. Scope: `src/portal.py` and tests."
    live = claims(comment(1, 7, 10, text))
    assert live[0]["agent"] == "legacy" and "src/portal.py" in live[0]["files"]
    assert claims(comment(1, 7, 10, text), comment(2, 7, 5, "Work pushed. Claim released.")) == []
    assert claims(comment(1, 7, 50, text)) == []  # 45 min legacy lease
    assert claims(comment(1, 7, 3, "Claim released; first slice landed.")) == []


def test_existing_task_lease_fences_other_issue_claiming_same_production_file(monkeypatch):
    # The issue-local ledger alone cannot reveal another ticket's source claim.
    mine = marker_comment(21, 584, 3, "ours", ["src/streaming.py"])
    rival = marker_comment(22, 810, 1, "other", ["src/streaming.py"])
    monkeypatch.setattr(agent, "gh", lambda *args: [mine])
    monkeypatch.setattr(agent, "recent_comments", lambda *args: [rival])
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    assert not agent.ensure_live_task_claim(
        {"issue": 584, "files": ["src/streaming.py"]})


def test_existing_task_lease_allows_independent_other_issue(monkeypatch):
    mine = marker_comment(21, 584, 3, "ours", ["src/streaming.py"])
    unrelated = marker_comment(22, 810, 1, "other", ["src/portal.py"])
    monkeypatch.setattr(agent, "gh", lambda *args: [mine])
    monkeypatch.setattr(agent, "recent_comments", lambda *args: [unrelated])
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    assert agent.ensure_live_task_claim({"issue": 584, "files": ["src/streaming.py"]})


def test_expired_task_reclaims_at_its_original_duration(monkeypatch):
    monkeypatch.setattr(agent, "issue_comments", lambda number: [])
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    requested = []
    monkeypatch.setattr(agent, "cmd_claim", lambda args: requested.append(args) or 0)
    assert agent.ensure_live_task_claim({"issue": 584, "files": ["src/a.py"], "lease_ttl": 35})
    assert requested[0].ttl == 35


def test_conflicts_same_ticket_and_overlapping_files_but_not_shared_or_own():
    live = claims(marker_comment(1, 10, 5, "a1", ["src/a.py", "src/b.py"]))
    assert agent.conflicts(10, set(), "a2", live)
    assert agent.conflicts(11, {"src/b.py"}, "a2", live)
    assert not agent.conflicts(11, {"src/c.py"}, "a2", live)
    assert not agent.conflicts(10, {"src/a.py"}, "a1", live)  # my own claim never blocks me


def test_predicted_files_include_ordinary_docs_and_tests():
    body = "Edit `src/mesh_files.py`, tests/test_mesh_files.py, docs/MESH.md and pyproject.toml; also `portal.py`"
    assert agent.predicted_files(body) == {"src/mesh_files.py", "src/portal.py", "tests/test_mesh_files.py", "docs/MESH.md"}


def test_blockers_only_count_open_dependencies():
    assert agent.blockers("Depends on: #12, #15 and #99.", {12, 99}) == [12, 99]
    assert agent.blockers("no dependencies", {12}) == []


def issue(priority="P1", labels=()):
    return {"priority": priority, "labels": list(labels)}


def test_ranking_prefers_now_then_priority_ready_and_unfinished_work():
    now_p1 = agent.score(issue("P1", ["now", "agent-ready"]), set(), set(), False, 0)[0]
    next_p0 = agent.score(issue("P0", ["next"]), set(), set(), False, 0)[0]
    assert now_p1 > next_p0
    assert agent.score(issue("P1", ["now"]), set(), set(), False, 2)[0] > agent.score(issue("P1", ["now"]), set(), set(), False, 0)[0]
    assert agent.score(issue("P3", ["later"]), set(), set(), True, 0)[0] > 1000  # resume own claim first


def test_ranked_candidates_prefers_recent_shipment_without_per_issue_reads(monkeypatch):
    rows = [
        {"number": n, "title": "[P1] Work", "state": "open",
         "labels": [{"name": "now"}], "body": ""}
        for n in (100, 101, 102)
    ]
    sha = "a" * 40
    recent = [
        comment(1, 101, 5, f"Progress: landed\n<!-- sc-ship v1 sha={sha} -->"),
        comment(2, 101, 4, f"Progress: same commit\n<!-- sc-finish v1 issue=101 sha={sha} -->"),
        comment(3, 102, 2, "Progress: not shipped"),
    ]
    monkeypatch.setattr(agent, "gh", lambda *args: [] if "/pulls?" in args[0] else rows)
    monkeypatch.setattr(agent, "recent_comments", lambda: recent)
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "issue_comments", lambda n: (_ for _ in ()).throw(
        AssertionError("ranking must not fetch individual histories")))
    ranked, _, _, _, _ = agent.ranked_candidates(agent.build_parser().parse_args(["next"]))
    assert [r[1] for r in ranked] == [101, 100, 102]
    assert agent.summarize_history(recent[:2])[0] == 1
    assert agent.summarize_history(recent[2:])[0] == 0


def test_dispatch_prioritises_sole_prerequisite(monkeypatch):
    rows = [
        {"number": n, "title": "[P1] Work", "state": "open",
         "labels": [{"name": "now"}], "body": body}
        for n, body in ((100, ""), (101, ""), (102, "Depends on #101"),
                        (103, "Depends on #101"), (104, "Depends on #100, #101"))
    ]
    monkeypatch.setattr(agent, "gh", lambda *args: [] if "/pulls?" in args[0] else rows)
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    ranked, _, _, _, _ = agent.ranked_candidates(agent.build_parser().parse_args(["fleet"]))
    assert ranked[0][1] == 101
    assert agent.dependency_pressure(ranked) == {101: 2}


def test_ranked_candidates_count_dependencies_in_later_or_icebox(monkeypatch):
    """An open prerequisite cannot vanish because its priority tier differs."""
    ready = {"number": 100, "title": "[P1] Work now", "state": "open",
             "labels": [{"name": "now"}], "body": "Depends on #900"}
    prerequisite = {"number": 900, "title": "[P3] Waiting", "state": "open",
                    "labels": [{"name": "icebox"}], "body": ""}
    monkeypatch.setattr(agent, "gh", lambda *args: [] if "/pulls?" in args[0] else [ready, prerequisite])
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    args = agent.build_parser().parse_args(["next"])
    ranked, skipped, _, _, _ = agent.ranked_candidates(args)
    assert not skipped
    assert len(ranked) == 1
    assert ranked[0][1] == 100 and ranked[0][4] == (900,)


def _ticket_pr(n, branch, repo=agent.REPO, base="develop"):
    return {"number": n, "head": {"ref": branch, "repo": {"full_name": repo}},
            "base": {"ref": base}}


def test_pending_pr_snapshot_paginates_and_uses_branch_identity(monkeypatch):
    import pytest

    first = [_ticket_pr(n, "unrelated") for n in range(1, 101)]
    last = [_ticket_pr(101, "sc/issue-42-a"), _ticket_pr(102, "sc/issue-42-b"),
            _ticket_pr(103, "sc/issue-42-fork", "other/smoothcast"),
            _ticket_pr(104, "sc/issue-44-main", base="main"),
            _ticket_pr(105, "sc/issue-420-real")]
    calls = []
    def pages(path):
        calls.append(path)
        return first if path.endswith("page=1") else last
    monkeypatch.setattr(agent, "gh", pages)
    assert agent.open_ticket_prs() == {42: [(101, "sc/issue-42-a"), (102, "sc/issue-42-b")],
                                       420: [(105, "sc/issue-420-real")]}
    assert len(calls) == 2
    with pytest.raises(agent.td.DigestError, match="pagination bound"):
        agent.open_ticket_prs(max_pages=1)
    monkeypatch.setattr(agent, "gh", lambda *args: [{"number": 1}])
    with pytest.raises(agent.td.DigestError, match="identity"):
        agent.open_ticket_prs()


def test_dispatch_excludes_pending_pr_even_with_include_skipped(monkeypatch):
    rows = [{"number": n, "title": "[P0] Work", "state": "open",
             "labels": [{"name": "now"}], "body": ""}
            for n in (42, 43)]
    monkeypatch.setattr(agent, "gh", lambda path:
                        [_ticket_pr(100, "sc/issue-42-pending")] if "/pulls?" in path else rows)
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    for flags in ([], ["--include-skipped"]):
        args = agent.build_parser().parse_args(["fleet", *flags])
        ranked, skipped, _, _, _ = agent.ranked_candidates(args)
        assert [c[1] for c in ranked] == [43]
        assert skipped[0][0] == 42 and "pending PR #100" in skipped[0][1]


def test_open_issue_snapshot_paginates_and_refuses_incomplete_data(monkeypatch):
    import pytest

    first_page = [
        {"number": i, "title": "[P3] Deferred", "state": "open",
         "labels": [{"name": "icebox"}], "body": ""}
        for i in range(1, 101)
    ]
    selected = {"number": 150, "title": "[P1] Work", "state": "open",
                "labels": [{"name": "now"}], "body": "Depends on #1"}
    def pages(*args):
        return first_page if args[0].endswith("per_page=100") else [selected]

    monkeypatch.setattr(agent, "gh", pages)
    pool, open_nums = agent.all_open_issue_pool({"now", "next"})
    assert list(pool) == [150]
    assert {1, 100, 150} <= open_nums
    monkeypatch.setattr(agent, "gh", lambda *args: first_page)
    with pytest.raises(agent.td.DigestError, match="incomplete dependency detection"):
        agent.all_open_issue_pool({"now"}, max_pages=2)
    monkeypatch.setattr(agent, "gh", lambda *args: None)
    with pytest.raises(agent.td.DigestError, match="complete open issue list"):
        agent.all_open_issue_pool({"now"})


def test_start_refuses_automatic_selection_of_blocked_ticket(monkeypatch):
    args = agent.build_parser().parse_args(["start"])
    ticket = {"title": "[P0] Blocked", "body": "Depends on #9"}
    monkeypatch.setattr(agent, "git", lambda *args, **kw: "")
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: ([(1000, 42, ticket, set(), (9,))], [], [], set(), "ours"))
    monkeypatch.setattr(agent, "cmd_claim", lambda *args: (_ for _ in ()).throw(
        AssertionError("blocked ticket must not be claimed")))
    assert agent.cmd_start(args) == 3


def test_hot_files_demote_a_ticket_and_say_why():
    cold, _ = agent.score(issue(labels=["now"]), {"src/a.py"}, set(), False, 0)
    hot, why = agent.score(issue(labels=["now"]), {"src/a.py"}, {"src/a.py"}, False, 0)
    assert hot < cold and any("hot" in w for w in why)


def test_tests_for_selects_named_importing_and_ratchet_tests():
    tests = {"tests/test_widget.py": "x", "tests/test_other.py": "import widget\n", "tests/test_unrelated.py": "y",
             "tests/test_complexity_budget.py": "", "tests/test_a11y_inventory.py": "", "tests/test_no_silent_swallow.py": ""}
    got = agent.tests_for(["src/widget.py"], tests)
    assert "tests/test_widget.py" in got and "tests/test_other.py" in got
    assert "tests/test_unrelated.py" not in got and "tests/test_complexity_budget.py" in got
    assert agent.tests_for(["tests/test_unrelated.py"], tests) == ["tests/test_unrelated.py"]
    assert agent.tests_for(["README.md"], tests) == []


def test_quiet_claim_feed_is_complete_not_an_error(monkeypatch):
    """An entirely quiet repository must still permit picking up work."""
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    assert agent.recent_comments() == []


def test_recent_claim_feed_empty_second_page_is_complete(monkeypatch):
    comments = [marker_comment(i, i, 1, f"a{i}", ["src/x.py"]) for i in range(1, 101)]
    requested = []

    def fake_gh(*args):
        requested.append(args[0])
        return comments if "&page=1&" in args[0] else []

    monkeypatch.setattr(agent, "gh", fake_gh)
    assert len(agent.recent_comments(pages=2)) == 100
    assert len(requested) == 2


def test_recent_claim_feed_reads_busy_window_past_six_pages(monkeypatch):
    """Busy parallel work must not fail at the old 600-comment cutoff."""
    pages = [
        [comment(page * 100 + i, 584, 1, "claim") for i in range(100)]
        for page in range(7)
    ]
    pages.append([comment(701 + i, 584, 1, "claim") for i in range(17)])
    requested = []

    def fake_gh(*args):
        requested.append(args[0])
        index = len(requested) - 1
        return pages[index]

    monkeypatch.setattr(agent, "gh", fake_gh)
    assert len(agent.recent_comments()) == 717
    assert len(requested) == 8


def test_recent_claim_feed_invalid_response_fails_closed(monkeypatch):
    import pytest
    monkeypatch.setattr(agent, "gh", lambda *args: None)
    with pytest.raises(agent.td.DigestError, match="invalid global claim feed"):
        agent.recent_comments()


def test_lost_claim_response_is_reconciled_and_arbitrated(monkeypatch):
    ledger = []
    calls = []

    def fake_gh(*args):
        calls.append(args)
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            comment = marker_comment(55, 584, 0, "ours", ["src/a.py"])
            comment["body"] = args[-1].removeprefix("body=")
            ledger.append(comment)
            raise agent.td.DigestError("write timed out")
        if args[:2] == ("-X", "POST") and args[2].endswith("/labels"):
            return {}
        if args == ("user",):
            return {}
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "issue_comments", lambda number: list(ledger))
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "load_issue", lambda number: {"body": "edit src/a.py"})
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    args = agent.build_parser().parse_args(["claim", "584"])
    assert agent.cmd_claim(args) == 0
    assert len(ledger) == 1
    assert len([call for call in calls if call[2:3] == (f"repos/{agent.REPO}/issues/584/comments",)]) == 1


def test_claim_withdraws_its_posted_comment_when_followup_read_fails(monkeypatch):
    """HTTP failure after POST must not strand a live ownership lease."""
    removed = []
    mine = marker_comment(55, 584, 0, "ours", ["src/a.py"])

    def fake_gh(*args):
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            return {"id": 55}
        if args[0].endswith("/comments?per_page=100"):
            raise agent.td.DigestError("GitHub read timed out")
        if args[:2] == ("-X", "DELETE"):
            removed.append(args[2])
            return {}
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "edit src/a.py"})
    monkeypatch.setattr(agent, "recent_comments", lambda: [mine])
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)

    import pytest
    with pytest.raises(agent.td.DigestError, match="read timed out"):
        agent.cmd_claim(agent.build_parser().parse_args(["claim", "584"]))
    assert removed == [f"repos/{agent.REPO}/issues/comments/55"]


def test_closed_ticket_cannot_be_claimed_after_selection(monkeypatch):
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "state": "closed", "body": "edit src/a.py"})
    monkeypatch.setattr(agent, "agent_id", lambda: "worker")
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("must never publish a lease for a closed issue")))
    assert agent.cmd_claim(agent.build_parser().parse_args(["claim", "584"])) == 3


def test_claim_loses_race_to_earlier_claim_and_withdraws(monkeypatch):
    posted, deleted = [], []
    earlier = marker_comment(5, 42, 1, "other", ["src/a.py"])
    mine = {"id": 9}
    feed = [earlier]

    def fake_gh(*args):
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            posted.append(args)
            feed.append(marker_comment(9, 42, 0, "me", ["src/a.py"]))
            return mine
        if args[:2] == ("-X", "DELETE"):
            deleted.append(args[2])
        if args[0].endswith("/comments?per_page=100"):
            return list(feed)
        return None

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "touch `src/a.py`"})
    calls = {"n": 0}

    def fake_recent(*_a, **_k):
        calls["n"] += 1
        # first look: nothing yet (the rival posted a moment before our POST landed)
        return [] if calls["n"] == 1 else list(feed)

    monkeypatch.setattr(agent, "recent_comments", fake_recent)
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    args = agent.build_parser().parse_args(["claim", "42"])
    assert agent.cmd_claim(args) == 3
    assert posted and deleted and deleted[0].endswith("/comments/9")


def test_comment_ledger_paginates_and_detects_live_successor(monkeypatch):
    """A live claim beyond GitHub's first 100 comments must fence stale workers."""
    earlier = [comment(i, 584, 70, f"unrelated note {i}") for i in range(1, 101)]
    successor = marker_comment(101, 584, 5, "successor", ["src/a.py"])
    requested = []

    def fake_gh(*args):
        requested.append(args[0])
        if "/issues/comments?" in args[0]:
            return []  # Complete global feed; rival is in issue page 2.
        if args[0].endswith("/comments?per_page=100"):
            return earlier
        if args[0].endswith("/comments?per_page=100&page=2"):
            return [successor]
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    assert not agent.ensure_live_task_claim({"issue": 584, "files": ["src/a.py"]})
    assert len(requested) == 3  # Two issue pages and one global scan.
    assert any("page=2" in path for path in requested)
    assert any("/issues/comments?" in path for path in requested)


def test_comment_ledger_refuses_truncated_or_unavailable_history(monkeypatch):
    import pytest

    def saturated(*args):
        return [comment(i, 584, 1, "note") for i in range(1, 101)]

    monkeypatch.setattr(agent, "gh", saturated)
    with pytest.raises(agent.td.DigestError, match="incomplete lease history"):
        agent.issue_comments(584, max_pages=2)
    with pytest.raises(agent.td.DigestError, match="incomplete conflict check"):
        agent.recent_comments(pages=2)

    monkeypatch.setattr(agent, "gh", lambda *args: None)
    with pytest.raises(agent.td.DigestError, match="complete comments"):
        agent.issue_comments(584)


def test_claim_post_confirmation_rechecks_issue_even_when_global_feed_has_self(monkeypatch):
    """A busy repo can truncate a rival from the global feed; issue ledger wins."""
    earlier = marker_comment(9, 584, 2, "rival", ["src/a.py"])
    ours = marker_comment(10, 584, 0, "self", ["src/a.py"])
    removed = []

    def fake_gh(*args):
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            return {"id": 10}
        if args[0].endswith("/comments?per_page=100"):
            return [earlier, ours]
        if args[:2] == ("-X", "DELETE"):
            removed.append(args[2])
            return {}
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "self")
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "edit src/a.py"})
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "recent_comments", lambda: [ours])
    assert agent.cmd_claim(agent.build_parser().parse_args(["claim", "584"])) == 3
    assert removed == [f"repos/{agent.REPO}/issues/comments/10"]


def test_confirmed_claim_survives_advisory_label_failure(monkeypatch):
    """GitHub metadata 403 must not convert a real claim into a false failure."""
    mine = marker_comment(50, 584, 0, "ours", ["src/a.py"])
    calls = []

    def fake_recent():
        calls.append("recent")
        return [] if len(calls) == 1 else [mine]

    def fake_gh(*args):
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            return {"id": 50}
        if args[0].endswith("/comments?per_page=100"):
            return [mine]
        if args[:2] == ("-X", "POST") and args[2].endswith("/labels"):
            raise agent.td.DigestError("advisory labels 403")
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "recent_comments", fake_recent)
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "edit src/a.py"})
    assert agent.cmd_claim(agent.build_parser().parse_args(["claim", "584"])) == 0


def test_release_confirmation_prevents_false_advisory_cleanup(monkeypatch, tmp_path):
    """When GitHub's comment read lags, keep advisory labels until visible."""
    posted = []
    release_log = tmp_path / "release-times.json"
    monkeypatch.setattr(agent, "_release_log", lambda: release_log)
    monkeypatch.setattr(agent, "_local_lease_table", lambda: None)
    monkeypatch.setattr(agent.time, "time", lambda: NOW.timestamp())

    def fake_gh(*args):
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            posted.append(args)
            return {"id": 87}
        if args[0].endswith("/comments?per_page=100"):
            return [marker_comment(23, 584, 1, "ours", ["src/a.py"])]
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must never delete labels before release is visible")))
    agent.release(584, "finish.")
    assert len(posted) == 1
    import json
    assert json.loads(release_log.read_text(encoding="utf-8")) == {"584": NOW.timestamp()}

    monkeypatch.setattr(agent, "gh", lambda *args: {})
    import pytest
    with pytest.raises(agent.td.DigestError, match="did not confirm release"):
        agent.release(584, "finish.")


def test_heartbeat_propagates_arbitrated_renewal_failure(monkeypatch):
    claim = marker_comment(10, 584, 1, "ours", ["src/a.py"])
    monkeypatch.setattr(agent, "issue_comments", lambda _number: [claim])
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "cmd_claim", lambda _args: 3)
    assert agent.cmd_heartbeat(agent.build_parser().parse_args(["heartbeat", "584"])) == 3


def test_heartbeat_renews_with_new_arbitrated_claim_event(monkeypatch):
    current = marker_comment(12, 584, 3, "me", ["src/a.py", "src/b.py"], ttl=45)
    monkeypatch.setattr(agent, "issue_comments", lambda _number: [current])
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    requested = []
    monkeypatch.setattr(agent, "cmd_claim", lambda args: requested.append(args) or 0)
    args = agent.build_parser().parse_args(["heartbeat", "584"])
    assert agent.cmd_heartbeat(args) == 0
    assert len(requested) == 1
    assert requested[0].number == 584
    assert requested[0].files == "src/a.py,src/b.py"
    assert requested[0].ttl == 45 and requested[0].renewal


def test_scope_expansion_fences_new_source_files_and_persists_metadata(monkeypatch, tmp_path):
    import json
    task = {"issue": 584, "files": ["src/first.py"], "lease_ttl": 40}
    acquired = []
    monkeypatch.setattr(agent, "cmd_claim",
                        lambda args: acquired.append(args) or 0)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: str(tmp_path))
    assert agent.ensure_task_scope(
        task, ["src/first.py", "src/second.py", "tests/test_second.py"]
    )
    assert len(acquired) == 1
    assert acquired[0].number == 584
    assert acquired[0].ttl == 40
    assert acquired[0].files == "src/first.py,src/second.py,tests/test_second.py"
    assert task["files"] == ["src/first.py", "src/second.py", "tests/test_second.py"]
    assert json.loads((tmp_path / "sc-agent-task.json").read_text())["files"] == task["files"]
    # No duplicate lease or work when a subsequent ship touches the same files.
    assert agent.ensure_task_scope(task, ["src/second.py"])
    assert len(acquired) == 1


def test_scope_expansion_collision_preserves_old_claim_and_worktree(monkeypatch, tmp_path):
    task = {"issue": 584, "files": ["src/first.py"]}
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 3)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("should not write private state after losing a claim")))
    assert agent.ensure_task_scope(task, ["src/first.py", "src/other.py"]) is False
    assert task["files"] == ["src/first.py"]
    assert not (tmp_path / "sc-agent-task.json").exists()


def test_version_bump_is_a_release_lane_no_feature_lease_can_block(monkeypatch):
    """#700: the automatic PATCH commit touches src/version.py; that never needs a lease."""
    assert agent.lease_paths({"src/version.py", "src/a.py"}) == {"src/a.py"}
    monkeypatch.setattr(agent, "cmd_claim", lambda *args: (_ for _ in ()).throw(
        AssertionError("a version bump must not claim or conflict with a rival lease")))
    task = {"issue": 584, "files": ["src/first.py"]}
    assert agent.ensure_task_scope(task, ["src/first.py", "src/version.py"])
    assert task["files"] == ["src/first.py"]


def test_rival_lease_on_version_py_does_not_overlap_other_claims():
    rival = {"issue": 9, "agent": "rival", "files": ["src/version.py"]}
    assert not (agent.lease_paths({"src/version.py"}) & agent.lease_paths(rival["files"]))
    # Real production files are still fenced: only the release lane is exempt.
    assert agent.lease_paths({"src/a.py"}) & agent.lease_paths(["src/a.py", "src/version.py"])


def test_scope_expansion_fences_new_docs_and_tests_but_not_named_shared_paths(monkeypatch, tmp_path):
    acquired = []
    monkeypatch.setattr(agent, "cmd_claim", lambda args: acquired.append(args) or 0)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: str(tmp_path))
    task = {"issue": 584, "files": []}
    assert agent.ensure_task_scope(
        task, ["tests/test_widget.py", "docs/COORDINATION.md", "pyproject.toml"]
    )
    assert acquired[0].files == "docs/COORDINATION.md,tests/test_widget.py"
    assert task["files"] == ["docs/COORDINATION.md", "tests/test_widget.py"]


def test_sqlite_inventory_and_regression_files_are_real_contention():
    live = claims(marker_comment(1, 5758, 1, "other",
                                 ["src/library_index_v2.py", "docs/SQLITE.md", "tests/test_sqlite.py"]))
    for path in ("docs/SQLITE.md", "tests/test_sqlite.py"):
        reasons = agent.conflicts(5757, {path}, "me", live)
        assert len(reasons) == 1 and "#5758" in reasons[0] and path in reasons[0]
    assert not agent.conflicts(5757, {"docs/MESH.md", "tests/test_media.py"}, "me", live)
    assert not agent.lease_paths(set(agent.SHARED) | set(agent.RELEASE_LANE))


def test_worker_routing_keeps_shared_inventory_out_of_parallel_disjoint_lanes():
    candidates = [(100, 5758, {}, {"src/library_index_v2.py", "docs/SQLITE.md"}, []),
                  (90, 5757, {}, {"src/media_knowledge.py", "docs/SQLITE.md"}, []),
                  (80, 100, {}, {"src/mesh.py", "tests/test_mesh.py"}, [])]
    lanes = agent.worker_lanes(candidates)
    assert any({5758, 5757} <= {c[1] for c in lane} for lane in lanes)
    assert not any({5758, 5757} <= {lane[0][1] for lane in lanes} for _ in (0,))


def test_scope_narrows_remote_claim_and_private_journal(monkeypatch):
    task = {"issue": 584, "files": ["src/keep.py", "src/release.py"]}
    renewed = []
    persisted = []
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args: "")
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: renewed.append(args) or 0)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: persisted.append(task) or True)
    args = agent.build_parser().parse_args(["scope", "--files", "src/keep.py"])
    assert agent.cmd_scope(args) == 0
    assert [(claim.number, claim.files) for claim in renewed] == [(584, "src/keep.py")]
    assert persisted == [task]
    assert renewed[0].ttl == task["lease_ttl"] == agent.TTL_MIN
    assert task["files"] == ["src/keep.py"]


def test_scope_keeps_path_with_unpublished_edits(monkeypatch):
    task = {"issue": 584, "files": ["src/keep.py", "src/dirty.py"]}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args: "src/dirty.py" if args[-1] == "HEAD" else "")
    monkeypatch.setattr(agent, "cmd_claim", lambda args: sys.exit("must not release a dirty path"))
    args = agent.build_parser().parse_args(["scope", "--files", "src/keep.py"])
    assert agent.cmd_scope(args) == 3
    assert task["files"] == ["src/keep.py", "src/dirty.py"]


def test_plan_checks_holds_ruff_ratchets_without_a_pytest_permit():
    steps = dict(agent.plan_checks(["scripts/agent.py", "README.md"], {}))
    held = steps["ruff held rules"]
    assert held[1].endswith("ruff_baseline.py") and held[2:] == ["--check", "scripts/agent.py"]
    assert "pytest" not in held                    # nothing here waits for a permit
    assert "ruff held rules" not in dict(agent.plan_checks(["README.md"], {}))


def test_plan_checks_runs_mypy_only_for_gated_modules(monkeypatch):
    monkeypatch.setattr(agent, "mypy_gated", lambda: {"src/gated.py"})
    (agent.ROOT / "src").mkdir(exist_ok=True)
    labels = [name for name, _ in agent.plan_checks(["src/cast_host.py"], {})]
    assert "mypy" not in labels and "ruff" in labels
    monkeypatch.setattr(agent, "mypy_gated", lambda: {"src/cast_host.py"})
    assert "mypy" in [name for name, _ in agent.plan_checks(["src/cast_host.py"], {})]


def test_ship_mypy_checks_only_changed_gated_files_with_a_shared_cache(monkeypatch, tmp_path):
    """#5794: a cold per-worktree whole-scope mypy overran the ship budget every time."""
    monkeypatch.setattr(agent, "mypy_gated", lambda: {"src/a.py", "src/b.py", "src/c.py"})
    monkeypatch.setenv("SMOOTHCAST_MYPY_CACHE_DIR", str(tmp_path / "shared"))
    (agent.ROOT / "src").mkdir(exist_ok=True)
    cmd = dict(agent.plan_checks(["src/a.py", "src/other.py", "README.md"], {}))["mypy"]
    assert cmd[0] == "mypy" and cmd[cmd.index("--cache-dir") + 1] == str(tmp_path / "shared")
    assert cmd[cmd.index("--cache-dir") + 2:] == ["src/a.py"]  # not b.py, c.py or the whole table


def test_mypy_cache_is_keyed_by_python_and_mypy_version(monkeypatch, tmp_path):
    monkeypatch.delenv("SMOOTHCAST_MYPY_CACHE_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(agent, "_mypy_version", lambda: "1.0")
    one = agent.mypy_cache_dir()
    monkeypatch.setattr(agent, "_mypy_version", lambda: "2.0")
    two = agent.mypy_cache_dir()
    assert one != two and one.startswith(str(tmp_path)) and "mypy-1.0" in one
    assert f"py{sys.version_info[0]}.{sys.version_info[1]}" in one


def test_mypy_overrun_is_reported_loudly_and_owed_by_name():
    note = agent.mypy_owed_note(["mypy", "--cache-dir", "/c", "src/a.py", "src/b.py"])
    assert "UNVERIFIED" in note and "src/a.py" in note and "src/b.py" in note
    assert "batch certification" in note and "/c" not in note


def test_missing_optional_checker_returns_unverified_instead_of_crashing(monkeypatch):
    check, reason = agent.run_headless_check(["smoothcast-does-not-exist-584"])
    assert check is None and "unavailable" in reason

    def timed_out(*args, **kwargs):
        return agent.process_budget.Result("timeout", None, "")

    monkeypatch.setattr(agent.process_budget, "run_bounded", timed_out)
    check, reason = agent.run_headless_check(["pytest", "-q"], timeout=3)
    assert check is None and "exceeded 3s" in reason


def test_failing_ids_parses_pytest_summary_and_ignores_noise():
    out = ("..F\nFAILED tests/test_a.py::test_x - AssertionError: boom\n"
           "ERROR tests/test_b.py::test_y\nFAILED tests/test_a.py::test_x - again\n3 failed")
    assert agent.failing_ids(out) == ["tests/test_a.py::test_x", "tests/test_b.py::test_y"]
    assert agent.failing_ids("all passed") == []


def test_heartbeat_edit_cannot_resurrect_a_released_claim():
    # Heartbeat updates the old comment in place *after* the release was posted.
    # Its beat is now newer than release's timestamp, but its ID is older.
    old = marker_comment(1, 10, 30, "a1", ["src/a.py"])
    old["body"] = old["body"].replace(
        "beat=" + str(int((NOW - timedelta(minutes=30)).timestamp())),
        "beat=" + str(int((NOW - timedelta(minutes=1)).timestamp())),
    )
    released = comment(2, 10, 10, "Released\n<!-- sc-release v1 agent=a1 -->")
    assert claims(old, released) == []


def test_heartbeat_cannot_extend_expired_or_released_claim(monkeypatch):
    calls = []
    expired = marker_comment(1, 10, 120, "me", ["src/a.py"], ttl=90)
    released = marker_comment(2, 11, 20, "me", ["src/b.py"])
    release_event = comment(3, 11, 10, "Released\n<!-- sc-release v1 agent=me -->")
    def fake_gh(*args):
        calls.append(args)
        return [expired] if "/10/" in args[0] else [released, release_event]
    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    for number in (10, 11):
        assert agent.cmd_heartbeat(agent.build_parser().parse_args(["heartbeat", str(number)])) == 1
    assert not any(args[0] == "-X" for args in calls)


def test_unconfirmed_claim_is_withdrawn_without_assignee_or_label(monkeypatch):
    calls = []
    def fake_gh(*args):
        calls.append(args)
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            return {"id": 90}
        if args[0].endswith("/comments?per_page=100"):
            return []
        return None
    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "edit src/a.py"})
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    assert agent.cmd_claim(agent.build_parser().parse_args(["claim", "42"])) == 3
    assert any(args[:2] == ("-X", "DELETE") and args[2].endswith("/comments/90") for args in calls)
    assert not any("labels" in " ".join(args) or "assignees" in " ".join(args) for args in calls)


def test_mypy_file_selection_uses_python_310_standard_library():
    assert {"src/actions.py", "src/version.py"} <= agent.mypy_gated()


def test_close_issue_requires_explicit_rest_confirmation(monkeypatch):
    calls = []
    def ok(*args):
        calls.append(args)
        return {"state": "closed"}
    monkeypatch.setattr(agent, "gh", ok)
    agent.close_issue(42)
    assert calls == [("-X", "PATCH", "repos/gmanldn/smoothcast/issues/42",
                      "-f", "state=closed", "-f", "state_reason=completed")]
    monkeypatch.setattr(agent, "gh", lambda *_args: {"state": "open"})
    import pytest
    with pytest.raises(agent.td.DigestError, match="did not confirm"):
        agent.close_issue(42)


def test_history_preview_is_id_ordered_and_does_not_reuse_stale_handover():
    comments = [
        comment(4, 42, 2, "Implementation: abc5678. Why: final fix."),
        comment(1, 42, 30, "Implementation: abc1234. Why: first slice."),
        comment(3, 42, 10, "Progress: source tests passed\nHandover: fix cleanup"),
    ]
    slices, progress, handover = agent.summarize_history(comments)
    assert slices == 2
    assert progress == "abc5678. Why: final fix."
    assert handover == ""  # never pair older pending work with newer implementation


def test_next_reads_paginated_history_not_stale_first_comment_page(monkeypatch, capsys):
    ticket = {"title": "[P1] Review transport", "priority": "P1", "labels": ["now"]}
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: ([(250, 42, ticket, set(), ())], [], [], set(), "ours"))
    old = [comment(i, 42, 70, "Progress: historical work\nHandover: stale") 
           for i in range(1, 101)]
    latest = comment(101, 42, 2, "Progress: just landed\nHandover: verify reconnect")
    fetched = []

    def fake_gh(*args):
        fetched.append(args[0])
        if args[0].endswith("comments?per_page=100"):
            return old
        if args[0].endswith("comments?per_page=100&page=2"):
            return [latest]
        raise AssertionError(args)

    monkeypatch.setattr(agent, "gh", fake_gh)
    assert agent.cmd_next(agent.build_parser().parse_args(["next"])) == 0
    out = capsys.readouterr().out
    assert "just landed" in out and "verify reconnect" in out
    assert "stale" not in out
    assert len(fetched) == 2


def test_history_preview_preserves_latest_progress_and_remaining_work():
    comments = [
        comment(1, 42, 20, "Progress: basic transport landed\nHandover: untested cancellation"),
        comment(2, 42, 10, "Claim released."),
        comment(3, 42, 3, "Progress: cancellation handling landed\nHandover: test receiver restart"),
    ]
    assert agent.summarize_history(comments) == (
        0, "cancellation handling landed", "test receiver restart"
    )


def test_progress_is_durable_and_optionally_releases_only_after_confirmation(monkeypatch):
    posted, released = [], []
    def fake_gh(*args):
        posted.append(args)
        return {"id": 1234}
    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "release", lambda n, note: released.append((n, note)))
    args = agent.build_parser().parse_args([
        "progress", "42", "--done", "guard landed", "--next", "receiver soak",
        "--commit", "abc123", "--verification", "pytest: 3 passed",
        "--files", "src/portal.py", "--release",
    ])
    assert agent.cmd_progress(args) == 0
    body = posted[0][-1]
    assert "Progress: guard landed" in body
    assert "Handover: receiver soak" in body
    assert "Commit: abc123" in body
    assert "Verification: pytest: 3 passed" in body
    assert released == [(42, "Handover recorded in comment 1234.")]


def test_progress_does_not_release_when_post_is_unconfirmed(monkeypatch):
    released = []
    monkeypatch.setattr(agent, "gh", lambda *args: {})
    monkeypatch.setattr(agent, "release", lambda *args: released.append(args))
    args = agent.build_parser().parse_args([
        "progress", "42", "--done", "investigation", "--next", "write fix", "--release"
    ])
    import pytest
    with pytest.raises(agent.td.DigestError, match="did not confirm"):
        agent.cmd_progress(args)
    assert released == []


def test_ticket_commits_requires_an_exact_issue_number(monkeypatch):
    calls = []
    def fake_git(*args):
        calls.append(args)
        return "a" * 40 + "\n" + "b" * 40 + "\n"
    monkeypatch.setattr(agent, "git", fake_git)
    assert agent.ticket_commits(511) == ["a" * 40, "b" * 40]
    assert calls == [("log", "--extended-regexp",
                      "--grep=(^|[^0-9])#511([^0-9]|$)", "--format=%H",
                      "origin/develop")]


def test_done_requires_a_published_ticket_commit_and_explicit_close_evidence(monkeypatch):
    from argparse import Namespace
    from types import SimpleNamespace
    monkeypatch.setattr(agent, "git", lambda *args: "a" * 40 if args[0] == "rev-parse" else "")
    monkeypatch.setattr(agent.subprocess, "run", lambda *_args, **_kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(agent, "ticket_commits", lambda n: [])
    monkeypatch.setattr(agent, "gh", lambda *_args: (_ for _ in ()).throw(AssertionError("no API write")))
    monkeypatch.setattr(agent, "release", lambda *_args: (_ for _ in ()).throw(AssertionError("no release")))
    base = Namespace(number=511, why="reason", checklist="not done",
                     verification="not run (unverified)", close=False)
    assert agent.cmd_done(base) == 2  # no published commit for this exact issue
    base.close = True
    assert agent.cmd_done(base) == 2  # cannot close with default unverified evidence


def test_legacy_done_close_refused_even_when_evidence_claims_success(monkeypatch):
    from argparse import Namespace
    monkeypatch.setattr(agent, "git", lambda *args: (_ for _ in ()).throw(
        AssertionError("closure must be rejected before Git operations")))
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("legacy done must never close an issue")))
    args = Namespace(number=584, why="completed", checklist="everything",
                     verification="100 tests passed", close=True)
    assert agent.cmd_done(args) == 2


def test_legacy_done_posts_evidence_without_releasing_successor(monkeypatch):
    from argparse import Namespace
    from types import SimpleNamespace

    monkeypatch.setattr(agent, "git", lambda *args, **kwargs:
                        "a" * 40 if args[0] == "rev-parse" else "src/a.py")
    monkeypatch.setattr(agent.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.setattr(agent, "ticket_commits", lambda number: ["a" * 40])
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "issue_comments",
                        lambda number: [marker_comment(90, number, 1, "successor",
                                                       ["src/a.py"])])
    posted = []
    monkeypatch.setattr(agent, "gh", lambda *args: (
        posted.append(args) or {"id": 123}) if args[:2] == ("-X", "POST") else {})
    monkeypatch.setattr(agent, "release", lambda *args: (_ for _ in ()).throw(
        AssertionError("must never release another worker's claim")))
    args = Namespace(number=584, why="fixed retry", checklist="remaining hardware",
                     verification="not run (unverified)", close=False)
    assert agent.cmd_done(args) == 0
    assert len(posted) == 1
    assert "Implementation:" in posted[0][-1]


def test_legacy_done_never_releases_after_unconfirmed_handover(monkeypatch):
    from argparse import Namespace
    from types import SimpleNamespace
    import pytest

    monkeypatch.setattr(agent, "git", lambda *args, **kwargs:
                        "a" * 40 if args[0] == "rev-parse" else "")
    monkeypatch.setattr(agent.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.setattr(agent, "ticket_commits", lambda number: ["a" * 40])
    monkeypatch.setattr(agent, "gh", lambda *args: {})
    monkeypatch.setattr(agent, "release", lambda *args: (_ for _ in ()).throw(
        AssertionError("unconfirmed report must not release ownership")))
    monkeypatch.setattr(agent, "issue_comments", lambda number: (_ for _ in ()).throw(
        AssertionError("do not check ownership after failed evidence post")))
    args = Namespace(number=584, why="partial", checklist="needs testing",
                     verification="not run (unverified)", close=False)
    with pytest.raises(agent.td.DigestError, match="did not confirm legacy handover"):
        agent.cmd_done(args)


def test_agent_ci_completes_running_proof_and_coalesces_pending_pushes():
    # GitHub concurrency allows one active and one replaceable pending run.
    # Cancelling the active test under every develop push can starve CI.
    source = (Path(__file__).resolve().parents[1] /
              ".github/workflows/agent-control-plane.yml").read_text()
    lines = source.splitlines()
    assert "  group: sc-agent-control-develop" in lines
    assert "  cancel-in-progress: false" in lines
    assert "  cancel-in-progress: true" not in lines


def test_doc_guard_runs_the_tests_that_pin_changed_docs_and_workflows():
    tests = {"tests/test_quality_gates.py": 'read("AGENTS.md") and "verify.yml"',
             "tests/test_unrelated.py": "nothing here",
             "tests/test_complexity_budget.py": "", "tests/test_a11y_inventory.py": ""}
    steps = agent.doc_guard_steps(["AGENTS.md", ".github/workflows/verify.yml"], tests)
    assert len(steps) == 1 and steps[0][1][-1] == "tests/test_quality_gates.py"
    assert "tests/test_unrelated.py" not in steps[0][1]
    assert agent.doc_guard_steps(["src/widget.py", "tests/test_x.py"], tests) == []
    assert agent.doc_guard_steps(["docs/NOBODY_MENTIONS_ME.md"], tests) == []


def test_conflict_help_explains_ours_theirs_and_names_the_other_owner():
    live = claims(marker_comment(1, 77, 5, "a-other", ["AGENTS.md"]))
    text = agent.conflict_help(["AGENTS.md", "pyproject.toml"], live)
    assert "rebase aborted" in text and "`--ours` is origin/develop" in text
    assert "sync_pyproject.py" in text
    assert "#77 (a-other)" in text
    assert "Live claims" not in agent.conflict_help(["src/x.py"], live)


def test_start_packet_preserves_recent_completed_slices_not_just_latest():
    """A successor must see previous shipped work despite a newer partial handover."""
    records = [
        comment(1, 584, 60, "Progress: oldest fix\nHandover: old TODO"),
        comment(2, 584, 50, "Progress: first shipped slice\nCommit: aa11\nHandover: second stage"),
        comment(3, 584, 40, "Progress: second shipped slice\nCommit: bb22\nHandover: edge tests"),
        comment(4, 584, 30, "Released: previous agent\\n<!-- sc-release v1 agent=other -->"),
        comment(5, 584, 10, "Progress: edge tests implemented\nCommit: cc33\nHandover: run CI"),
        comment(6, 584, 5, "Progress: CI reviewed\nHandover: monitor test flakiness"),
    ]
    packet = agent.issue_context_packet(
        584, {"title": "[P0] Agent delivery", "body": "Acceptance: do not lose work"},
        list(reversed(records)), "a" * 40,
    )
    assert "Recent durable handovers" in packet
    assert "oldest fix" not in packet  # bounded to four recent evidence items
    assert "first shipped slice" in packet
    assert "second shipped slice" in packet
    assert "edge tests implemented" in packet
    assert "CI reviewed" in packet
    assert packet.index("first shipped slice") < packet.index("CI reviewed")
    assert "Released: previous agent" not in packet  # release is not progress


def test_start_packet_bounds_each_handover_without_discarding_earlier_evidence():
    long_note = "X" * 5000
    packet = agent.issue_context_packet(
        584, {"title": "Ticket", "body": "Acceptance: done"},
        [comment(1, 584, 2, "Progress: first slice"),
         comment(2, 584, 1, "Progress: " + long_note + "\nHandover: inspect crash")],
        "b" * 40,
    )
    assert "Progress: first slice" in packet
    assert "evidence abbreviated" in packet
    assert "Handover: inspect crash" in packet
    assert len(packet) < 6000


def test_verification_queue_excluded_from_automatic_implementation(monkeypatch):
    rows = [
        {"number": n, "title": "[P0] Work", "state": "open",
         "labels": [{"name": "now"}], "body": ""}
        for n in (100, 101, 102, 103, 104, 105)
    ]
    rows[0]["labels"].append({"name": "awaiting-verification"})
    sha = "a" * 40

    def receipt(cid, n, digest):
        return dict(comment(cid, n, 5,
                    f"Required tests: tests/test_core.py\n"
                    f"<!-- sc-await-tests v1 issue={n} sha={sha} acceptance={digest} -->"),
                    author_association="OWNER")

    recent = [
        receipt(1, 101, agent.acceptance_digest(rows[1])),
        receipt(2, 102, agent.acceptance_digest(rows[2])),
        comment(3, 102, 2, "New regression: more implementation required."),
        receipt(4, 103, "b" * 64),  # issue text changed
        receipt(5, 104, agent.acceptance_digest(rows[4])),
    ]
    recent[-1]["author_association"] = "NONE"
    rows[5]["body"] = "Depends on #100"
    monkeypatch.setattr(agent, "gh", lambda *args: [] if "/pulls?" in args[0] else rows)
    monkeypatch.setattr(agent, "recent_comments", lambda: recent)
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "issue_comments", lambda n: (_ for _ in ()).throw(
        AssertionError("routing must not fetch individual histories")))
    args = agent.build_parser().parse_args(["next"])
    ranked, skipped, _, _, _ = agent.ranked_candidates(args)
    assert {r[1] for r in ranked} == {102, 103, 104, 105}
    assert {n for n, _ in skipped} == {100, 101}
    assert next(r for r in ranked if r[1] == 105)[4] == (100,)
    args = agent.build_parser().parse_args(["next", "--include-skipped"])
    assert {r[1] for r in agent.ranked_candidates(args)[0]} == set(range(100, 106))


def test_batch_ticket_history_matches_individual_git_searches(monkeypatch, tmp_path):
    import subprocess

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")

    def commit(message, body=""):
        git("commit", "--allow-empty", "-qm", message, "-m", body)
        return git("rev-parse", "HEAD").strip()

    commit("Initial #12")
    multi = commit("Refs #123", "Also #12, #7 and #70")
    newer = commit("Fix #12 (again)")
    commit("Unrelated #1234 and #71")
    calls = []

    def counted(*args):
        calls.append(args)
        return git(*args)

    monkeypatch.setattr(agent, "git", counted)
    snapshot = git("rev-parse", "HEAD").strip()
    result = agent.latest_ticket_commits([7, 12, 123, 99], snapshot)
    assert result == {7: multi, 12: newer, 123: multi}
    assert len(calls) == 1 and calls[0][0] == "log"
    for number in (7, 12, 123, 99):
        assert result.get(number) == next(iter(agent.ticket_commits(number, snapshot)), None)


def test_claim_exports_only_confirmed_same_issue_comments(monkeypatch):
    older = comment(10, 584, 5, "Progress: existing work")
    newer = comment(20, 584, 1, "Handover: latest remaining work")
    mine = marker_comment(55, 584, 0, "ours", ["src/a.py"])
    other = comment(30, 585, 1, "Progress: unrelated")
    feeds = iter([[], [newer, other, mine]])
    monkeypatch.setattr(agent, "load_issue", lambda n: {"body": "edit src/a.py"})
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "recent_comments", lambda: next(feeds))
    monkeypatch.setattr(agent, "issue_comments", lambda n: [older])
    monkeypatch.setattr(agent, "post_claim", lambda *a: 55)
    monkeypatch.setattr(agent, "gh", lambda *a: {})
    args = agent.build_parser().parse_args(["claim", "584"])
    assert agent.cmd_claim(args) == 0
    assert [c["id"] for c in args.confirmed_comments] == [10, 20, 55]


def test_issue_routes_are_independent_of_product_regression_authority(monkeypatch):
    monkeypatch.setattr(agent, "ISSUE_REPO", "owner/test-ledger")
    calls = []
    sha = "a" * 40

    def gh(*args):
        endpoint = args[0]
        calls.append(endpoint)
        if endpoint.endswith("/jobs?per_page=100"):
            return {"jobs": [{"name": f"Regression suite ({r})", "conclusion": "success"}
                             for r in ("ubuntu-24.04", "macos-15", "windows-2025")]}
        if "/actions/" in endpoint:
            return {"total_count": 1, "workflow_runs": [
                {"head_sha": sha, "head_branch": "develop", "event": "push",
                 "status": "completed", "conclusion": "success", "id": 11}]}
        return []

    monkeypatch.setattr(agent, "gh", gh)
    assert agent.issue_comments(584) == []
    assert agent.recent_comments() == []
    assert agent.regression_run(sha) == f"https://github.com/{agent.REPO}/actions/runs/11"
    assert all(x.startswith("repos/owner/test-ledger/issues") for x in calls[:2])
    assert calls[2].startswith(f"repos/{agent.REPO}/actions/")

def test_start_reuses_ranked_snapshot_after_definite_contention(monkeypatch):
    args = agent.build_parser().parse_args(["start"])
    # Forty disjoint primaries fill every slot (#3048); two alternatives that
    # touch only slot 1's scope become that lane's bounded fallback.
    candidates = [(100, n, {}, {f"src/lane{n}.py"}, ()) for n in range(1, 41)]
    candidates += [(100, n, {}, {"src/lane1.py"}, ()) for n in (41, 42)]
    calls = []
    monkeypatch.setattr(agent, "git", lambda *args, **kw: "")
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [], [], set(), "ours"))
    def pick(args, number):
        calls.append(number)
        args.retry_selection = number != 42
        return 3 if number != 42 else 0
    monkeypatch.setattr(agent, "_start_ticket", pick)
    assert agent.cmd_start(args) == 0
    assert calls == [1, 41, 42]


def test_start_fallback_bounded_and_never_after_uncertain_claim(monkeypatch):
    candidates = [(100, n, {}, set(), ()) for n in range(1, 26)]
    calls = []
    monkeypatch.setattr(agent, "git", lambda *args, **kw: "")
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [], [], set(), "ours"))
    def pick(args, number):
        calls.append(number)
        args.retry_selection = True
        return 3
    monkeypatch.setattr(agent, "_start_ticket", pick)
    assert agent.cmd_start(agent.build_parser().parse_args(["start"])) == 3
    assert calls == [1, 2, 3]
    calls.clear()
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "5"])) == 3
    assert calls == [5]
    calls.clear()
    scoped = [(100, 1, {}, {"src/x.py"}, ())] + candidates[1:]
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (scoped, [], [], set(), "ours"))
    assert agent.cmd_start(agent.build_parser().parse_args(
        ["start", "--files", "src/x.py"])) == 3
    assert calls == [1]
    calls.clear()
    def uncertain(args, number):
        calls.append(number)
        return 3
    monkeypatch.setattr(agent, "_start_ticket", uncertain)
    assert agent.cmd_start(agent.build_parser().parse_args(["start"])) == 3
    assert calls == [1]

def test_worker_slots_prefer_independent_ready_scopes():
    candidates = [
        (100, 1, {}, {"src/a.py"}, ()),
        (99, 2, {}, {"src/a.py", "src/b.py"}, ()),
        (98, 3, {}, set(), ()),
        (97, 4, {}, {"src/c.py"}, ()),
        (96, 5, {}, {"src/d.py"}, ()),
        (95, 6, {}, {"src/e.py"}, ()),
    ]
    assert [agent.worker_order(candidates, slot)[0][1]
            for slot in range(1, 5)] == [1, 4, 5, 6]
    assert [c[1] for c in agent.worker_order(candidates, 2)] == [4]
    assert [c[1] for c in agent.worker_order(candidates, 5)] == [3]
    assert agent.worker_order(candidates[:3], 4) == []
    assert agent.worker_order([], 4) == []


def test_forty_worker_slots_and_bounded_lookahead():
    import pytest

    candidates = []
    for n in range(40):
        path = f"src/worker_{n}.py"
        candidates.extend([
            (100, 3*n + 1, {}, {path}, ()),
            (99, 3*n + 2, {}, {path}, ()),
            (98, 3*n + 3, {}, set(), ()),
        ])
    assert agent.WORKER_SLOTS == 40
    assert agent.WORKER_LOOKAHEAD == 120
    assert [agent.worker_order(candidates, slot)[0][1]
            for slot in range(1, 41)] == list(range(1, 120, 3))
    lanes = agent.worker_lanes(candidates)
    assert len(lanes) == 40
    assert sum(len(lane) for lane in lanes) == 80
    assert agent.worker_order(candidates[:57], 40) == []
    beyond = candidates[:117] + [(100, n, {}, set(), ()) for n in (121, 122, 123)] + [candidates[117]]
    assert all(c[1] != 118 for lane in agent.worker_lanes(beyond) for c in lane)
    parser = agent.build_parser()
    for slot in range(1, 41):
        assert parser.parse_args(["start", "--worker-slot", str(slot)]).worker_slot == slot
    for slot in (0, 41):
        with pytest.raises(SystemExit):
            parser.parse_args(["start", "--worker-slot", str(slot)])


def test_fallback_union_prevents_secondary_scope_collision():
    candidates = [(100, 1, {}, {"src/a.py"}, ()),
                  (99, 2, {}, {"src/b.py"}, ()),
                  (98, 3, {}, {"src/a.py", "src/x.py"}, ()),
                  (97, 4, {}, {"src/b.py", "src/x.py"}, ()),
                  (96, 5, {}, {"src/a.py"}, ()),
                  (95, 6, {}, {"src/a.py"}, ())]
    assert [[c[1] for c in lane] for lane in agent.worker_lanes(candidates)] == [[1, 3, 5], [2]]


def test_scope_proportional_lease_defaults_and_explicit_overrides():
    assert agent.proportional_ttl(set()) == 30
    assert agent.proportional_ttl({"src/a.py", "tests/test_a.py"}) == 45
    assert agent.proportional_ttl({"src/a.py", "src/b.py"}) == 45
    assert agent.proportional_ttl({f"src/{n}.py" for n in range(4)}) == 60
    assert agent.proportional_ttl(set(), 90) == 90
    assert agent.proportional_ttl(set(), 999) == agent.TTL_MAX
    assert agent.build_parser().parse_args(["start"]).ttl is None
    assert agent.build_parser().parse_args(["claim", "42"]).ttl is None


def test_fleet_defers_cross_lane_overlap_and_reports_blockers(monkeypatch, capsys):
    candidates = [(100, 1, {"title": "A"}, {"src/a.py"}, ()),
                  (99, 2, {"title": "B"}, {"src/b.py"}, ()),
                  (98, 3, {"title": "Cross"}, {"src/a.py", "src/b.py"}, ()),
                  (97, 4, {"title": "Blocked"}, {"src/c.py"}, (1,))]
    assert [[c[1] for c in lane] for lane in agent.worker_lanes(candidates[:3])] == [[1], [2]]
    assert agent.dependency_pressure(candidates) == {1: 1}
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [(9, "live lease")], [], set(), "ours"))
    assert agent.cmd_fleet(agent.build_parser().parse_args(["fleet"])) == 0
    output = capsys.readouterr().out
    assert "slot 01: #1" in output and "slot 02: #2" in output
    assert "unlocks 1" in output and "avoid #9" in output and "blocked #4" in output
    assert "idle; no independent lane" in output


def test_unknown_scopes_share_one_discovery_lane_and_fleet_labels_it(monkeypatch, capsys):
    candidates = [(100, 1, {"title": "U1"}, set(), ()),
                  (99, 2, {"title": "A"}, {"src/a.py"}, ()),
                  (98, 3, {"title": "U2"}, set(), ()),
                  (97, 4, {"title": "U3"}, set(), ())]
    lanes = [[c[1] for c in lane] for lane in agent.worker_lanes(candidates)]
    assert lanes == [[2], [1, 3, 4][:agent.WORKER_ATTEMPTS]]
    assert agent.worker_order(candidates, 3) == []
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [], [], set(), "ours"))
    assert agent.cmd_fleet(agent.build_parser().parse_args(["fleet"])) == 0
    output = capsys.readouterr().out
    assert "slot 01: #2" in output
    assert "slot 02: #1" in output and "scope discovery only" in output
    assert "slot 03: idle" in output


def test_start_worker_slot_preserves_explicit_ticket_and_custom_scope(monkeypatch):
    candidates = [(100, n, {}, {f"src/{n}.py"}, ()) for n in range(1, 21)]
    candidates[0] = (100, 1, {}, {"src/1.py", "src/x.py"}, ())
    monkeypatch.setattr(agent, "git", lambda *args, **kw: "")
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [], [], set(), "ours"))
    calls = []
    def pick(args, number):
        calls.append(number)
        return 0
    monkeypatch.setattr(agent, "_start_ticket", pick)
    for argv in (["start", "--worker-slot", "20"],
                 ["start", "2", "--worker-slot", "20"],
                 ["start", "--worker-slot", "20", "--files", "src/x.py"]):
        assert agent.cmd_start(agent.build_parser().parse_args(argv)) == 0
    assert calls == [20, 2, 1]

def test_claim_reuses_direct_start_snapshot_but_still_checks_live_conflicts(monkeypatch):
    args = agent.build_parser().parse_args(["claim", "42"])
    args.fresh_issue = {"title": "Existing", "body": "Edit src/x.py", "state": "open"}
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "load_issue",
                        lambda *a: (_ for _ in ()).throw(AssertionError("duplicate issue GET")))
    monkeypatch.setattr(agent, "recent_comments",
                        lambda: [marker_comment(10, 42, 1, "other", ["src/x.py"])])
    monkeypatch.setattr(agent, "post_claim",
                        lambda *a: (_ for _ in ()).throw(AssertionError("must not claim")))
    assert agent.cmd_claim(args) == 3
    assert args.retry_selection

def test_automatic_claim_skips_fresh_verification_label(monkeypatch):
    args = agent.build_parser().parse_args(["claim", "42"])
    args.automatic = True
    args.fresh_issue = {"state": "open", "body": "edit src/a.py",
                        "labels": ["awaiting-verification"]}
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "post_claim",
                        lambda *a: (_ for _ in ()).throw(AssertionError("must not claim")))
    assert agent.cmd_claim(args) == 3
    assert args.retry_selection


def test_automatic_claim_withdraws_when_verification_receipt_appears(monkeypatch):
    args = agent.build_parser().parse_args(["claim", "42"])
    args.automatic = True
    issue = {"title": "Ticket", "body": "edit src/a.py", "state": "open"}
    args.fresh_issue = issue
    digest = agent.acceptance_digest(issue)
    receipt = dict(comment(9, 42, 1, "Required tests: tests/test_core.py\n"
                           f"<!-- sc-await-tests v1 issue=42 sha={'a' * 40} acceptance={digest} -->"),
                   author_association="OWNER")
    ours = comment(10, 42, 0, "Claim: ours\n" +
                   agent.claim_marker("ours", ["src/a.py"], 30, NOW.timestamp()))
    calls = []
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    feeds = iter([[], [ours]])
    monkeypatch.setattr(agent, "recent_comments", lambda: next(feeds))
    monkeypatch.setattr(agent, "issue_comments", lambda n: [receipt, ours])
    monkeypatch.setattr(agent, "post_claim", lambda *a: 10)
    def gh(*argv):
        calls.append(argv)
        assert argv[:2] == ("-X", "DELETE")
        return {}
    monkeypatch.setattr(agent, "gh", gh)
    assert agent.cmd_claim(args) == 3
    assert args.retry_selection
    assert calls == [("-X", "DELETE", f"repos/{agent.ISSUE_REPO}/issues/comments/10")]


def test_malformed_timestamps_never_crash_claim_scan():
    good = {"id": 9, "issue": 5, "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z", "body": "<!-- sc-claim v1 agent=a ttl=30 files=src/x.py -->"}
    bad = [
        {"id": 1, "issue": 5, "body": "<!-- sc-claim v1 agent=b ttl=30 -->"},  # no created_at
        {"id": 2, "issue": 5, "created_at": "garbage", "body": "<!-- sc-release v1 agent=a -->"},
        {"id": 3, "issue": 5, "created_at": None, "body": "**Claim** x"},
        {"id": 4, "issue_url": "x/notanumber", "created_at": "2026-01-01T00:00:00Z", "body": "hi"},
    ]
    events = agent.parse_events(bad + [good])
    assert [e["id"] for e in events] == [9]
    # A claim with a valid created_at but a malformed updated_at falls back to created_at.
    odd = dict(good, id=10, updated_at="nope", body="<!-- sc-claim v1 agent=c ttl=30 -->")
    assert [e["id"] for e in agent.parse_events([odd])] == [10]


# Optimistic private worktree coordination (#3048).
def test_work_claims_fence_ticket_not_files_and_keep_legacy_compatibility():
    body = agent.claim_marker("a", ["src/hot.py"], 30, NOW.timestamp(), phase="work")
    assert "files= scope=src/hot.py phase=work" in body
    live = claims(comment(1, 10, 1, body))
    assert live[0]["files"] == {"src/hot.py"}
    assert live[0]["phase"] == "work"
    assert agent.conflicts(10, set(), "b", live)
    assert not agent.conflicts(11, {"src/hot.py"}, "b", live)
    assert agent.scope_report({"src/hot.py"}, live, "b", NOW) == ([], ["src/hot.py"])
    legacy = claims(marker_comment(2, 12, 1, "legacy", ["src/hot.py"]))
    assert agent.conflicts(11, {"src/hot.py"}, "b", legacy)


def test_optimistic_dispatch_fills_forty_hot_file_slots_without_duplicate_tickets():
    candidates = [(100, n, {}, {"src/hot.py"}, ()) for n in range(1, 81)]
    lanes = agent.worker_lanes(candidates, allow_overlap=True)
    assert len(lanes) == 40
    all_tickets = [c[1] for lane in lanes for c in lane]
    assert len(all_tickets) == len(set(all_tickets))
    assert [lane[0][1] for lane in lanes] == list(range(1, 41))


def test_untiered_release_p0_is_visible_without_overriding_explicit_deferral(monkeypatch):
    labels = [
        ["P0", "release-2.8.0"],
        ["P0", "release-2.8.0", "later"],
        ["P1", "release-2.8.0"],
        ["P0"],
        ["P0", "release-2.8.0", "now"],
        ["P0", "release-2.8.0", "icebox"],
    ]
    rows = [
        {"number": n, "title": "[P0] Work", "state": "open",
         "labels": [{"name": label} for label in values], "body": ""}
        for n, values in enumerate(labels, 1)
    ]
    monkeypatch.setattr(agent, "gh", lambda *args: [] if "/pulls?" in args[0] else rows)
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent.agent_dispatch, "develop_log", lambda root: ({}, {}))
    pool, opened = agent.all_open_issue_pool({"now", "next"})
    assert set(pool) == {1, 5, 6}
    assert opened == set(range(1, 7))
    assert 2 in agent.all_open_issue_pool({"now", "next", "later"})[0]
    ranked, _, _, _, _ = agent.ranked_candidates(agent.build_parser().parse_args(["next"]))
    assert [row[1] for row in ranked] == [5, 1]
    unlabelled = agent.score(issue("P0", ["P0", "release-2.8.0"]), set(), set(), False, 0)
    explicit_next = agent.score(issue("P0", ["P0", "next"]), set(), set(), False, 0)
    assert unlabelled[0] == explicit_next[0]
    assert "untiered release P0" in unlabelled[1]


def test_optimistic_fallback_prefers_fewer_shared_scopes_then_rank(monkeypatch, capsys):
    candidates = [
        (100, 1, {"title": "A"}, {"src/a.py"}, ()),
        (99, 2, {"title": "B"}, {"src/b.py"}, ()),
        (98, 3, {"title": "Wide"}, {"src/a.py", "src/b.py"}, ()),
        (97, 4, {"title": "Narrow A"}, {"src/a.py"}, ()),
        (96, 5, {"title": "Narrow B"}, {"src/b.py"}, ()),
        (95, 6, {"title": "Unknown"}, set(), ()),
    ]
    lanes = agent.worker_lanes(candidates, allow_overlap=True)
    assert [lane[0][1] for lane in lanes] == [1, 2, 4, 5, 3, 6]
    assert [lane[0][1] for lane in agent.worker_lanes(candidates)] == [1, 2, 6]
    assert len({c[1] for lane in lanes for c in lane}) == 6
    monkeypatch.setattr(agent, "ranked_candidates",
                        lambda args: (candidates, [], [], set(), "ours"))
    monkeypatch.setattr(agent.queue_health, "report", lambda gh: [])
    assert agent.cmd_fleet(agent.build_parser().parse_args(["fleet"])) == 0
    output = capsys.readouterr().out
    assert output.count("shared scope; coordinate before editing") == 5
    assert "scope discovery only" in output

def test_work_heartbeat_preserves_advisory_phase(monkeypatch):
    body = agent.claim_marker("me", ["src/hot.py"], 30, NOW.timestamp(), phase="work")
    monkeypatch.setattr(agent, "issue_comments", lambda n: [comment(1, n, 1, body)])
    monkeypatch.setattr(agent, "agent_id", lambda: "me")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    calls = []
    monkeypatch.setattr(agent, "cmd_claim", lambda args: calls.append(args) or 0)
    assert agent.cmd_heartbeat(agent.build_parser().parse_args(["heartbeat", "42"])) == 0
    assert calls[0].phase == "work" and calls[0].files == "src/hot.py"


def test_ship_pytest_checks_fail_fast_and_use_a_90s_cap(monkeypatch):
    """#3271: focused local checks stop at the first failure and are capped near 90 s."""
    monkeypatch.delenv("SMOOTHCAST_SHIP_CHECK_SECONDS", raising=False)
    tests = {"tests/test_widget.py": "import widget\n"}
    steps = dict(agent.plan_checks(["src/widget.py"], tests))
    assert "-x" in steps["pytest (1 files)"]
    assert agent._ship_check_seconds() == 90
    monkeypatch.setenv("SMOOTHCAST_SHIP_CHECK_SECONDS", "45")
    assert agent._ship_check_seconds() == 45
    monkeypatch.setenv("SMOOTHCAST_SHIP_CHECK_SECONDS", "junk")
    assert agent._ship_check_seconds() == 90
    seen = []
    monkeypatch.setattr(agent, "_run_once", lambda cmd, timeout: seen.append(timeout) or (None, "x"))
    agent.run_headless_check(["pytest", "-q"])
    assert seen == [90]


def test_develop_log_reads_utf8_and_treats_absent_output_as_no_history(monkeypatch, tmp_path):
    """Windows can hand back stdout=None after a locale-codec decode failure: no history, no crash."""
    from types import SimpleNamespace
    agent_dispatch = agent.agent_dispatch
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout=None)

    monkeypatch.setattr(agent_dispatch.subprocess, "run", fake_run)
    assert agent_dispatch.develop_log(tmp_path) == ({}, {})
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"


def test_qualification_first_ranking_preserves_own_claim_and_release_boundaries():
    release = ["P0", "release-2.8.0"]
    blocker = agent.score(issue("P0", release + ["CI_BLOCKED", "next"]),
                          set(), set(), False, 0)
    defect = agent.score(issue("P0", release + ["regression", "now"]),
                         set(), set(), False, 0)
    feature = agent.score(issue("P0", release + ["now", "agent-ready"]),
                          set(), set(), False, 0)
    other = agent.score(issue("P0", ["P0", "release-2.9.0", "CI_BLOCKED", "now"]),
                        set(), set(), False, 0)
    owned = agent.score(issue("P3", ["later"]), set(), set(), True, 0)
    assert owned[0] > blocker[0] > defect[0] > feature[0] > other[0]
    assert "2.8 qualification blocker" in blocker[1]
    assert "2.8 release-critical defect" in defect[1]


def test_qualification_first_does_not_dispatch_pending_claimed_or_deferred(monkeypatch):
    release = ["P0", "release-2.8.0"]
    labels = {
        10: release + ["now", "agent-ready"],
        11: release + ["CI_BLOCKED"],
        12: release + ["CI_BLOCKED", "awaiting-verification"],
        13: release + ["CI_BLOCKED"],
        14: release + ["CI_BLOCKED", "later"],
        15: release + ["CI_BLOCKED"],
        16: release + ["CI_BLOCKED", "needs-human"],
    }
    rows = [{"number": n, "title": "[P0] Work", "state": "open",
             "labels": [{"name": label} for label in tags], "body": ""}
            for n, tags in labels.items()]
    monkeypatch.setattr(agent, "gh", lambda path:
                        [_ticket_pr(100, "sc/issue-13-pending")] if "/pulls?" in path else rows)
    monkeypatch.setattr(agent, "recent_comments",
                        lambda: [marker_comment(1, 15, 1, "rival", [])])
    monkeypatch.setattr(agent, "hot_files", lambda: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent.agent_dispatch, "develop_log", lambda root: ({}, {}))
    ranked, skipped, _, _, _ = agent.ranked_candidates(agent.build_parser().parse_args(["next"]))
    assert [row[1] for row in ranked] == [11, 10]
    reasons = dict(skipped)
    assert "verification queue" in reasons[12]
    assert "pending PR" in reasons[13]
    assert "claimed" in reasons[15]


def test_ship_plan_prioritises_author_tests_and_ring1_without_losing_impact(monkeypatch):
    own = "tests/test_z_author.py"
    guard = "tests/test_z_guard.py"
    heavy = "tests/test_a_heavy.py"
    other = "tests/test_b_other.py"
    reused = "tests/test_reused.py"
    monkeypatch.setattr(agent, "mypy_gated", lambda: set())
    monkeypatch.setattr(agent, "STATIC_GUARDS", (guard, reused))
    monkeypatch.setattr(agent, "tests_for", lambda *args: [heavy, own, other, reused])
    label, cmd = agent.plan_checks([own], {}, extra=[guard, reused], skip=[reused])[-1]
    assert label == "pytest (4 files)"
    assert [name for name in cmd if name.startswith("tests/")] == [own, guard, heavy, other]
    assert "-n" in cmd and reused not in cmd


def test_ship_runs_cheap_files_before_slow_browser_files_after_the_priority_set():
    """#7653: an overflowing 90s budget must defer browser/daemon files, not unit files."""
    files = [f"tests/test_near{i}.py" for i in range(agent.PRIORITY_FILES)]
    files += ["tests/test_x_browser_flow.py", "tests/test_plain_unit.py", "tests/test_headless_e2e_fakecast.py",
              "tests/test_other_unit.py"]
    ordered = agent.cheapest_first(files)
    assert ordered[:agent.PRIORITY_FILES] == files[:agent.PRIORITY_FILES]
    assert ordered[agent.PRIORITY_FILES:] == ["tests/test_plain_unit.py", "tests/test_other_unit.py",
                                              "tests/test_x_browser_flow.py", "tests/test_headless_e2e_fakecast.py"]
    assert sorted(ordered) == sorted(files)
