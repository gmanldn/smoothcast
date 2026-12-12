"""Lazy develop qualification and fast-forward promotion to test (#2123).

Pure decision logic plus checked-in workflow contracts. No network, GitHub API,
GTK or subprocesses.
"""
from pathlib import Path
import re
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


def queued_group_options(text: str, group: str) -> list[list[str]]:
    lines = text.splitlines()
    options = []
    for index, line in enumerate(lines):
        if line.strip() != f"group: {group}":
            continue
        indent = len(line) - len(line.lstrip())
        block = []
        for following in lines[index + 1:]:
            if following.strip():
                following_indent = len(following) - len(following.lstrip())
                if following_indent < indent:
                    break
                if following_indent == indent:
                    block.append(following.strip())
        options.append(block)
    return options


def test_newest_unpromoted_head_is_qualified():
    assert pt.plan("d", "d", "b", ancestor) == (True, "newest develop head, not yet promoted")

def test_superseded_push_is_skipped_but_scheduled_snapshot_can_pin():
    assert pt.plan("c", "d", "b", ancestor, latest_push=True) == (
        False, "superseded push snapshot; newest develop head will be queued")
    assert pt.plan("c", "d", "b", ancestor) == (
        True, "pinned develop snapshot, newer changes wait for next cycle")


def test_queued_stale_push_skips_before_consuming_qualification_budget(monkeypatch, capsys):
    stale, develop, test = "d" * 40, "e" * 40, "b" * 40
    order = {test: 0, stale: 1, develop: 2}
    monkeypatch.setattr(pt, "remote_tip", lambda branch: develop if branch == pt.DEVELOP else test)
    monkeypatch.setattr(pt, "is_ancestor",
                        lambda old, new: order.get(old, -1) <= order.get(new, -1))
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setattr(pt, "qualification_due",
                        lambda *args, **kwargs: pytest.fail("stale push must not consume a qualification attempt"))
    assert pt.main(["plan", "--sha", stale, "--cadence"]) == 0
    output = capsys.readouterr().out
    assert "qualify=false" in output
    assert "superseded push snapshot" in output


def test_promoted_heads_are_skipped_but_pinned_ancestors_are_testable():
    assert pt.plan("b", "d", "b", ancestor)[0] is False
    assert pt.plan("a", "d", "b", ancestor)[1].startswith("already promoted")
    qualify, reason = pt.plan("c", "d", "b", ancestor)
    assert qualify is True and reason.startswith("pinned")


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
    # #3766: every develop push ticks (the cron proved 6-8 h apart); the cron stays as fallback.
    assert "    - cron: '7,37 * * * *'" in events
    assert "  push:\n    branches: [develop]\n" in events
    assert "pull_request" not in events and "paths" not in events and "tags" not in events
    assert '--cadence' in text
    # The workflow singleton is authoritative; the retired two-slot API guard
    # must not make admission dependent on truncated Actions run history.
    plan_job = text.split("\n  plan:\n", 1)[1].split("\n  # Close finished tickets", 1)[0]
    assert '--guard-active' not in plan_job and '--recovery-from' not in plan_job
    assert 'python3 scripts/ci/promote_test.py plan --sha "$GITHUB_SHA" --cadence |' in plan_job
    assert ("  group: smoothcast-qualify-test\n  cancel-in-progress: false\n"
            "  queue: max\n") in text
    assert "recovery-dispatch:" not in text
    continuation = text.split("  continue-qualification:")[1].split("    if:")[0]
    for job in ("plan", "regressions", "verify", "browser-journeys", "strict-release", "close-tested",
                "promote", "report-incomplete", "mark", "record-outcome", "gatekeeper"):
        assert job in continuation.split("needs:")[1]
    assert "-f continuation=true" in text
    promotion_writers = queued_group_options(text, "smoothcast-test-promotion-writer")
    assert len(promotion_writers) >= 2
    assert all("cancel-in-progress: false" in options and "queue: max" in options
               for options in promotion_writers)
    assert "github.sha" not in text.split("concurrency:", 1)[1].split("jobs:", 1)[0]
    assert "ref: ${{ github.sha }}" in text
    # Only issue bookkeeping is advisory; qualification lanes cannot ignore red.
    for lane in ("regressions", "verify", "browser-journeys", "strict-release", "promote"):
        section = text.split(f"\n  {lane}:\n", 1)[1].split("\n  #", 1)[0]
        assert "continue-on-error" not in section


