"""End-to-end isolated git races for the private per-shipment PATCH allocator."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ci"))
import ship_patch
import integration_queue


class PatchShipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bare = self.root / "origin.git"
        self.git(self.root, "init", "--bare", str(self.bare))
        self.worker1 = self.clone("one")
        (self.worker1 / "src").mkdir()
        (self.worker1 / "src/version.py").write_text(
            "MAJOR = 1\nMINOR = 2\nPATCH = 51\n", encoding="utf-8")
        self.git(self.worker1, "add", "src/version.py")
        self.git(self.worker1, "commit", "-m", "baseline")
        self.git(self.worker1, "branch", "-M", "develop")
        self.git(self.worker1, "push", "-u", "origin", "develop")
        self.worker2 = self.clone("two")
        self.git(self.worker2, "checkout", "-b", "develop", "origin/develop")

    @staticmethod
    def git(folder, *args):
        r = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(f"git {args} failed: {r.stderr}")
        return r.stdout.strip()

    def clone(self, name):
        directory = self.root / name
        self.git(self.root, "clone", str(self.bare), str(directory))
        self.git(directory, "config", "user.email", "test@example.invalid")
        self.git(directory, "config", "user.name", name)
        return directory

    def pending_code(self, worker, name):
        (worker / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
        self.git(worker, "add", f"{name}.txt")
        self.git(worker, "commit", "-m", f"fix: {name}")

    def fetch(self, worker):
        self.git(worker, "fetch", "origin", "develop")
        return self.git(worker, "rev-parse", "origin/develop")

    def test_both_agents_ship_distinct_patches_without_lost_code(self):
        self.pending_code(self.worker1, "first")
        self.pending_code(self.worker2, "second")
        a = self.fetch(self.worker1)
        b = self.fetch(self.worker2)
        self.assertEqual(a, b)
        ship_patch.assign_private_patch(self.worker1, a, 583)
        ship_patch.assign_private_patch(self.worker2, b, 584)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        rejected = subprocess.run(
            ["git", "push", "origin", "HEAD:develop"], cwd=self.worker2,
            capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        new_head = self.fetch(self.worker2)
        self.assertTrue(ship_patch.recover_private_patch(self.worker2, new_head))
        self.git(self.worker2, "rebase", "origin/develop")
        ship_patch.assign_private_patch(self.worker2, new_head, 584)
        self.git(self.worker2, "push", "origin", "HEAD:develop")
        self.assertEqual(self.git(self.worker2, "show", "HEAD:src/version.py").splitlines()[-1],
                         "PATCH = 53")
        self.assertEqual(self.git(self.worker2, "log", "--format=%s", "origin/develop").count(
            "[sc-auto-patch]"), 2)
        self.assertTrue((self.worker2 / "first.txt").exists())
        self.assertTrue((self.worker2 / "second.txt").exists())

    def test_same_issue_race_reuses_first_assignment_without_losing_code(self):
        self.pending_code(self.worker1, "first")
        self.pending_code(self.worker2, "second")
        a = self.fetch(self.worker1)
        b = self.fetch(self.worker2)
        first = ship_patch.assign_private_patch(self.worker1, a, 583)
        ship_patch.assign_private_patch(self.worker2, b, 583)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        rejected = subprocess.run(
            ["git", "push", "origin", "HEAD:develop"], cwd=self.worker2,
            capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        remote = self.fetch(self.worker2)
        self.assertTrue(ship_patch.recover_private_patch(self.worker2, remote))
        self.git(self.worker2, "rebase", "origin/develop")
        self.assertIsNone(ship_patch.assign_private_patch(self.worker2, remote, 583))
        self.git(self.worker2, "push", "origin", "HEAD:develop")
        tip = self.fetch(self.worker2)
        self.assertEqual(ship_patch.published_assignment(self.worker2, tip, 583), first)
        self.assertEqual(ship_patch.parsed((self.worker2 / "src/version.py").read_text()),
                         (1, 2, 52))
        self.assertTrue((self.worker2 / "first.txt").exists())
        self.assertTrue((self.worker2 / "second.txt").exists())
        self.assertIsNone(ship_patch.published_assignment(self.worker2, tip, 58))

    def test_numbered_historical_subject_is_reused(self):
        remote = self.fetch(self.worker1)
        ship_patch.assign_private_patch(self.worker1, remote, 583)
        self.git(self.worker1, "commit", "--amend", "-m",
                 "chore(version): PATCH 1.2.52 for issue #583 [sc-auto-patch]")
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        remote = self.fetch(self.worker1)
        self.assertEqual(ship_patch.published_assignment(self.worker1, remote, 583), remote)
        self.assertIsNone(ship_patch.assign_private_patch(self.worker1, remote, 583))
        self.assertIsNone(ship_patch.published_assignment(self.worker1, remote, 58))
        self.assertEqual(ship_patch.parsed((self.worker1 / "src/version.py").read_text()),
                         (1, 2, 52))

    def test_numbered_subject_must_match_actual_version(self):
        remote = self.fetch(self.worker1)
        ship_patch.assign_private_patch(self.worker1, remote, 583)
        self.git(self.worker1, "commit", "--amend", "-m",
                 "chore(version): PATCH 1.2.99 for issue #583 [sc-auto-patch]")
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.published_assignment(self.worker1, self.fetch(self.worker1), 583)

    def test_published_marker_with_wrong_diff_fails_closed(self):
        self.pending_code(self.worker1, "not-a-version")
        self.git(self.worker1, "commit", "--amend", "-m",
                 "chore(version): PATCH for issue #583 [sc-auto-patch]")
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.published_assignment(self.worker1, self.fetch(self.worker1), 583)

    def test_never_drop_a_patch_already_on_remote_after_ack_loss(self):
        self.pending_code(self.worker1, "safe")
        remote = self.fetch(self.worker1)
        sha = ship_patch.assign_private_patch(self.worker1, remote, 583)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        self.assertFalse(ship_patch.recover_private_patch(self.worker1, self.fetch(self.worker1)))
        self.assertEqual(self.git(self.worker1, "rev-parse", "HEAD"), sha)
        self.assertIsNone(ship_patch.assign_private_patch(
            self.worker1, self.fetch(self.worker1), 583))

    def test_fail_closed_on_dirty_or_malformed_staged_state(self):
        self.pending_code(self.worker1, "safe")
        remote = self.fetch(self.worker1)
        (self.worker1 / "src/version.py").write_text("PATCH = 55\n", encoding="utf-8")
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.assign_private_patch(self.worker1, remote, 583)
        (self.worker1 / "src/version.py").write_text(
            "MAJOR = 1\nMINOR = 2\nPATCH = 51\n", encoding="utf-8")
        (self.worker1 / "scratch.txt").write_text("not staged\n", encoding="utf-8")
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.assign_private_patch(self.worker1, remote, 583)

    def test_explicit_valid_bump_does_not_double_increment(self):
        self.pending_code(self.worker1, "manual")
        p = self.worker1 / "src/version.py"
        p.write_text(ship_patch.patch_source(p.read_text()), encoding="utf-8")
        self.git(self.worker1, "add", "src/version.py")
        self.git(self.worker1, "commit", "-m", "chore: owner-approved bump")
        self.assertIsNone(ship_patch.assign_private_patch(
            self.worker1, self.fetch(self.worker1), 583))
        self.assertEqual(ship_patch.parsed(p.read_text()), (1, 2, 52))

    def test_two_pr_candidates_same_patch_conflict_and_retry(self):
        self.pending_code(self.worker1, "first")
        self.pending_code(self.worker2, "second")
        base = self.fetch(self.worker1)
        self.assertEqual(base, self.fetch(self.worker2))
        first = ship_patch.assign_shipment_patch(self.worker1, base)
        second = ship_patch.assign_shipment_patch(self.worker2, base)
        self.assertNotEqual(first, second)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        latest = self.fetch(self.worker2)
        result = subprocess.run(["git", "merge", "--no-commit", "origin/develop"],
                                cwd=self.worker2, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.git(self.worker2, "merge", "--abort")
        self.assertTrue(ship_patch.recover_private_patch(self.worker2, latest))
        self.git(self.worker2, "rebase", "origin/develop")
        ship_patch.assign_shipment_patch(self.worker2, latest)
        self.assertEqual(ship_patch.parsed((self.worker2 / "src/version.py").read_text()), (1, 2, 53))
        self.assertTrue((self.worker2 / "first.txt").exists())
        self.assertTrue((self.worker2 / "second.txt").exists())

    def test_regenerated_shipment_patch_replays_the_exact_commit(self):
        """A reconciled replay must reproduce the SHA the receipt promised.

        The version-only commit is bound to its source, not the wall clock, so
        rebuilding an unchanged slice after a lost push acknowledgement yields
        the identical SHA instead of stranding the second one.
        """
        self.pending_code(self.worker1, "replay")
        base = self.fetch(self.worker1)
        first = ship_patch.assign_shipment_patch(self.worker1, base)
        self.assertTrue(ship_patch.recover_private_patch(self.worker1, base))
        # A slow replay (different clock) must regenerate the same commit.
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2030-01-01T00:00:00+00:00"}):
            second = ship_patch.assign_shipment_patch(self.worker1, base)
        self.assertEqual(first, second)

    def test_patch_parser_and_bounds(self):
        self.assertEqual(ship_patch.parsed("MAJOR = 1\nMINOR = 2\nPATCH = 7\n"),
                         (1, 2, 7))
        self.assertIn("PATCH = 8", ship_patch.patch_source(
            "MAJOR = 1\nMINOR = 2\nPATCH = 7\n"))
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.parsed("MAJOR = 1\nPATCH = 7\n")
        with self.assertRaises(ship_patch.PatchAllocationError):
            ship_patch.patch_source("MAJOR = 1\nMINOR = 2\nPATCH = 2147483647\n")



    def test_high_water_survives_historical_absent_version_path(self):
        from check_version_history import first_parent_peak, recovery_version, VersionHistoryError
        worker = self.worker1
        path = worker / "src/version.py"
        # Historical deletion must not erase the previous published high-water.
        path.unlink()
        self.git(worker, "add", "-u")
        self.git(worker, "commit", "-m", "historical absent version")
        missing = self.git(worker, "rev-parse", "HEAD")
        path.write_text("MAJOR = 1\nMINOR = 2\nPATCH = 49\n", encoding="utf-8")
        self.git(worker, "add", "src/version.py")
        self.git(worker, "commit", "-m", "restore older version")
        base = self.git(worker, "rev-parse", "HEAD")
        previous_cwd = Path.cwd()
        os.chdir(worker)
        self.addCleanup(os.chdir, previous_cwd)
        self.assertEqual(first_parent_peak(base), (1, 2, 51))
        self.assertEqual(recovery_version(base), (1, 2, 52))
        # #5535: historical blobs are parsed once per process; a repeat costs
        # only the current revision, and still reports the same high-water.
        import check_version_history
        from unittest import mock
        with mock.patch.object(check_version_history, "parse_version",
                               wraps=check_version_history.parse_version) as parse:
            self.assertEqual(first_parent_peak(base), (1, 2, 51))
        self.assertEqual(parse.call_count, 1)
        with self.assertRaises(VersionHistoryError):
            first_parent_peak(missing)  # current base must still have a version
        path.write_text("invalid version source!", encoding="utf-8")
        self.git(worker, "commit", "-am", "malformed version")
        path.write_text("MAJOR = 1\nMINOR = 2\nPATCH = 50\n", encoding="utf-8")
        self.git(worker, "commit", "-am", "restore valid version")
        with self.assertRaises(VersionHistoryError):
            first_parent_peak(self.git(worker, "rev-parse", "HEAD"))

    def test_serial_queue_recovers_above_published_peak_without_reusing_patch(self):
        worker = self.worker1
        version = worker / "src/version.py"
        version.write_text("MAJOR = 1\nMINOR = 2\nPATCH = 52\n", encoding="utf-8")
        self.git(worker, "commit", "-am", "previous published high-water")
        version.write_text("MAJOR = 1\nMINOR = 2\nPATCH = 49\n", encoding="utf-8")
        self.git(worker, "commit", "-am", "simulate bad integration")
        base = self.git(worker, "rev-parse", "HEAD")
        self.pending_code(worker, "recovery-source")
        source = self.git(worker, "rev-parse", "HEAD")
        previous_cwd = Path.cwd()
        os.chdir(worker)
        self.addCleanup(os.chdir, previous_cwd)
        branch = "sc/issue-4725-recovery"
        candidate = integration_queue.prepare(base, source, branch)
        self.assertEqual(ship_patch.parsed(self.git(worker, "show", f"{candidate}:src/version.py")),
                         (1, 2, 53))
        self.assertEqual(self.git(worker, "show", "-s", "--format=%s", candidate),
                         integration_queue.RECOVERY_SUBJECT)
        self.assertEqual(integration_queue.prepare(base, candidate, branch), candidate)
        self.assertTrue(integration_queue.ancestor(source, candidate))
        self.assertEqual(self.git(worker, "rev-parse", "HEAD"), source)
        from check_pr_identity import validate
        from check_version_history import VersionHistoryError, check_integrated_tip
        stale = ship_patch.shipment_source(version.read_text(), source)
        version.write_text(stale, encoding="utf-8")
        self.git(worker, "commit", "-am", integration_queue.SUBJECT)
        ordinary = self.git(worker, "rev-parse", "HEAD")
        with self.assertRaises(VersionHistoryError):
            validate(base, ordinary, branch)
        merged = integration_queue.commit_tree(
            self.git(worker, "rev-parse", candidate + "^{tree}"),
            [base, candidate], "integrated recovery")
        check_integrated_tip(merged)

    def test_serial_queue_reallocates_stale_tail_without_rewriting_source(self):
        self.pending_code(self.worker1, "first")
        self.pending_code(self.worker2, "second")
        base = self.fetch(self.worker1)
        source = self.git(self.worker2, "rev-parse", "HEAD")
        stale = ship_patch.assign_shipment_patch(self.worker2, base)
        winner = ship_patch.assign_shipment_patch(self.worker1, base)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        self.assertEqual(self.fetch(self.worker2), winner)
        previous_cwd = Path.cwd()
        os.chdir(self.worker2)
        self.addCleanup(os.chdir, previous_cwd)
        branch = "sc/issue-584-queue"
        candidate = integration_queue.prepare(winner, stale, branch)
        self.assertNotEqual(candidate, stale)
        self.assertTrue(integration_queue.ancestor(source, candidate))
        self.assertTrue(integration_queue.ancestor(winner, candidate))
        self.assertEqual(self.git(self.worker2, "rev-parse", "HEAD"), stale)
        self.assertEqual(self.git(self.worker2, "status", "--porcelain"), "")
        version = self.git(self.worker2, "show", f"{candidate}:src/version.py")
        self.assertEqual(ship_patch.parsed(version), (1, 2, 53))
        self.assertIn(f'BUILD_ALLOCATION = "{self.git(self.worker2, "rev-parse", candidate + "^")}"', version)
        self.assertEqual(self.git(self.worker2, "show", f"{candidate}:first.txt"), "first")
        self.assertEqual(self.git(self.worker2, "show", f"{candidate}:second.txt"), "second")
        self.assertEqual(integration_queue.prepare(winner, candidate, branch), candidate)
        self.assertEqual(integration_queue.prepare(winner, stale, branch), candidate)

    def test_serial_queue_rejects_real_conflicts_and_manual_version_edits(self):
        self.pending_code(self.worker1, "shared")
        (self.worker2 / "shared.txt").write_text("different\n")
        self.git(self.worker2, "add", "shared.txt")
        self.git(self.worker2, "commit", "-m", "different source")
        base = self.fetch(self.worker1)
        winner = ship_patch.assign_shipment_patch(self.worker1, base)
        self.git(self.worker1, "push", "origin", "HEAD:develop")
        self.fetch(self.worker2)
        head = self.git(self.worker2, "rev-parse", "HEAD")
        previous_cwd = Path.cwd()
        os.chdir(self.worker2)
        self.addCleanup(os.chdir, previous_cwd)
        with self.assertRaises(integration_queue.Refused):
            integration_queue.prepare(winner, head, "sc/issue-584-queue")
        self.assertEqual(self.git(self.worker2, "rev-parse", "HEAD"), head)
        p = self.worker2 / "src/version.py"
        p.write_text(ship_patch.patch_source(p.read_text()))
        self.git(self.worker2, "add", "src/version.py")
        self.git(self.worker2, "commit", "-m", "manual version change")
        manual = self.git(self.worker2, "rev-parse", "HEAD")
        with self.assertRaisesRegex(integration_queue.Refused, "metadata"):
            integration_queue.prepare(winner, manual, "sc/issue-584-queue")

    def test_serial_queue_prepares_source_only_once(self):
        self.pending_code(self.worker2, "source")
        base = self.fetch(self.worker2)
        head = self.git(self.worker2, "rev-parse", "HEAD")
        previous_cwd = Path.cwd()
        os.chdir(self.worker2)
        self.addCleanup(os.chdir, previous_cwd)
        branch = "sc/issue-584-queue"
        candidate = integration_queue.prepare(base, head, branch)
        self.assertEqual(self.git(self.worker2, "rev-parse", candidate + "^"), head)
        self.assertEqual(integration_queue.prepare(base, candidate, branch), candidate)
        self.assertEqual(integration_queue.prepare(base, head, branch), candidate)
        with self.assertRaisesRegex(integration_queue.Refused, "already integrated"):
            integration_queue.prepare(candidate, head, branch)


    def test_serial_queue_requires_independent_visual_oracle_approval(self):
        base = self.fetch(self.worker2)
        contract = self.worker2 / "tests/visual_contract.json"
        contract.parent.mkdir()
        contract.write_text('{"pixel_baseline_status":"approved"}\n', encoding="utf-8")
        self.git(self.worker2, "add", "tests/visual_contract.json")
        self.git(self.worker2, "commit", "-m", "change visual oracle")
        head = self.git(self.worker2, "rev-parse", "HEAD")
        previous_cwd = Path.cwd()
        os.chdir(self.worker2)
        self.addCleanup(os.chdir, previous_cwd)
        branch = "sc/issue-7553-visual-approval"
        guard = integration_queue.visual_approval
        delta = guard.protected_delta(integration_queue.git, base, head)
        with mock.patch.dict(os.environ, {guard.APPROVAL_ENV: ""}):
            with self.assertRaisesRegex(integration_queue.HandoffRefused, "owner approval required"):
                integration_queue.prepare(base, head, branch)
        with mock.patch.dict(os.environ, {guard.APPROVAL_ENV: guard.digest(delta)}):
            candidate = integration_queue.prepare(base, head, branch)
            self.assertEqual(self.git(self.worker2, "rev-parse", candidate + "^"), head)
            self.assertEqual(integration_queue.prepare(base, candidate, branch), candidate)


if __name__ == "__main__":
    unittest.main()
