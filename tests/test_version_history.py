"""Regression tests for read-only, multi-agent version history validation."""
from __future__ import annotations

import datetime
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/check_version_history.py"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("check_version_history", SCRIPT)
assert spec and spec.loader
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def source(major=1, minor=2, patch=1):
    return f"MAJOR = {major}\nMINOR = {minor}\nPATCH = {patch}\n"


class ReleaseIdentityMonotonicityTests(unittest.TestCase):
    """#1897: a newer released build never has an earlier date or a reused word.

    Released builds are the first-parent commits that change ``src/version.py``.
    Codename semantics are unchanged - still the repository's disposable
    SHA-derived alias - but a released build must always advance in version and
    date and must introduce a new word, so identity never goes backwards.
    """

    WINDOW = 40

    @staticmethod
    def _git(*args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                              cwd=Path(__file__).resolve().parents[1]).stdout.strip()

    @staticmethod
    def _when(value: str):
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))

    def _released_builds(self) -> list[tuple[tuple[int, int, int], object, str | None]]:
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        import commit_identity

        # A known invalid interval is not a sequence of valid releases. It
        # remains red until the exact coordinator recovery is demonstrated.
        affected = guard.recovered_incident_span(self._git("rev-parse", "HEAD"))
        builds = []
        rows = [line.split("\t") for line in self._git(
            "log", "--first-parent", f"-{self.WINDOW}", "--format=%H%x09%cI",
            "HEAD", "--", "src/version.py").splitlines()]
        rows = [(revision, date) for revision, date in rows if revision not in affected]
        sources = guard.batch_version_sources([revision for revision, _date in rows])
        for (revision, date_text), version_source in zip(rows, sources):
            if version_source is None:
                continue
            try:
                version = guard.parse_version(version_source)
            except guard.VersionHistoryError:
                continue                      # historical format: not our window
            date = self._when(date_text)
            label = f"v{version[0]}.{version[1]}.{version[2]}"
            # The word a released build displays is release_codename: its weapon is
            # PATCH-derived, so it is distinct for every build in the window.
            # codename() alone is a finite SHA alias (64 x 64 shapes): over a
            # 40-draw window it collides by birthday luck and is not the released
            # word. See commit_identity.release_codename.
            builds.append((version, date, commit_identity.release_codename(label, revision)))
        return builds

    def test_released_builds_advance_in_version_date_and_word(self):
        builds = self._released_builds()
        if len(builds) < 2:
            self.skipTest("checkout is too shallow to judge release ordering")
        for newer, older in zip(builds, builds[1:]):
            with self.subTest(release=newer[0]):
                self.assertGreater(newer[0], older[0], "release version went backwards")
                self.assertGreaterEqual(newer[1], older[1], "release date went backwards")
                if newer[2] is not None and older[2] is not None:
                    self.assertNotEqual(newer[2], older[2], "release word was reused")
        words = [word for _version, _date, word in builds if word is not None]
        self.assertEqual(len(words), len(set(words)), "a release word repeated in the window")