def test_every_lane_is_forced_to_run_and_skipped_or_cancelled_never_promotes():
    text = workflow("qualify-test.yml")
    assert "uses: ./.github/workflows/develop-regressions.yml\n    with:\n      full: true" in text
    assert "uses: ./.github/workflows/verify.yml\n    with:\n      lane: full" in text
    assert "needs: [plan, regressions, verify, browser-journeys]" in text
    assert "!contains(needs.*.result, 'cancelled') && !contains(needs.*.result, 'skipped')" in text
    # Baseline-relative (#3697): failed lanes are judged by promote_test.py, never ignored.
    assert '--lane "regressions=$REGRESSIONS" --lane "verify=$VERIFY"' in text
    assert '--run-id "$GITHUB_RUN_ID" --evidence-dir "$EVIDENCE"' in text
    assert "pattern: regressions-${{ github.sha }}-*" in text
    assert 'if [ "$status" = 11 ]' in text
    gate = workflow("develop-regressions.yml")
    assert 'if [ "$FORCE_FULL" = true ]; then\n            echo "class=minor_major"' in gate
    assert gate.index("release_class.py --before") < gate.index('echo "class=minor_major"')
    # #5714: qualification owns automatic scheduling; manual diagnostics and
    # reusable regression runs share one non-preempting per-ref queue.
    events = gate.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert {line.strip().rstrip(":") for line in events.splitlines()
            if line.startswith("  ") and not line.startswith("   ")
            and not line.strip().startswith("#") and line.strip()} == {"workflow_dispatch", "workflow_call"}
    concurrency = gate.split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)[0]
    assert concurrency.strip().splitlines() == [
        "group: smoothcast-develop-regression-${{ github.ref }}", "  cancel-in-progress: false"]
    verify = workflow("verify.yml")
    assert 'if [ "$FORCE_LANE" = full ]; then' in verify
    # A manual Verify run has no inputs (null): the native suite must still run.
    assert "needs.scope.outputs.lane == 'full' && !inputs.skip_native_suite" in verify
    assert "inputs.native_suite" not in verify
    assert "      skip_native_suite: true" in text


def assert_no_main_branch_reference(text):
    executable = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    # Match the branch token, not incidental words such as "remain".
    assert not re.search(r"(?<![A-Za-z0-9_])main(?![A-Za-z0-9_])", executable)


@pytest.mark.parametrize("reference", ["git push origin main", "refs/heads/main", "ref: main", "origin/main"])
def test_main_branch_reference_guard_rejects_executable_references(reference):
    with pytest.raises(AssertionError):
        assert_no_main_branch_reference(reference)


def test_main_branch_reference_guard_accepts_incidental_words_and_comments():
    assert_no_main_branch_reference("# main is owner-controlled\nsetup/wheel remain required")


def test_job_token_is_read_only_and_main_is_never_touched():
    text = workflow("qualify-test.yml")
    promote = text.split("\n  promote:\n", 1)[1]
    assert "permissions:\n  contents: read\n  actions: read\n" in text
    # Dispatch alone can request a workflow; no branch-write permissions.
    dispatch = text.split("  continue-qualification:\n", 1)[1]
    # Gatekeeper status/ticket bookkeeping (plan, promote, gatekeeper) may write issues only.
    assert "actions: write" in dispatch and text.count("actions: write") == 1
    assert text.count("issues: write") == 3 and text.count(": write") == 4
    assert "contents: write" not in text and "SC_PATCH_TOKEN" not in dispatch
    # Only the owner token passes the test ruleset; no silent job-token fallback.
    assert "GH_TOKEN: ${{ secrets.SC_PATCH_TOKEN }}\n" in promote
    assert 'test -n "$GH_TOKEN"' in promote
    assert "persist-credentials: false" in promote
    assert_no_main_branch_reference(text)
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


def test_verify_portable_matrix_has_attributed_worker_timeout_and_preserves_coverage():
    verify = workflow("verify.yml")
    job = verify.split("    name: Portable regressions (Python ", 1)[1].split(
        "\n  portable-tests-native:", 1)[0]
    assert "'pytest-timeout>=2.3,<3'" in job
    assert "python scripts/ci/native_watchdog_probe.py" in job
    assert "timeout-minutes: 35" in job
    assert job.count("timeout-minutes: 28") == 2
    commands = [line for line in job.splitlines() if "run: python -m pytest -q tests" in line]
    assert len(commands) == 2
    for command in commands:
        assert "-n logical --timeout=180 --timeout-method=thread --max-worker-restart=8" in command
        assert "--junitxml=verify-results.xml" in command
    assert "--cov=src --cov-report=term --cov-fail-under=38" in commands[1]
    assert 'coverage report --include="src/settings_catalog.py" --fail-under=97' in job
    assert "if: always()" in job


