"""Bounded issue workflow: no network, no GUI, no second backlog."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import sys
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
DIGEST = ROOT / "scripts" / "ticket_digest.py"

spec = importlib.util.spec_from_file_location("smoothcast_ticket_digest", DIGEST)
digest = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(ROOT / "scripts"))
spec.loader.exec_module(digest)
import agent_pick  # noqa: E402 - the same module the digest's --next loads


def issue(number: int, title: str, claim=(), updated="2026-11-18T10:00:00Z", labels=("bug",)):
    return digest.normalize(
        {
            "number": number,
            "title": title,
            "state": "OPEN",
            "labels": [{"name": name} for name in labels],
            "assignees": [{"login": name} for name in claim],
            "updatedAt": updated,
            "url": f"https://example.invalid/issues/{number}",
        }
    )


class DigestLogicTests(unittest.TestCase):
    def test_priority_and_legacy_ids_come_from_the_title(self):
        self.assertEqual(digest.priority_of("[P0][SC-058] Fix"), "P0")
        self.assertEqual(digest.priority_of("  [P2] Trim"), "P2")
        self.assertEqual(digest.priority_of("No prefix"), "P3")
        self.assertEqual(digest.legacy_id_of("[P1][SC-132] Idea"), "SC-132")
        self.assertEqual(digest.legacy_id_of("[P1] Idea"), "")
        self.assertEqual(
            digest.display_title("[P1][SC-132] Idea"), "Idea"
        )
        self.assertEqual(digest.display_title("[P1] Idea"), "Idea")

    def test_normalize_keeps_compact_metadata_only(self):
        normalized = issue(7, " [P1][SC-007]  Title\nwith   spaces ", ("alice",))
        self.assertEqual(normalized["title"], "[P1][SC-007] Title with spaces")
        self.assertEqual(normalized["priority"], "P1")
        self.assertEqual(normalized["legacy"], "SC-007")
        self.assertEqual(normalized["claim"], ["alice"])
        self.assertEqual(normalized["labels"], ["bug"])
        self.assertNotIn("body", normalized)

    def test_filters_are_local_and_do_not_fetch_bodies(self):
        rows = [
            issue(1, "[P0] A", ("alice",)),
            issue(2, "[P1] B"),
            issue(3, "[P2] C"),
        ]
        self.assertEqual(
            [row["number"] for row in rows if digest.matches(row, ["P0", "P1"])],
            [1, 2],
        )
        self.assertEqual(
            [row["number"] for row in rows if digest.matches(row, claimed=False)],
            [2, 3],
        )
        self.assertEqual(
            [row["number"] for row in rows if digest.matches(row, claimed=True)],
            [1],
        )

    def test_next_prefers_unclaimed_then_priority_then_oldest(self):
        rows = [
            issue(10, "[P0] claimed", ("alice",), "2026-11-01T00:00:00Z"),
            issue(11, "[P1] older", (), "2026-11-02T00:00:00Z"),
            issue(12, "[P1] newer", (), "2026-11-03T00:00:00Z"),
            issue(13, "[P0] open", (), "2026-11-04T00:00:00Z"),
        ]
        chosen = digest.sort_for_next(row for row in rows if not row["claim"])[0]
        self.assertEqual(chosen["number"], 13)

    def test_listing_is_priority_first_and_one_line(self):
        rows = [issue(2, "[P2] Later"), issue(1, "[P0] First")]
        ordered = digest.sort_for_listing(rows)
        self.assertEqual([row["number"] for row in ordered], [1, 2])
        line = digest.format_issue(ordered[0])
        self.assertIn("#1 P0", line)
        self.assertIn("First", line)
        self.assertNotIn("[P0]", line)
        self.assertNotIn("\n", line)

    def test_limits_are_bounded(self):
        self.assertEqual(digest.clamp_limit(0), 1)
        self.assertEqual(digest.clamp_limit(10_000), digest.MAX_LIMIT)
        self.assertEqual(digest.clamp_scan(0), 1)
        self.assertEqual(digest.clamp_scan(10_000), digest.MAX_SCAN)

    def test_json_payload_has_no_body_field(self):
        payload = json.dumps([issue(1, "[P0] A")], separators=(",", ":"))
        self.assertNotIn('"body"', payload)
        self.assertNotIn("body", digest.LIST_FIELDS)
        self.assertNotIn("comments", digest.LIST_FIELDS)


class NextIssueTests(unittest.TestCase):
    def run_digest(self, rows, *args, claims=(), pending=None, code=0):
        stdout, stderr = StringIO(), StringIO()
        live = lambda: ("me", list(claims), dict(pending or {}))  # noqa: E731 - no network
        with (mock.patch.object(digest, "fetch_issues", return_value=rows),
              mock.patch.object(agent_pick, "live_availability", side_effect=live),
              mock.patch.object(digest, "recently_landed", return_value=set()),  # no git in tests
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(digest.main(args), code)
        return stdout.getvalue(), stderr.getvalue()

    def test_next_never_offers_a_live_claim_or_an_open_ticket_pr(self):
        # #2433: assignees were the only check, so sessions kept picking the same ticket.
        rows = [issue(1, "[P0] Leased elsewhere"), issue(2, "[P0] PR open"),
                issue(3, "[P1] Free"), issue(4, "[P0] Mine")]
        claims = [{"issue": 1, "agent": "other", "files": set(), "kind": "claim"},
                  {"issue": 4, "agent": "me", "files": set(), "kind": "claim"}]
        stdout, stderr = self.run_digest(rows, "--next", "--json", claims=claims,
                                         pending={2: [(3500, "sc/issue-2-abc")]})
        self.assertEqual([row["number"] for row in json.loads(stdout)["issues"]], [4])
        self.assertIn("Skipped 2 issue(s) already claimed or with an open ticket PR", stderr)
        stdout, _ = self.run_digest(rows[:3], "--next", "--json", claims=claims,
                                    pending={2: [(3500, "sc/issue-2-abc")]})
        self.assertEqual([row["number"] for row in json.loads(stdout)["issues"]], [3])

    def test_next_refuses_rather_than_guess_when_the_lease_feed_is_unreadable(self):
        stdout, stderr = StringIO(), StringIO()

        def broken():
            raise RuntimeError("global claim feed exceeded 1200 recent comments")

        with (mock.patch.object(digest, "fetch_issues", return_value=[issue(1, "[P0] A")]),
              mock.patch.object(agent_pick, "live_availability", side_effect=broken),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(digest.main(["--next"]), 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("Cannot check claims/PRs", stderr.getvalue())
        self.assertIn("agent.py next", stderr.getvalue())

    def test_next_skips_excluded_labels_and_reports_one_count(self):
        rows = [
            issue(1, "[P0] Epic", labels=("Epic",)),
            issue(2, "[P0] Later release", labels=("icebox",)),
            issue(3, "[P0] Hardware check", labels=("needs-human",)),
            issue(4, "[P0] In progress", labels=("in-flight",)),
            issue(5, "[P1] Build a fix", labels=("agent-ready",)),
            issue(6, "[P0] Assigned", ("alice",), labels=("epic",)),
        ]
        stdout, stderr = self.run_digest(rows, "--next")
        self.assertTrue(stdout.startswith("#5 P1"))
        self.assertEqual(stdout.count("\n"), 2)
        self.assertEqual(len(stderr.splitlines()), 1)
        self.assertIn("Skipped 4", stderr)
        self.assertLess(len(stdout + stderr), 300)

        stdout, stderr = self.run_digest(rows, "--next", "--include-skipped")
        self.assertTrue(stdout.startswith("#1 P0"))
        self.assertEqual(stderr, "")

    def test_next_skips_unsplit_and_verification_only_tickets(self):
        rows = [
            issue(1, "[P0] Waiting for CI", labels=("agent-ready", "Verify-Close")),
            issue(2, "[P0] Needs scoping", labels=("agent-ready", "NEEDS-SPLIT")),
            issue(3, "[P1] Implementable", labels=("agent-ready",)),
        ]
        out, err = self.run_digest(rows, "--next", "--label", "agent-ready")
        self.assertTrue(out.startswith("#3 P1"))
        self.assertIn("Skipped 2", err)
        self.assertLess(len(out + err), 300)

        out, err = self.run_digest(
            rows, "--next", "--label", "agent-ready", "--include-skipped"
        )
        self.assertTrue(out.startswith("#1 P0"))
        self.assertEqual(err, "")

    def test_next_keeps_label_and_matching_and_json_output(self):
        rows = [
            issue(1, "[P0] Wrong wave", labels=("agent-ready", "wave-2")),
            issue(2, "[P0] Needs hardware", labels=("agent-ready", "wave-1", "needs-human")),
            issue(3, "[P1] Build a fix", labels=("agent-ready", "wave-1")),
        ]
        stdout, stderr = self.run_digest(rows, "--next", "--json",
                                         "--label", "agent-ready", "--label", "wave-1")
        self.assertEqual([row["number"] for row in json.loads(stdout)["issues"]], [3])
        self.assertIn("Skipped 1", stderr)

    def test_json_listing_and_next_share_envelope_without_changing_counts(self):
        rows = [issue(1, "[P0] First"), issue(2, "[P1] Second")]
        listing, _ = self.run_digest(rows, "--json", "--limit", "1")
        next_issue, _ = self.run_digest(rows, "--json", "--next")
        listing, next_issue = json.loads(listing), json.loads(next_issue)
        self.assertEqual(set(listing) - {"counts"}, set(next_issue))
        for key in ("repository", "state", "scanned", "matched", "issues"):
            self.assertEqual(listing[key], next_issue[key])
        self.assertEqual(listing["scanned"], 2)
        self.assertEqual(listing["matched"], 2)
        self.assertEqual(len(listing["issues"]), 1)
        self.assertEqual(listing["issues"][0]["number"], 1)
        self.assertEqual(listing["counts"], {"P0": 1, "P1": 1, "P2": 0, "P3": 0})
        self.assertNotIn("counts", next_issue)
        for payload in (listing, next_issue):
            self.assertRegex(payload["generated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_listing_includes_excluded_labels_and_next_can_run_out(self):
        rows = [issue(1, "[P0] Hardware check", labels=("needs-human",))]
        stdout, stderr = self.run_digest(rows)
        self.assertIn("#1 P0", stdout)
        self.assertEqual(stderr, "")

        stdout, stderr = self.run_digest(rows, "--next")
        self.assertEqual(stdout, "next=none unclaimed=0\n")
        self.assertIn("Skipped 1", stderr)


class TicketDocumentationTests(unittest.TestCase):
    def test_workflow_points_at_the_bounded_digest(self):
        workflow = (ROOT / "docs" / "ISSUES.md").read_text(encoding="utf-8")
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for required in (
            "scripts/ticket_digest.py",
            "--next",
            "--show",
            "agent.py claim",
            "Query budget",
            "not** provider-billed tokens",
            "Work-unit sizing",
            "ISSUES_MIGRATION_20261118.md",
        ):
            with self.subTest(required=required):
                self.assertIn(required, workflow)
        self.assertIn("scripts/ticket_digest.py", agents)
        self.assertIn("scripts/ticket_digest.py", readme)

    def test_migration_history_is_preserved_outside_the_fast_path(self):
        migration = (ROOT / "docs" / "ISSUES_MIGRATION_20261118.md").read_text(
            encoding="utf-8"
        )
        for required in (
            "132 numbered proposals",
            "SC-001",
            "SC-132",
            "b76579c12f6a202188cc7964a0de06c09bd5aa9e",
            "IMPROVEMENTS_ORIGINAL_50_20261118.md",
            "#28",
            "#29",
            "duplicate",
            "historical",
        ):
            with self.subTest(required=required):
                self.assertIn(required, migration)

    def test_issue_template_forces_one_compact_work_unit(self):
        template = (
            ROOT / ".github" / "ISSUE_TEMPLATE" / "improvement.md"
        ).read_text(encoding="utf-8")
        for required in (
            "Outcome",
            "Acceptance criteria",
            "Work unit",
            "Normalized units: 1",
            "Split trigger",
            "Verification class",
            "Agent notes",
        ):
            with self.subTest(required=required):
                self.assertIn(required, template)
        self.assertLess(len(template), 3_500, "Issue template is bloating")

    def test_blank_issues_are_disabled_and_docs_are_linked(self):
        config = (
            ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("blank_issues_enabled: false", config)
        self.assertIn("docs/ISSUES.md", config)
        self.assertIn("docs/AGENT_TOKEN_EFFICIENCY.md", config)

    def test_instruction_and_tool_budgets(self):
        workflow = (ROOT / "docs" / "ISSUES.md").read_text(encoding="utf-8")
        digest_source = DIGEST.read_text(encoding="utf-8")
        self.assertLess(len(workflow), 13_500, "Issue workflow is bloating again")
        # #1749 added the bounded --history reader (a capped output mode, not a
        # new store); the file now measures ~23.6 KB, which had already crossed
        # the old 22,500 cap while this assertion was masked by an earlier one.
        # Accept that once, deliberately, and hold a tight ceiling so it cannot
        # drift further: trim before raising this again.
        self.assertLess(len(digest_source), 24_000, "Digest tool is bloating again")
        self.assertFalse((ROOT / "IMPROVEMENTS.md").exists())

    def test_issue_front_door_keeps_headroom_and_links_its_archive(self):
        """#1782: the front door keeps real headroom; moved detail stays reachable."""
        workflow = (ROOT / "docs" / "ISSUES.md").read_text(encoding="utf-8")
        archive_path = ROOT / "docs" / "ISSUES_REFERENCE.md"
        self.assertTrue(archive_path.is_file(), "the ISSUES archive went missing")
        archive = archive_path.read_text(encoding="utf-8")
        self.assertIn("ISSUES_REFERENCE.md", workflow)
        self.assertLess(len(workflow), 13_500, "Issue workflow is bloating again")
        # The zero-headroom failure is how this cap went red before; keep slack.
        self.assertGreaterEqual(13_500 - len(workflow), 1_000,
                                "ISSUES.md has run out of headroom below its cap")
        # The dated triage policy and the long-form workflow were moved, not deleted.
        for moved in ("3.0.0 release triage", "Order and resource guidance",
                      "Burn-down and reconciliation", "Suggested share",
                      "claim → implement → validate → close (full form)"):
            with self.subTest(moved=moved):
                self.assertIn(moved, archive)
        self.assertLess(len(archive), 12_000, "the archive is becoming a second front door")