class VersionHistoryTests(unittest.TestCase):
    def test_batch_release_sources_match_individual_git_reads(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True,
                                      capture_output=True, text=True).stdout.strip()

            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Test")
            path = root / "src/version.py"
            path.parent.mkdir()
            path.write_text(source(patch=1), encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "first")
            first = git("rev-parse", "HEAD")
            git("rm", "src/version.py")
            git("commit", "-qm", "deleted")
            missing = git("rev-parse", "HEAD")
            path.parent.mkdir(exist_ok=True)
            path.write_text(source(patch=2), encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "second")
            second = git("rev-parse", "HEAD")
            self.assertEqual(guard.batch_version_sources([second, missing, first], cwd=root),
                             [git("show", f"{second}:src/version.py"), None,
                              git("show", f"{first}:src/version.py")])
            self.assertEqual(guard.batch_version_sources([], cwd=root), [])
            self.assertEqual(guard.batch_version_sources([second] * 129, cwd=root),
                             [source(patch=2).strip()] * 129)

    def test_recovered_incident_span_batches_versions_and_preserves_recovery(self):
        previous_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True,
                                      capture_output=True, text=True).stdout.strip()

            try:
                git("init", "-q")
                git("config", "user.email", "test@example.invalid")
                git("config", "user.name", "Test")
                path = root / "src/version.py"
                path.parent.mkdir()
                path.write_text(source(2, 6, 729), encoding="utf-8")
                git("add", ".")
                git("commit", "-qm", "incident")
                incident = git("rev-parse", "HEAD")
                git("branch", "-M", "develop")
                monkey_cwd = Path.cwd()
                os.chdir(root)
                try:
                    with mock.patch.object(guard, "INCIDENT_DEVELOP", incident), \
                            mock.patch.object(guard, "INCIDENT_LOW", (2, 6, 729)), \
                            mock.patch.object(guard, "INCIDENT_PEAK", (2, 6, 738)):
                        bad = []
                        for patch in range(730, 739):
                            path.write_text(source(2, 6, patch), encoding="utf-8")
                            git("add", ".")
                            git("commit", "-qm", f"invalid identity {patch}")
                            bad.append(git("rev-parse", "HEAD"))
                        git("checkout", "-qb", "recovery", incident)
                        path.write_text(source(2, 6, 739), encoding="utf-8")
                        git("add", ".")
                        git("commit", "-qm", guard.RECOVERY_SUBJECT)
                        recovery = git("rev-parse", "HEAD")
                        git("checkout", "develop")
                        tree = git("rev-parse", f"{recovery}^{{tree}}")
                        merge = git("commit-tree", tree, "-p", bad[-1], "-p", recovery,
                                    "-m", "integrated recovery")
                        git("update-ref", "refs/heads/develop", merge)
                        with mock.patch.object(guard, "check_integrated_tip") as check, \
                                mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
                            affected = guard.recovered_incident_span(merge)
                        check.assert_called_once_with(merge)
                        self.assertEqual(run.call_count, 4)
                        self.assertEqual(affected, frozenset([incident, *bad]))
                finally:
                    os.chdir(monkey_cwd)
            finally:
                os.chdir(previous_cwd)

    def test_exactly_one_literal_bounded_version(self):
        self.assertEqual(guard.parse_version(source()), (1, 2, 1))
        for candidate in (
            source() + "PATCH = 2\n",
            "MAJOR = True\nMINOR = 2\nPATCH = 1\n",
            "MAJOR = 1\nMINOR = -2\nPATCH = 1\n",
            "MAJOR = 1\nMINOR = 2\nPATCH = 2**8\n",
            "MAJOR = 1\nMINOR = 2\n",
            source() + "PATCH += 1\n",
            source() + "PATCH: int = 2\n",
            source() + "if True:\n    PATCH = 3\n",
            source() + "(PATCH := 7)\n",
            source() + "for PATCH in range(2):\n    pass\n",
            source() + "del PATCH\n",
            source() + "def PATCH():\n    pass\n",
            source() + "from math import pi as PATCH\n",
            source() + "MAJOR, PATCH = (3, 4)\n",
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaises(guard.VersionHistoryError):
                    guard.parse_version(candidate)

    def test_only_single_step_and_unchanged_transitions(self):
        before = (1, 2, 51)
        for after in ((1, 2, 51), (1, 2, 52), (1, 3, 0), (2, 0, 0)):
            self.assertTrue(guard.valid_transition(before, after))
        for after in ((1, 2, 50), (1, 2, 53), (1, 3, 1), (2, 1, 0), (1, 1, 999)):
            self.assertFalse(guard.valid_transition(before, after))

    def test_range_checks_intermediate_commits_not_just_tip(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(directory), *args], text=True
                ).strip()
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Version Guard Test")
            (directory / "src").mkdir()
            version = directory / "src/version.py"
            def commit(value, name):
                version.write_text(source(patch=value), encoding="utf-8")
                git("add", "src/version.py")
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")
            first = commit(1, "base")
            commit(2, "valid increment")
            commit(4, "invalid skipped patch")
            (directory / "notes.txt").write_text("unrelated", encoding="utf-8")
            git("add", "notes.txt")
            git("commit", "-qm", "unrelated tip")
            last = git("rev-parse", "HEAD")
            previous_git = guard.git
            try:
                def local_git(*args, missing_ok=False):
                    proc = subprocess.run(
                        ["git", "-C", str(directory), *args], capture_output=True, text=True
                    )
                    if proc.returncode:
                        if missing_ok:
                            return None
                        raise guard.VersionHistoryError(proc.stderr.strip() or "git failed")
                    return proc.stdout.strip()
                guard.git = local_git
                with self.assertRaisesRegex(guard.VersionHistoryError, "only unchanged"):
                    guard.check_range(first, last)
            finally:
                guard.git = previous_git


class TicketPatchHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Version Guard Test")
        (self.root / "src").mkdir()
        self.base = self.commit(1, "base")
        patcher = mock.patch.object(guard, "git", self.git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args, missing_ok=False):
        proc = subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True)
        if proc.returncode:
            if missing_ok:
                return None
            raise guard.VersionHistoryError(proc.stderr.strip() or "git failed")
        return proc.stdout.strip()

    def commit(self, patch, subject, *, extra=False, source_suffix=""):
        (self.root / "src/version.py").write_text(
            source(patch=patch) + source_suffix, encoding="utf-8")
        self.git("add", "src/version.py")
        if extra:
            (self.root / "extra.txt").write_text(subject, encoding="utf-8")
            self.git("add", "extra.txt")
        self.git("commit", "--allow-empty", "-qm", subject)
        return self.git("rev-parse", "HEAD")

    def test_linear_history_batches_metadata_and_reads_each_blob_once(self):
        self.commit(1, "unchanged")
        self.commit(2, "increment")
        tip = self.commit(2, "unchanged again")
        with mock.patch.object(guard, "git", wraps=self.git) as calls:
            self.assertEqual(guard.check_range(self.base, tip), 3)
        commands = [call.args[0] for call in calls.call_args_list]
        self.assertEqual(commands.count("log"), 1)
        self.assertEqual(commands.count("rev-parse"), 1)
        self.assertEqual(commands.count("cat-file"), 2)
        self.assertEqual(len(commands), 5)

    def test_integrated_tip_must_advance_version(self):
        unchanged = self.commit(1, "unversioned source")
        with self.assertRaisesRegex(guard.VersionHistoryError, "must advance exactly one"):
            guard.check_integrated_tip(unchanged)
        fresh = self.commit(2, "fresh version")
        guard.check_integrated_tip(fresh)
        jumped = self.commit(4, "skipped release")
        with self.assertRaisesRegex(guard.VersionHistoryError, "must advance exactly one"):
            guard.check_integrated_tip(jumped)

    def test_unallocated_merges_require_a_new_versioned_tip(self):
        # #4849: two source-only merges left the public tip at the same
        # version. Preserve their history, but never qualify either as a tip.
        main = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.commit(2, "valid allocation")
        for index in range(2):
            branch = f"unallocated-{index}"
            self.git("checkout", "-qb", branch)
            self.commit(2, f"source only {index}", extra=True)
            self.git("checkout", "-q", main)
            self.git("merge", "--no-ff", "-qm", f"unallocated merge {index}", branch)
            with self.assertRaisesRegex(guard.VersionHistoryError, "must advance exactly one"):
                guard.check_integrated_tip(self.git("rev-parse", "HEAD"))

        # A fresh coordinator allocation, not a history waiver, restores
        # qualification of the cumulative range and the newly integrated tip.
        self.git("checkout", "-qb", "recovery")
        self.commit(2, "release regression coverage", extra=True)
        self.commit(3, "version allocation")
        self.git("checkout", "-q", main)
        self.git("merge", "--no-ff", "-qm", "integrate recovery", "recovery")
        tip = self.git("rev-parse", "HEAD")
        self.assertEqual(guard.check_range(self.base, tip), 8)
        guard.check_integrated_tip(tip)

    def test_integrated_merge_inherits_exact_pr_version(self):
        main = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.git("checkout", "-qb", "candidate")
        self.commit(1, "source work", extra=True)
        self.commit(2, "version allocation")
        self.git("checkout", "-q", main)
        self.git("merge", "--no-ff", "-qm", "integrate candidate", "candidate")
        tip = self.git("rev-parse", "HEAD")
        guard.check_integrated_tip(tip)
        (self.root / "src/version.py").write_text(source(patch=2) + "# changed at merge\n")
        self.git("add", "src/version.py")
        self.git("commit", "--amend", "--no-edit")
        with self.assertRaisesRegex(guard.VersionHistoryError, "differs from the PR version"):
            guard.check_integrated_tip(self.git("rev-parse", "HEAD"))

    def test_merge_range_carries_forward_the_highest_parent_version(self):
        # A feature branch based on an older develop "merges develop up" and
        # adopts develop's newer version: the first-parent +1 rule must not
        # apply to the merge, or a legitimate merge would brick the range guard.
        main = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.commit(2, "develop advances")
        self.git("checkout", "-qb", "feature")
        (self.root / "feature.txt").write_text("work", encoding="utf-8")
        self.git("add", "feature.txt")
        self.git("commit", "-qm", "feature work")
        self.git("checkout", "-q", main)
        self.commit(3, "develop 3")
        self.commit(4, "develop 4")
        self.commit(5, "develop 5")
        self.git("checkout", "-q", "feature")
        self.git("merge", "--no-ff", "-q", "-m", "merge develop", main)
        merge = self.git("rev-parse", "HEAD")
        self.assertEqual(guard.check_range(self.base, merge), 6)

        # A merge that invents a version absent from every parent still fails.
        (self.root / "src/version.py").write_text(source(patch=9), encoding="utf-8")
        self.git("add", "src/version.py")
        self.git("commit", "--amend", "-q", "--no-edit")
        with self.assertRaisesRegex(guard.VersionHistoryError, "highest merged version"):
            guard.check_range(self.base, self.git("rev-parse", "HEAD"))

    def test_integrated_timestamp_cannot_regress(self):
        tip = self.commit(2, "fresh version")
        real_git = self.git
        def older_commit(*args, **kwargs):
            if args == ("show", "-s", "--format=%ct", tip):
                return "0"
            return real_git(*args, **kwargs)
        with mock.patch.object(guard, "git", older_commit):
            with self.assertRaisesRegex(guard.VersionHistoryError, "timestamp regressed"):
                guard.check_integrated_tip(tip)

    def test_missing_version_blob_fails_closed(self):
        self.git("rm", "src/version.py")
        self.git("commit", "-qm", "remove version")
        tip = self.git("rev-parse", "HEAD")
        with self.assertRaises(guard.VersionHistoryError):
            guard.check_range(self.base, tip)

    def test_initial_tip_checks_empty_parent_and_subject(self):
        self.assertEqual(guard.check_range(guard.ZERO, self.base), 1)

    def test_mixed_historical_formats_reserve_exact_issue_ids(self):
        first = self.commit(2, "chore(version): PATCH for issue #58")
        second = self.commit(3, "chore(version): PATCH 1.2.3 for issue #583 [sc-auto-patch]")
        self.assertEqual(guard.check_range(self.base, second), 2)
        duplicate = self.commit(4, "chore(version): PATCH for issue #58 [sc-auto-patch]")
        with self.assertRaisesRegex(guard.VersionHistoryError, "duplicate PATCH.*#58"):
            guard.check_range(second, duplicate)
        with self.assertRaisesRegex(guard.VersionHistoryError, "duplicate PATCH.*#58"):
            guard.check_range(self.base, duplicate)
        self.assertEqual(guard.check_range(self.base, first), 1)

    def test_existing_duplicates_do_not_block_unrelated_progress_or_new_ticket(self):
        self.commit(2, "chore(version): PATCH for issue #595 [sc-auto-patch]")
        debt = self.commit(3, "chore(version): PATCH for issue #595")
        progress = self.commit(3, "fix: unrelated work")
        self.assertEqual(guard.check_range(debt, progress), 1)
        fresh = self.commit(4, "chore(version): PATCH for issue #596 [sc-auto-patch]")
        self.assertEqual(guard.check_range(debt, fresh), 2)
        duplicate = self.commit(5, "chore(version): PATCH for issue #595")
        with self.assertRaisesRegex(guard.VersionHistoryError, "duplicate PATCH.*#595"):
            guard.check_range(fresh, duplicate)

    def test_new_malformed_or_noncanonical_assignment_fails(self):
        for patch, title, extra, suffix, error in (
            (2, "chore(version): PATCH for issue #0", False, "", "malformed"),
            (2, "chore(version): PATCH 1.2.9 for issue #12", False, "", "subject/version"),
            (1, "chore(version): PATCH for issue #12", False, "", "change only"),
            (2, "chore(version): PATCH for issue #12", True, "", "change only"),
            (2, "chore(version): PATCH for issue #12", False, "extra = 1\n", "exact one-step"),
        ):
            with self.subTest(title=title, patch=patch, extra=extra, suffix=suffix):
                self.git("reset", "--hard", self.base)
                self.git("clean", "-fd")
                tip = self.commit(patch, title, extra=extra, source_suffix=suffix)
                with self.assertRaisesRegex(guard.VersionHistoryError, error):
                    guard.check_range(self.base, tip)

    def test_merge_cannot_introduce_second_assignment_from_side_branch(self):
        main = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.git("checkout", "-qb", "side")
        self.commit(2, "chore(version): PATCH for issue #42")
        self.git("checkout", "-q", main)
        prior = self.commit(2, "chore(version): PATCH for issue #42 [sc-auto-patch]")
        self.git("merge", "--no-ff", "-qm", "merge side", "side")
        merged = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(guard.VersionHistoryError, "duplicate PATCH.*#42"):
            guard.check_range(prior, merged)

    def test_prefix_colliding_issue_ids_stay_distinct(self):
        short = self.commit(2, "chore(version): PATCH for issue #12 [sc-auto-patch]")
        long = self.commit(3, "chore(version): PATCH for issue #123 [sc-auto-patch]")
        self.assertEqual(guard.check_range(self.base, long), 2)
        self.assertEqual(guard.check_range(short, long), 1)
        duplicate = self.commit(4, "chore(version): PATCH for issue #123")
        with self.assertRaisesRegex(guard.VersionHistoryError, "duplicate PATCH.*#123"):
            guard.check_range(long, duplicate)