def test_green_runs_mark_covered_tickets_with_the_owner_token_and_never_turn_red():
    text = workflow("qualify-test.yml")
    plan = text.split("\n  plan:\n", 1)[1].split("\n  regressions:\n", 1)[0]
    assert "previous_test: ${{ steps.plan.outputs.previous_test }}" in plan
    mark = text.split("\n  mark:\n", 1)[1]
    assert "needs: [plan, regressions, verify, promote]" in mark
    # Only an actual branch promotion gets the bulk delivery notice.
    assert "needs.promote.result == 'success'" in mark
    assert "needs.promote.outputs.promoted == 'true'" in mark
    assert "!contains(needs.*.result, 'cancelled')" in mark
    assert "--scoped" not in mark
    assert "needs: [plan, regressions, verify, browser-journeys]" in text
    assert '--known-red "${KNOWN_RED:-0}"' in mark
    assert "GH_TOKEN: ${{ secrets.SC_PATCH_TOKEN }}\n" in mark
    assert '--from "$PREVIOUS_TEST" --sha "$GITHUB_SHA"' in mark
    assert "persist-credentials: false" in mark
    assert "::warning::some covered tickets were not marked" in mark


@pytest.mark.parametrize("event, same, seconds, expected", [
    ("schedule", True, 3600, False),
    ("schedule", False, 1799, True),
    ("schedule", False, 1800, True),
    ("workflow_dispatch", True, 3600, True),
    ("workflow_dispatch", True, 100, True),
    # A new SHA is admitted immediately; deterministic same-SHA reds wait.
    ("push", True, 3600, False),
    ("push", False, 1799, True),
    ("push", False, 1800, True),
])
def test_immediate_admission_and_unchanged_red_snapshot(event, same, seconds, expected):
    from datetime import datetime, timezone
    now = 2_000_000_000
    stamp = lambda value: datetime.fromtimestamp(value, timezone.utc).isoformat()  # noqa: E731
    sha = "a" * 40
    row = {"id": 42, "head_sha": sha if same else "b" * 40,
           "updated_at": stamp(now - 10)}
    def get(path):
        if "/jobs?" in path:
            return {"jobs": [{"name": "Regressions / Classify release bump",
                              "conclusion": "failure", "started_at": stamp(now - seconds)}]}
        return {"workflow_runs": [row] if "head_sha=" not in path or same else []}
    assert pt.qualification_due("owner/repo", sha, 43, event, now, get)[0] is expected


def test_idle_noop_does_not_spend_qualification_budget():
    row = {"id": 42, "head_sha": "a" * 40, "updated_at": "2033-05-18T03:33:10Z"}
    def get(path):
        if "/jobs?" in path:
            return {"jobs": [{"name": "Regressions / Classify release bump", "conclusion": "skipped"}]}
        return {"workflow_runs": [row]}
    assert pt.qualification_due("owner/repo", "a" * 40, 43, "schedule", 2_000_000_000, get)[0]


@pytest.mark.parametrize("conclusions, expected_calls", [
    (["failure", "cancelled", "cancelled"], 1),
    (["cancelled", "timed_out", "cancelled"], 2),
    (["cancelled", "failure", "cancelled"], 2),
])
def test_cadence_stops_querying_history_after_decisive_attempt(conclusions, expected_calls):
    calls = []
    def get(path):
        if "/jobs?" not in path:
            return {"workflow_runs": [{"id": i + 1, "conclusion": result}
                                     for i, result in enumerate(conclusions)]}
        calls.append(path)
        return {"jobs": [{"name": "Verify / Test lane", "started_at": "t", "conclusion": "success"}]}
    assert not pt.qualification_due("owner/repo", "a" * 40, 99, "push", 2_000_000_000, get)[0]
    assert len(calls) == expected_calls


def test_cadence_refuses_unreadable_history():
    with pytest.raises(pt.PromoteError, match="history"):
        pt.qualification_due("owner/repo", "a" * 40, 43, "schedule",
                             2_000_000_000, lambda path: {})


def test_mark_dry_run_lists_tickets_and_writes_nothing(monkeypatch, capsys):
    sha, previous = "1" * 40, "2" * 40
    writes = []
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: True)
    monkeypatch.setattr(pt, "git", lambda *a: "MAJOR = 1\nMINOR = 0\nPATCH = 0\n"
                        if a[0] == "show" else "x (Refs #4 #5)")
    monkeypatch.setattr(pt, "api", lambda path, method="GET", payload=None, ok_missing=False:
                        writes.append(path) if method != "GET" else
                        ([] if "/comments" in path else {"state": "open"}))
    assert pt.main(["mark", "--from", previous, "--sha", sha, "--run-url", "u", "--dry-run",
                    "--known-red", "3"]) == 0
    assert writes == []
    assert "would mark 2 ticket(s)" in capsys.readouterr().out


@pytest.mark.parametrize("event, ok", [("push", True), ("schedule", True), ("workflow_dispatch", True),
                                       ("workflow_run", False), ("pull_request", False), ("", False)])