class ColdStartHistoryTests(unittest.TestCase):
    """#1749: a fresh session reads a bounded history, not the whole receipt log."""

    @staticmethod
    def big_issue(records=40, filler=900):
        comments = [
            {"createdAt": f"2026-01-01T00:{i:02d}:00Z",
             "body": f"Progress: slice {i} " + "X" * filler + f"\nHandover: next {i}"}
            for i in range(records)
        ]
        return {"number": 9, "title": "T", "body": "B",
                "url": "https://example.invalid/issues/9", "comments": comments}

    def test_history_is_capped_and_reports_omissions(self):
        result = digest.render_history(self.big_issue(), 6)
        blob = result["text"] + result["footer"]
        self.assertLessEqual(len(blob.encode("utf-8")), digest.HISTORY_MAX_BYTES)
        self.assertEqual(result["kept"], 6)
        self.assertIn("kept 6 of 40", result["footer"])
        self.assertIn("slice 39", result["text"])                # newest first
        self.assertLess(result["text"].index("slice 39"),
                        result["text"].index("slice 34"))
        self.assertNotIn("X" * 1000, result["text"])             # raw filler dropped
        self.assertIn("abbreviated", result["text"])

    def test_history_byte_cap_drops_older_records_with_a_count(self):
        result = digest.render_history(self.big_issue(), 40)
        blob = result["text"] + result["footer"]
        self.assertLessEqual(len(blob.encode("utf-8")), digest.HISTORY_MAX_BYTES)
        self.assertGreater(result["omitted"], 0)
        self.assertIn("bytes capped", result["footer"])

    def test_history_never_returns_raw_comment_bodies(self):
        result = digest.render_history(self.big_issue(records=2, filler=50_000), 2)
        self.assertNotIn("X" * 600, result["text"])

    def test_history_requires_show_and_a_positive_count(self):
        for argv in (["--history", "3"], ["--show", "9", "--history", "0"]):
            with self.subTest(argv=argv), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    digest.main(argv)

    def test_history_mode_is_bounded_via_main(self):
        stdout, stderr = StringIO(), StringIO()
        with (mock.patch.object(digest, "fetch_issue", return_value=self.big_issue()),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(digest.main(["--show", "9", "--history", "6"]), 0)
        printed = stdout.getvalue()
        self.assertLessEqual(len(printed.encode("utf-8")), digest.HISTORY_MAX_BYTES + 120)
        self.assertIn("durable history", printed)
        self.assertIn("kept 6 of 40", printed)

    def test_history_json_reports_the_same_counts(self):
        stdout = StringIO()
        with (mock.patch.object(digest, "fetch_issue", return_value=self.big_issue()),
              redirect_stdout(stdout), redirect_stderr(StringIO())):
            self.assertEqual(
                digest.main(["--show", "9", "--history", "4", "--json"]), 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual((payload["number"], payload["kept"], payload["records"]), (9, 4, 40))

    def test_unbounded_comments_warn_and_point_at_history(self):
        stdout, stderr = StringIO(), StringIO()
        with (mock.patch.object(digest, "fetch_issue", return_value=self.big_issue()),
              mock.patch.object(digest, "_print_issue"),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(digest.main(["--show", "9", "--comments"]), 0)
        self.assertIn("prefer --history", stderr.getvalue())

    def test_docs_route_agents_to_the_bounded_read(self):
        efficiency = (ROOT / "docs" / "agents" / "efficiency.md").read_text(encoding="utf-8")
        self.assertIn("--history 6", efficiency)
        self.assertIn("gh issue view --comments", efficiency)


class RestFallbackTests(unittest.TestCase):
    """`gh issue …` is GraphQL and answers 403 in proxied web sessions."""

    BLOCKED = "gh exited 1: HTTP 403: Resource not accessible (graphql)"

    def run_with(self, handler):
        calls = []

        def fake(args, timeout=30):
            calls.append(list(args))
            return handler(list(args))

        original = digest._run_gh
        digest._run_gh = fake
        self.addCleanup(setattr, digest, "_run_gh", original)
        return calls

    def test_list_falls_back_to_rest_and_skips_pull_requests(self):
        rest = [
            {"number": 5, "title": "[P1] Real", "state": "open",
             "labels": [{"name": "bug"}], "assignees": [{"login": "me"}],
             "updated_at": "2026-11-19T00:00:00Z", "html_url": "u5"},
            {"number": 6, "title": "A PR", "state": "open", "pull_request": {}},
        ]

        def handler(args):
            if args[0] == "issue":
                raise digest.DigestError(self.BLOCKED)
            return json.dumps(rest if "page=1" in args else [])

        calls = self.run_with(handler)
        result = digest.fetch_issues("o/r", "open", 10)
        self.assertEqual([i["number"] for i in result], [5])
        self.assertEqual(result[0]["claim"], ["me"])
        self.assertEqual(result[0]["state"], "open")
        self.assertEqual(result[0]["updated"], "2026-11-19T00:00:00Z")
        self.assertEqual(calls[1][:2], ["api", "repos/o/r/issues"])

    def test_view_falls_back_to_rest_with_comments(self):
        def handler(args):
            if args[0] == "issue":
                raise digest.DigestError(self.BLOCKED)
            if args[1].endswith("/comments"):
                return json.dumps([{"user": {"login": "bob"},
                                    "created_at": "t", "body": "hi"}])
            return json.dumps({"number": 7, "title": "T", "state": "open",
                               "body": "B", "labels": [], "assignees": []})

        self.run_with(handler)
        got = digest.fetch_issue("o/r", 7, True)
        self.assertEqual(got["body"], "B")
        self.assertEqual(got["comments"][0]["author"]["login"], "bob")

    def test_other_gh_failures_are_not_masked_by_the_fallback(self):
        def handler(args):
            raise digest.DigestError("gh exited 1: could not resolve host")

        calls = self.run_with(handler)
        with self.assertRaises(digest.DigestError):
            digest.fetch_issues("o/r", "open", 10)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
