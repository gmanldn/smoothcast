"""Lazy develop qualification and fast-forward promotion to test (#2123).

Pure decision logic plus checked-in workflow contracts. No network, GitHub API,
GTK or subprocesses.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promote_test as pt  # noqa: E402

# Linear history a -> b -> c -> d, with x on an unrelated line.
ORDER = "abcd"


def ancestor(old: str, new: str) -> bool:
    return old in ORDER and new in ORDER and ORDER.index(old) <= ORDER.index(new)


def workflow(name: str) -> str:
    return (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")


def test_newest_unpromoted_head_is_qualified():
    assert pt.plan("d", "d", "b", ancestor) == (True, "newest develop head, not yet promoted")


def test_promoted_and_superseded_heads_are_skipped_without_testing():
    assert pt.plan("b", "d", "b", ancestor)[0] is False
    assert pt.plan("a", "d", "b", ancestor)[1].startswith("already promoted")
    qualify, reason = pt.plan("c", "d", "b", ancestor)
    assert qualify is False and reason.startswith("superseded")


def test_plan_refuses_a_missing_or_diverged_test_branch():
    with pytest.raises(pt.PromoteError, match="seed"):
        pt.plan("d", "d", None, ancestor)
    with pytest.raises(pt.PromoteError, match="non-fast-forward"):
        pt.plan("d", "d", "x", ancestor)


def test_tested_commit_is_promoted_even_after_develop_moved_on():
    assert pt.promotable("c", "d", "b", ancestor) is True
    assert pt.promotable("b", "d", "b", ancestor) is False
    assert pt.promotable("a", "d", "b", ancestor) is False


def test_promotion_refuses_rewritten_develop_and_non_fast_forward():
    with pytest.raises(pt.PromoteError, match="no longer on develop"):
        pt.promotable("x", "d", "b", ancestor)
    with pytest.raises(pt.PromoteError, match="non-fast-forward"):
        pt.promotable("c", "d", "x", ancestor)
    with pytest.raises(pt.PromoteError, match="seed"):
        pt.promotable("c", "d", None, ancestor)


@pytest.mark.parametrize("lanes", [
    {}, {"regressions": "success", "verify": "skipped"},
    {"regressions": "failure", "verify": "success"},
    {"regressions": "success", "verify": "cancelled"},
])
def test_only_lanes_that_all_ran_and_passed_qualify(lanes):
    assert pt.qualified(lanes) is False


def test_all_green_lanes_qualify_and_malformed_lanes_are_rejected():
    assert pt.qualified(pt.parse_lanes(["regressions=success", "verify=success"])) is True
    with pytest.raises(pt.PromoteError):
        pt.parse_lanes(["verify"])


def test_promote_command_refuses_before_any_git_or_api_call(monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("no git or API call may happen for an unqualified run")
    monkeypatch.setattr(pt, "_run", forbidden)
    sha = "a" * 40
    assert pt.main(["promote", "--sha", sha, "--run-url", "u",
                    "--lane", "regressions=success", "--lane", "verify=failure"]) == 1
    assert pt.main(["promote", "--sha", "abc", "--run-url", "u", "--lane", "verify=success"]) == 1
    assert pt.main(["red", "--sha", sha, "--run-url", "u", "--lane", "verify=success"]) == 1
    assert "refusing to promote" in capsys.readouterr().err


def test_promotion_record_names_exact_commit_evidence_and_bounds_the_journal():
    sha, previous = "1" * 40, "2" * 40
    body = pt.pr_body(sha=sha, previous=previous, version="v2.5.40", previous_version="v2.5.1",
                      subjects=[f"change {n}" for n in range(pt.JOURNAL_LIMIT)], total=55,
                      run_url="https://example.invalid/run/1",
                      lanes={"verify": "success", "regressions": "success"})
    assert f"`{sha}` (v2.5.40)" in body and f"`{previous}` (v2.5.1)" in body
    assert "https://example.invalid/run/1" in body
    assert "- regressions: **success**\n- verify: **success**" in body
    assert "... and 15 more" in body and "change 39" in body
    assert "no hardware" in body and "owner-controlled" in body
    assert pt.pr_title("v2.5.40", sha) == "Promote v2.5.40 (11111111) to test"
    assert pt.promote_branch(sha) == "promote/test-111111111111"


def test_tracking_issue_body_is_bounded_and_never_blocks_develop():
    body = pt.issue_body(sha="1" * 40, test="2" * 40, behind=7, run_url="https://example.invalid/r",
                         lanes={"regressions": "failure", "verify": "success"})
    assert "- regressions: **failure**" in body and "Unpromoted changes on develop: 7" in body
    assert "Nothing here blocks `develop`" in body
    assert len(body) < 1000


def test_version_label_reads_constants_without_executing_source():
    assert pt.version_label("MAJOR = 2\nMINOR = 5\nPATCH = 37\n") == "v2.5.37"
    with pytest.raises(pt.PromoteError):
        pt.version_label("MAJOR = 2\n")


def test_qualification_never_blocks_develop_and_never_cancels_a_running_cycle():
    text = workflow("qualify-test.yml")
    events = text.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
    assert "    branches: [develop]" in events
    assert "pull_request" not in events and "schedule" not in events and "paths" not in events
    assert "  group: smoothcast-qualify-test\n  cancel-in-progress: false\n" in text
    assert "github.sha" not in text.split("concurrency:", 1)[1].split("jobs:", 1)[0]
    assert "ref: ${{ github.sha }}" in text
    assert "continue-on-error" not in text


def test_every_lane_is_forced_to_run_and_skipped_or_cancelled_never_promotes():
    text = workflow("qualify-test.yml")
    assert "uses: ./.github/workflows/develop-regressions.yml\n    with:\n      full: true" in text
    assert "uses: ./.github/workflows/verify.yml\n    with:\n      lane: full" in text
    assert "needs: [plan, regressions, verify]" in text
    assert "!contains(needs.*.result, 'cancelled') && !contains(needs.*.result, 'skipped')" in text
    assert '[ "$REGRESSIONS" = success ] && [ "$VERIFY" = success ]' in text
    gate = workflow("develop-regressions.yml")
    assert 'if [ "$FORCE_FULL" = true ]; then\n            echo "class=minor_major"' in gate
    assert gate.index("release_class.py --before") < gate.index('echo "class=minor_major"')
    # The reused gate must not share a queue with per-push runs, which would cancel it.
    assert "${{ github.ref }}${{ inputs.full && '-qualify' || '' }}" in gate
    verify = workflow("verify.yml")
    assert 'if [ "$FORCE_LANE" = full ]; then' in verify
    # A manual Verify run has no inputs (null): the native suite must still run.
    assert "needs.scope.outputs.lane == 'full' && !inputs.skip_native_suite" in verify
    assert "inputs.native_suite" not in verify
    assert "      skip_native_suite: true" in text


def test_job_token_is_read_only_and_main_is_never_touched():
    text = workflow("qualify-test.yml")
    promote = text.split("\n  promote:\n", 1)[1]
    assert "permissions:\n  contents: read\n  actions: read\n" in text
    assert ": write" not in text
    # Only the owner token passes the test ruleset; no silent job-token fallback.
    assert "GH_TOKEN: ${{ secrets.SC_PATCH_TOKEN }}\n" in promote
    assert 'test -n "$GH_TOKEN"' in promote
    assert "persist-credentials: false" in promote
    assert "main" not in text.replace("# main is owner-controlled", "")
    source = (ROOT / "scripts/ci/promote_test.py").read_text(encoding="utf-8")
    assert '"force": False' in source and "refs/heads/main" not in source
    assert "gh pr merge" not in text and "promote_release.py" not in text


def test_covered_tickets_use_full_number_boundaries():
    messages = ("fix: x (Refs #215 #1987)\n\nRefs #12, see PR #2185.\n"
                "#3 at start\nnot an issue: a#7 &#39; #0 #12345678 x#9\n")
    assert pt.covered_tickets(messages) == [3, 12, 215, 1987, 2185]
    assert pt.covered_tickets("") == []


def test_tested_comment_is_inert_to_the_lease_parser_and_claims_no_acceptance():
    sha, previous = "1" * 40, "2" * 40
    body = pt.tested_comment(issue=42, sha=sha, previous=previous, version="v2.5.9", run_url="RUN")
    assert body.startswith("Tested: ")
    assert "claim" not in body.lower()
    assert body.rstrip().endswith(pt.tested_marker(42, sha))
    assert sha[:12] in body and previous[:12] in body and "RUN" in body
    assert "stays open" in body and "not asserted" in body


def test_mark_comments_once_on_open_tickets_and_skips_prs_closed_and_marked(monkeypatch, capsys):
    sha, previous = "1" * 40, "2" * 40
    issues = {5: {"state": "open"}, 6: {"state": "closed"}, 7: {"state": "open", "pull_request": {}},
              8: {"state": "open"}, 9: None, 10: {"state": "open"}}
    already = {8: [{"body": pt.tested_marker(8, sha)}]}
    posted = []

    def git(*args):
        if args[0] == "show":
            return "MAJOR = 2\nMINOR = 5\nPATCH = 9\n"
        assert args == ("log", "--no-merges", "--format=%B", f"{previous}..{sha}")
        return "a (Refs #5 #6)\nb (Refs #7 #8 #9)\nc (Refs #10)\n"

    def api(path, method="GET", payload=None, ok_missing=False):
        number = int(path.split("/issues/")[1].split("/")[0].split("?")[0])
        if method == "POST":
            if number == 10:
                raise pt.PromoteError("boom")
            posted.append(number)
            return {}
        if "/comments" in path:
            return already.get(number, [])
        return issues[number]

    monkeypatch.setattr(pt, "git", git)
    monkeypatch.setattr(pt, "api", api)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: (old, new) == (previous, sha))
    code = pt.main(["mark", "--from", previous, "--sha", sha, "--run-url", "RUN"])
    out = capsys.readouterr().out
    assert posted == [5]
    assert code == 1  # #10 failed to post: reported, and the workflow downgrades it to a warning
    assert "marked 1 ticket(s)" in out and "#5" in out and "could not mark #10" in out
    assert "skipped 4" in out


def test_mark_refuses_unrelated_ranges_and_bounds_each_run(monkeypatch, capsys):
    sha, previous = "1" * 40, "2" * 40
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: False)
    assert pt.main(["mark", "--from", previous, "--sha", sha, "--run-url", "u"]) == 1
    assert pt.main(["mark", "--from", "abc", "--sha", sha, "--run-url", "u"]) == 1
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: True)
    assert pt.main(["mark", "--from", sha, "--sha", sha, "--run-url", "u"]) == pt.NOTHING
    monkeypatch.setattr(pt, "git", lambda *a: "MAJOR = 1\nMINOR = 0\nPATCH = 0\n"
                        if a[0] == "show" else "x (Refs #1 #2 #3)")
    posted = []
    monkeypatch.setattr(pt, "api", lambda path, method="GET", payload=None, ok_missing=False:
                        posted.append(path) if method == "POST" else
                        ([] if "/comments" in path else {"state": "open"}))
    assert pt.main(["mark", "--from", previous, "--sha", sha, "--run-url", "u", "--limit", "2"]) == 0
    assert len(posted) == 2
    assert "1 ticket(s) over the 2-per-run limit" in capsys.readouterr().out


def test_green_runs_mark_covered_tickets_with_the_owner_token_and_never_turn_red():
    text = workflow("qualify-test.yml")
    plan = text.split("\n  plan:\n", 1)[1].split("\n  regressions:\n", 1)[0]
    assert "previous_test: ${{ steps.plan.outputs.previous_test }}" in plan
    mark = text.split("\n  mark:\n", 1)[1]
    assert "needs: [plan, regressions, verify, promote]" in mark
    assert ("needs.regressions.result == 'success' && needs.verify.result == 'success' &&\n"
            "      needs.promote.result == 'success'") in mark
    assert "always()" not in mark
    assert "GH_TOKEN: ${{ secrets.SC_PATCH_TOKEN }}\n" in mark
    assert '--from "$PREVIOUS_TEST" --sha "$GITHUB_SHA"' in mark
    assert "persist-credentials: false" in mark
    assert "::warning::some covered tickets were not marked" in mark