def test_plan_cadence_admits_only_known_tick_events(monkeypatch, capsys, event, ok):
    """#3766: push ticks go through the same half-hour budget; unknown events fail closed."""
    sha = "a" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: sha if branch == pt.DEVELOP else "b" * 40)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: old != sha or new == sha)
    seen = []
    monkeypatch.setattr(pt, "qualification_due",
                        lambda repo, s, run_id, ev, now, get: (seen.append(ev), (False, "cooldown"))[1])
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    code = pt.main(["plan", "--sha", sha, "--cadence"])
    out = capsys.readouterr().out
    if ok:
        assert code == 0 and seen == [event]
        assert "qualify=false" in out and "reason=cooldown" in out
    else:
        assert code == 1 and not seen and "qualify=" not in out


def _held(monkeypatch, capsys, scoped):
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: True)
    monkeypatch.setattr(pt, "git", lambda *a: "fix (Refs #4)\nfeat (Refs #5 #6)")
    monkeypatch.setattr(pt, "scoped_tickets", scoped)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    code = pt.main(["held", "--from", "2" * 40, "--sha", "1" * 40, "--lane", "regressions=failure",
                    "--lane", "verify=success", "--run-id", "7", "--evidence-dir", "/nowhere"])
    return code, capsys.readouterr().out


def test_held_lists_tickets_a_new_failing_test_touches(monkeypatch, capsys):
    """#3766: the snapshot closure sweep reuses mark --scoped scoping; held = covered minus clear."""
    code, out = _held(monkeypatch, capsys, lambda args, sha, prev, tickets: ([4, 6], "note"))
    assert code == 0 and out.strip().splitlines()[-1] == "held=5"
    code, out = _held(monkeypatch, capsys, lambda args, sha, prev, tickets: (tickets, ""))
    assert code == 0 and out.strip().splitlines()[-1] == "held="


def test_held_is_all_when_evidence_cannot_be_scoped(monkeypatch, capsys):
    def refuse(*a):
        raise pt.PromoteError("scoped marking refused: lane crashed")
    code, out = _held(monkeypatch, capsys, refuse)
    assert code == 0 and out.strip().splitlines()[-1] == "held=all"


def test_strict_release_cannot_promote_with_advisory_browser_or_skipped_fake_receiver():
    text = workflow("qualify-test.yml")
    gate = text.split("\n  strict-release:\n", 1)[1].split("\n  promote:\n", 1)[0]
    promote = text.split("\n  promote:\n", 1)[1].split("\n  mark:\n", 1)[0]
    assert "needs: [plan, regressions, verify, browser-journeys]" in gate
    assert "jobs = pt.strict_run_jobs(repo, run_id, attempt, sha)" in gate
    assert gate.count("check_run_identity()") == 3
    assert "strict_required_failures(jobs, macos_advisory=advisory)" in gate
    assert "None, strict=True, macos_advisory=advisory)" in gate
    assert 'browser.parse_junit(Path(os.environ["BROWSER_JUNIT"]))' in gate
    assert "browser.verdict(0, counts)" in gate
    assert 'run.get("head_sha") != sha' in gate
    assert 'run.get("run_attempt")' in gate
    assert '("REGRESSIONS", "VERIFY", "BROWSER")' in gate
    assert "needs: [plan, regressions, verify, browser-journeys, strict-release]" in promote
    assert 'if [ "$series" = "2.7" ] || [ "$series" = "2.6" ]; then STRICT=--strict; fi' in promote
    assert promote.index('"$STRICT_RELEASE" != success') < promote.index('promote "${common[@]}"')
    assert '--lane "browser=$BROWSER" --lane "strict-release=$STRICT_RELEASE"' in promote
    assert "strict qualification cannot seed a baseline" in promote


def test_incomplete_admitted_run_reports_without_artifacts_or_promotion(monkeypatch):
    sha, test = "a" * 40, "b" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: test)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: old == new)
    monkeypatch.setattr(pt, "git", lambda *args: "42")
    monkeypatch.setattr(pt, "_tracking_issues", lambda repo: [2142])
    def no_judge(*args):
        pytest.fail("incomplete lanes cannot be judged as complete")
    monkeypatch.setattr(pt, "judge", no_judge)
    writes = []
    monkeypatch.setattr(pt, "api", lambda path, method="GET", payload=None:
                        {} if method == "GET" else writes.append((path, method, payload)))
    assert pt.main(["red", "--sha", sha, "--run-url", "run",
                    "--lane", "regressions=failure", "--lane", "browser=cancelled",
                    "--lane", "promotion=skipped", "--run-id", "42", "--evidence-dir", "missing"]) == 0
    assert len(writes) == 1
    path, method, payload = writes[0]
    assert path.endswith("/issues/2142") and method == "PATCH"
    assert "qualification was incomplete" in payload["body"]
    assert "browser: cancelled; no qualification evidence" in payload["body"]
    assert "promotion: skipped; no qualification evidence" in payload["body"]