class VersionHistoryWorkflowTests(unittest.TestCase):
    def test_guard_inputs_and_workflow_changes_trigger_workflow(self):
        workflow = (SCRIPT.parents[2] / ".github/workflows/version-integrity.yml").read_text(
            encoding="utf-8")
        paths = workflow.split("    paths:\n", 1)[1].split("  workflow_dispatch:", 1)[0]
        for path in (
            ".github/workflows/version-integrity.yml",
            "src/version.py",
            "scripts/ci/check_version_history.py",
            "tests/test_version_history.py",
        ):
            with self.subTest(path=path):
                self.assertIn(f"      - {path}\n", paths)


if __name__ == "__main__":
    unittest.main()


def test_high_water_metadata_lookup_batches_large_history_without_losing_rows(monkeypatch):
    import types

    revisions = [f"{n:040x}" for n in range(1, 4098)]
    blob = "a" * 40
    peak_blob = "b" * 40
    calls = []

    def git(*args, **kwargs):
        if args == ("rev-parse", "--is-shallow-repository"):
            return "false"
        if args[0] == "log":
            return "\n".join(revisions)
        raise AssertionError(args)

    def lookup(args, **kwargs):
        assert args == ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"]
        queries = kwargs["input"].decode("ascii").splitlines()
        calls.extend(queries)
        assert len(queries) <= 2048
        output = "".join(f"{peak_blob if q.startswith(revisions[-1] + ':') else blob} blob\n"
                         for q in queries)
        return types.SimpleNamespace(returncode=0, stdout=output.encode("ascii"))

    monkeypatch.setattr(guard, "git", git)
    monkeypatch.setattr(guard, "revision_version", lambda _: (2, 8, 1))
    monkeypatch.setattr(guard, "_blob_versions", {blob: (2, 8, 1), peak_blob: (2, 8, 999)})
    monkeypatch.setattr(guard.subprocess, "run", lookup)
    with mock.patch.object(guard.subprocess, "run", wraps=lookup) as processes:
        assert guard.first_parent_peak(revisions[-1]) == (2, 8, 999)
        assert processes.call_count == 3
    assert calls == [f"{rev}:{guard.VERSION_FILE}" for rev in revisions]
    # A common 1025-revision history previously required three lookups.
    large_history = revisions
    revisions = revisions[:1025]
    calls.clear()
    with mock.patch.object(guard.subprocess, "run", wraps=lookup) as processes:
        assert guard.first_parent_peak(revisions[-1]) == (2, 8, 999)
        assert processes.call_count == 1
    assert calls == [f"{rev}:{guard.VERSION_FILE}" for rev in revisions]

    def truncated(args, **kwargs):
        result = lookup(args, **kwargs)
        if (revisions[-1] + ":").encode("ascii") in kwargs["input"]:
            result.stdout = b""
        return result

    monkeypatch.setattr(guard.subprocess, "run", truncated)
    for revisions in (revisions, large_history):
        with unittest.TestCase().assertRaisesRegex(guard.VersionHistoryError, "incomplete published version history"):
            guard.first_parent_peak(revisions[-1])