def test_incomplete_report_never_attempts_a_promotion_or_runs_on_idle_ticks():
    text = workflow("qualify-test.yml")
    report = text.split("\n  report-incomplete:\n", 1)[1].split("\n  mark:\n", 1)[0]
    assert "needs.plan.outputs.qualify == 'true'" in report
    assert "needs.promote.result == 'skipped'" in report
    assert "needs.promote.result == 'failure'" in report
    assert "needs.promote.outputs.red_recorded != 'true'" in report
    assert 'PROMOTION: ${{ needs.promote.result }}' in report
    assert '--lane "promotion=$PROMOTION-before-report"' in report
    assert 'case "$PROMOTION" in skipped|failure)' in report
    assert "promote_test.py red" in report
    assert "promote_test.py promote" not in report
    assert "download-artifact" not in report
    assert "exit 1" in report
    assert "cancel-in-progress: false" in text



def test_outcome_record_is_separate_from_retry_marker_and_branch_writes():
    text = workflow("qualify-test.yml")
    record = text.split("\n  record-outcome:\n", 1)[1].split("\n  # A push", 1)[0]
    assert "needs.plan.outputs.qualify == 'true'" in record
    assert "needs.promote.result ==" not in record
    assert "needs.promote.outputs.promoted" in record
    assert "needs.promote.outputs.red_recorded" in record
    assert "needs.report-incomplete.result" in record
    assert "GITHUB_RUN_ATTEMPT" in record
    assert "qualification-outcome-${{ github.sha }}-${{ github.run_attempt }}" in record
    assert "SC_PATCH_TOKEN" not in record and "promote_test.py" not in record
    assert "if-no-files-found: error" in record


def test_promotion_red_receipt_is_only_written_after_successful_reporting():
    text = workflow("qualify-test.yml")
    promote = text.split("\n  promote:\n", 1)[1].split("\n  report-incomplete:\n", 1)[0]
    assert "red_recorded: ${{ steps.promote.outputs.red_recorded }}" in promote
    red_call = 'python3 scripts/ci/promote_test.py red "${common[@]}" | tee -a "$GITHUB_STEP_SUMMARY"'
    receipt = 'printf \'red_recorded=true\\n\' >> "$GITHUB_OUTPUT"'
    assert promote.count(receipt) == 2
    assert promote.count(red_call + "\n            " + receipt) == 2
    assert "set -euo pipefail" in promote


def test_refused_promotion_names_the_missing_pull_request_permission(monkeypatch, capsys):
    """#4833: a contents-only token pins the branch but cannot open the promotion record."""
    sha, test = "a" * 40, "b" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: test if branch == pt.TEST else sha)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: (old, new) != (sha, test))

    def git(*args):
        if args[0] == "show":
            return "MAJOR = 2\nMINOR = 6\nPATCH = 775\n"
        return "1" if args[0] == "rev-list" else "user (Refs #1)"
    monkeypatch.setattr(pt, "git", git)

    def api(path, method="GET", payload=None, ok_missing=False):
        if method == "POST" and path.endswith("/pulls"):
            raise pt.PromoteError("gh api POST repos/owner/repo/pulls failed: "
                                  "gh: Resource not accessible by personal access token (HTTP 403)")
        return {} if method == "POST" else []
    monkeypatch.setattr(pt, "api", api)
    assert pt.main(["promote", "--sha", sha, "--run-url", "u", "--lane", "verify=success"]) == 1
    message = capsys.readouterr().err
    assert "Pull requests: read and write" in message and "test is unchanged" in message


def test_early_rejection_never_guesses_from_known_red_or_missing_receipt():
    job = pt.qb.REQUIRED_JOBS[0]
    jobs = {job: "failure", "Browser journeys (release evidence)": None}
    baseline = {job: frozenset({"a::old"})}
    assert pt.definitive_rejection(jobs, {job: baseline[job]}, baseline, strict=False) == []
    assert pt.definitive_rejection(jobs, {}, baseline, strict=False) == []
    assert pt.definitive_rejection(jobs, {job: frozenset({"a::new"})}, baseline, strict=False)
    assert pt.definitive_rejection(jobs, {}, baseline, strict=True)
    assert pt.definitive_rejection({"Verify / Ruff lint": "failure"}, {}, None, strict=False)
    assert not pt.definitive_rejection({"Verify / Ruff lint": None}, {}, None, strict=False)


@pytest.mark.parametrize("proof,other,older,attempted,expected", [
    (True, False, True, False, True),
    (False, False, True, False, False),
    (True, True, True, False, False),
    (True, False, False, False, False),
    (True, False, True, True, False),
])
def test_recovery_slot_requires_definitive_parent_and_unattempted_descendant(proof, other, older, attempted, expected):
    sha, prior = "a" * 40, "b" * 40
    def get(path):
        if "status=in_progress" in path:
            return {"workflow_runs": [{"id": 1}, {"id": 2}] + ([{"id": 3}] if other else [])}
        if path.endswith("/runs/1"):
            return {"id": 1, "head_branch": "develop", "head_sha": prior if older else sha,
                    "path": ".github/workflows/qualify-test.yml"}
        if path.endswith("/runs/1/jobs?per_page=100"):
            return {"jobs": [{"name": pt.RECOVERY_JOB, "status": "in_progress"}] if proof else []}
        if "head_sha=" in path:
            return {"workflow_runs": [{"id": 4}] if attempted else []}
        if path.endswith("/runs/4/jobs?per_page=100"):
            return {"jobs": [{"name": "Verify / Test lane", "started_at": "t", "conclusion": "failure"}]}
        raise AssertionError(path)
    assert pt.recovery_admission("owner/repo", sha, 2, 1, get=get,
                                 ancestor=lambda old, new: old == prior and new == sha)[0] is expected


def test_ordinary_slot_does_not_overlap_an_active_recovery():
    assert not pt.recovery_admission("owner/repo", "a" * 40, 2, None,
                                     get=lambda path: {"workflow_runs": [{"id": 1}, {"id": 2}]})[0]
    assert pt.recovery_admission("owner/repo", "a" * 40, 2, None,
                                 get=lambda path: {"workflow_runs": [{"id": 2}]})[0]


def test_superseded_red_does_not_reopen_tracking_issue(monkeypatch):
    sha, test = "a" * 40, "b" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: test)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: old == sha and new == test)
    monkeypatch.setattr(pt, "api", lambda *a, **kw: pytest.fail("superseded red wrote to GitHub"))
    assert pt.main(["red", "--sha", sha, "--run-url", "run", "--lane", "verify=failure"]) == 0


@pytest.mark.parametrize("attempts,age,conclusion,expected", [
    (1, 299, "cancelled", False),
    (1, 300, "cancelled", True),
    (1, 300, "failure", False),
    (2, 600, "cancelled", False),
])
def test_incomplete_exact_sha_retry_is_bounded(attempts, age, conclusion, expected):
    from datetime import datetime, timezone
    now = 2_000_000_000
    stamp = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
    def get(path):
        if "/jobs?" in path:
            return {"jobs": [{"name": "Verify / Test lane", "started_at": stamp, "conclusion": "success"}]}
        assert "head_sha=" in path
        return {"workflow_runs": [{"id": i + 1, "updated_at": stamp, "conclusion": conclusion}
                                  for i in range(attempts)]}
    assert pt.qualification_due("owner/repo", "a" * 40, 43, "push", now, get)[0] is expected


@pytest.mark.parametrize("attempts,age,expected", [
    (1, 600, True),    # one refusal that wrote no receipt: the bounded retry stands
    (1, 299, False),   # still inside the retry backoff
    (2, 600, False),   # one retry, never a loop
])
def test_promotion_refused_before_any_receipt_keeps_the_bounded_retry(attempts, age, expected):
    """#4833: an API/token refusal wrote no verdict, so it cannot be a deterministic red."""
    from datetime import datetime, timezone
    now = 2_000_000_000
    stamp = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
    def get(path):
        if "/jobs?" in path:
            return {"jobs": [{"name": "Verify / Test lane", "started_at": stamp, "conclusion": "success"},
                             {"name": pt.qb.INCOMPLETE_JOB, "started_at": stamp,
                              "conclusion": "failure"}]}
        assert "head_sha=" in path
        return {"workflow_runs": [{"id": i + 1, "updated_at": stamp, "conclusion": "failure"}
                                  for i in range(attempts)]}
    due, reason = pt.qualification_due("owner/repo", "a" * 40, 43, "push", now, get)
    assert due is expected
    if expected:
        assert reason == "one bounded retry of incomplete qualification"


def test_incomplete_marker_job_name_matches_the_workflow_contract():
    assert f"  report-incomplete:\n    name: {pt.qb.INCOMPLETE_JOB}\n" in workflow("qualify-test.yml")


def test_browser_partition_and_strict_verdict_agree_and_have_bounded_watchdogs():
    import re
    from scripts.ci import major_browser_smoke as smoke, qualify_baseline as baseline

    text = workflow("qualify-test.yml")
    job = text.split("\n  browser-shards:\n", 1)[1].split("\n  browser-journeys:\n", 1)[0]
    matrix = re.search(r"shard: \[([0-9, ]+)\]", job)
    assert matrix is not None
    indices = [int(part) for part in matrix.group(1).split(",")]
    assert indices == list(range(1, smoke.BROWSER_SHARDS + 1))
    assert baseline.BROWSER_SHARD_JOBS == tuple(f"Browser shard ({i})" for i in indices)
    assert "fail-fast: false" in job
    # Watchdogs are bounded and derived from observed durations (lane_deadlines.json),
    # not pinned literals: any retune that keeps diagnostics reachable is valid.
    assert re.search(r"timeout-minutes: \d+", job) and "timeout-minutes: 5\n" in job
    assert "'pytest-timeout>=2.3,<3'" in job
    assert "--timeout=300 --timeout-method=signal" in job
    assert "if-no-files-found: error" in job


def test_browser_jobs_checkout_only_the_exact_candidate_but_promotion_keeps_history():
    text = workflow("qualify-test.yml")
    shard = text.split("\n  browser-shards:\n", 1)[1].split("\n  browser-journeys:\n", 1)[0]
    merge = text.split("\n  browser-journeys:\n", 1)[1].split("\n  regressions:\n", 1)[0]
    for job in (shard, merge):
        assert "fetch-depth: 1" in job and "ref: ${{ github.sha }}" in job
        assert "fetch-depth: 0" not in job
    for name in ("plan", "promote"):
        job = text.split("\n  " + name + ":\n", 1)[1]
        assert "fetch-depth: 0" in job.split("      - name:", 1)[0]



def test_partial_receipt_scope_does_not_require_green_sibling_lanes(monkeypatch, tmp_path):
    from types import SimpleNamespace

    args = SimpleNamespace(lane=["regressions=cancelled", "verify=failure"],
                           partial_receipts=True, run_id=7, evidence_dir=str(tmp_path),
                           repo="gmanldn/smoothcast")
    monkeypatch.setattr(pt, "run_jobs", lambda *a: {"lane": "failure"})
    monkeypatch.setattr(pt, "load_junit", lambda *a: {"lane": frozenset({"tests.test_core::test_x"})})
    def scope(sha, previous, tickets, ids):
        assert ids == ["tests.test_core::test_x"]
        return [4]
    monkeypatch.setattr(pt, "scope_reported_failures", scope)
    assert pt.scoped_tickets(args, "a" * 40, "b" * 40, [4, 5])[0] == [4]


@pytest.mark.parametrize("branch, count, expected", [
    ("feature", 2, True), ("develop", 2, False), ("feature", 3, None), (None, 2, None),
])
def test_admission_fallback_requires_complete_workflow_listing(branch, count, expected):
    def get(path):
        if "?branch=develop&" in path:
            return {"total_count": 2, "workflow_runs": []}
        assert path.endswith("?status=in_progress&per_page=100")
        return {"total_count": count, "workflow_runs": [
            {"id": 2, "head_branch": "develop"}, {"id": 3, "head_branch": branch},
        ]}

    if expected is None:
        with pytest.raises(pt.PromoteError, match="active qualification history truncated"):
            pt.recovery_admission("owner/repo", "a" * 40, 2, None, get=get)
    else:
        assert pt.recovery_admission("owner/repo", "a" * 40, 2, None, get=get)[0] is expected


def test_mark_parallel_reads_serial_writes_and_bounded_prefetch(monkeypatch, capsys):
    import threading

    sha, previous = "1" * 40, "2" * 40
    monkeypatch.setattr(pt, "is_ancestor", lambda *_: True)
    monkeypatch.setattr(pt, "git", lambda *a: "MAJOR = 2\nMINOR = 6\nPATCH = 810\n"
                        if a[0] == "show" else "Refs #1 #2 #3 #4 #5 #6 #7 #8")
    barrier = threading.Barrier(4, timeout=5)
    owner = threading.get_ident()
    reads, writes = [], []

    def api(path, method="GET", payload=None, ok_missing=False):
        number = int(path.split("/issues/")[1].split("/")[0])
        if method == "POST":
            assert threading.get_ident() == owner
            writes.append(number)
            return {}
        assert threading.get_ident() != owner
        if "/comments" in path:
            return []
        reads.append(number)
        if number <= 4:
            barrier.wait()
        if number == 1:
            return {"state": "closed"}
        if number == 2:
            raise pt.PromoteError("read refused")
        return {"state": "open"}

    monkeypatch.setattr(pt, "api", api)
    code = pt.main(["mark", "--from", previous, "--sha", sha, "--run-url", "RUN",
                    "--limit", "4"])
    assert code == 1
    assert writes == [3, 4, 5, 6]
    assert sorted(reads) == [1, 2, 3, 4, 5, 6]
    out = capsys.readouterr().out
    assert "could not mark #2" in out
    assert "2 ticket(s) over the 4-per-run limit" in out


# ---- exact-SHA decision record, MAJOR candidate and state release (#6429) ----

def _cycle_args(tmp_path, **over):
    from types import SimpleNamespace
    base = dict(repo="o/r", build=[], decision_store=str(tmp_path / "decisions.json"),
                promotion_state=None)
    base.update(over)
    return SimpleNamespace(**base)


class _Refs:
    def __init__(self, **refs):
        self.refs = dict(refs)

    def get(self, name):
        return self.refs.get(name)

    def create(self, name, sha):
        if name in self.refs:
            return False
        self.refs[name] = sha
        return True

    def fast_forward(self, name, sha):
        self.refs[name] = sha


def test_major_without_builds_refuses_and_records_nothing(tmp_path):
    args = _cycle_args(tmp_path)
    with pytest.raises(pt.PromoteError, match="build"):
        pt.record_decision(args, "a" * 40, "v3.0.0", "b" * 40, "v2.9.9")
    assert not (tmp_path / "decisions.json").exists()


def test_patch_records_decision_and_creates_no_candidate(tmp_path):
    args = _cycle_args(tmp_path)
    decision = pt.record_decision(args, "a" * 40, "v2.7.5", "b" * 40, "v2.7.4")
    refs = _Refs(test="a" * 40)
    pt.finish_cycle(args, decision, refs)
    assert decision.previous_tip == "b" * 40 and refs.refs == {"test": "a" * 40}


def test_major_creates_candidate_and_replays_from_the_record(tmp_path):
    args = _cycle_args(tmp_path, build=["linux=success"])
    sha, prev = "a" * 40, "b" * 40
    decision = pt.record_decision(args, sha, "v3.0.0", prev, "v2.9.9")
    refs = _Refs(test=sha)
    pt.finish_cycle(args, decision, refs)
    pt.finish_cycle(args, decision, refs)  # replay is a success
    assert refs.refs["Candidate_3.0.0"] == sha
    replay = pt.record_decision(args, sha, "v3.0.0", sha, "v3.0.0")  # test already moved
    assert replay.candidate == "Candidate_3.0.0" and replay.previous_tip == prev


def test_conflicting_candidate_keeps_state_reserved(tmp_path):
    import promotion_state as ps
    state_path = tmp_path / "state.json"
    sha = "a" * 40
    ps.PromotionState(ps.FileStore(state_path)).request(sha, "3.0.0")
    args = _cycle_args(tmp_path, build=["linux=success"], promotion_state=str(state_path))
    decision = pt.record_decision(args, sha, "v3.0.0", "b" * 40, "v2.9.9")
    with pytest.raises(pt.PromoteError, match="recovery"):
        pt.finish_cycle(args, decision, _Refs(test=sha, **{"Candidate_3.0.0": "c" * 40}))
    assert ps.PromotionState(ps.FileStore(state_path)).status()["state"] == "RESERVED"
    pt.finish_cycle(args, decision, _Refs(test=sha))
    assert ps.PromotionState(ps.FileStore(state_path)).status()["state"] == "IDLE"


def test_recovery_success_reports_the_blocker_ticket_to_resolve(tmp_path):
    import promotion_state as ps
    state_path = tmp_path / "state.json"
    sha, fix = "a" * 40, "b" * 40
    state = ps.PromotionState(ps.FileStore(state_path), ticket=lambda spec, existing: existing or 9)
    state.request(sha, "2.7.4")
    state.record_failure(sha, "test_failure", "verify")
    state.begin_recovery(fix, "2.7.5", "owner", "fix")
    args = _cycle_args(tmp_path, promotion_state=str(state_path))
    decision = pt.record_decision(args, fix, "v2.7.5", sha, "v2.7.4")
    assert pt.finish_cycle(args, decision, _Refs(test=fix)).resolved_ticket == 9


def _plan_out(monkeypatch, capsys, *, qualify):
    sha = "a" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: sha if branch == pt.DEVELOP else "b" * 40)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: old != sha or new == sha)
    monkeypatch.setattr(pt, "qualification_due",
                        lambda repo, s, run_id, ev, now, get: (qualify, "cooldown"))
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert pt.main(["plan", "--sha", sha, "--cadence"]) == 0
    return capsys.readouterr().out.splitlines()


def test_plan_that_skips_every_lane_says_plan_only_with_reason(monkeypatch, capsys):
    """A skipped snapshot ends green; the plan output must say nothing was qualified and why."""
    lines = _plan_out(monkeypatch, capsys, qualify=False)
    assert "qualify=false" in lines and "reason=cooldown" in lines
    assert "summary=plan-only: cooldown (no lane ran; nothing was qualified)" in lines


def test_plan_that_admits_a_snapshot_has_no_plan_only_summary(monkeypatch, capsys):
    lines = _plan_out(monkeypatch, capsys, qualify=True)
    assert "qualify=true" in lines
    assert not any("plan-only" in line for line in lines)
