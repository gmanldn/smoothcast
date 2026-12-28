"""Offline PR identity tests with real temporary Git histories."""
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import check_pr_identity as guard
from ship_patch import shipment_source, MARKER


class PRIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = Path.cwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.old)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        Path("src").mkdir()
        self.version(846)
        self.base = self.commit("initial")

    def git(self, *args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def version(self, patch_number):
        Path("src/version.py").write_text(
            f"MAJOR = 2\nMINOR = 3\nPATCH = {patch_number}\n", encoding="utf-8")

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def _retention_fixture(self):
        Path("tests").mkdir()
        for name in ("test_one.py", "test two_test.py"):
            Path("tests", name).write_text("def test_kept():\n    assert True\n")
        return self.commit("initial tests")

    def test_retention_batches_modified_test_objects(self):
        base = self._retention_fixture()
        for name in ("test_one.py", "test two_test.py"):
            Path("tests", name).write_text("def test_kept():\n    assert 2 == 2\n")
        head = self.commit("change tests")
        with patch.object(guard.subprocess, "run", wraps=subprocess.run) as calls:
            guard.preserve_tests(base, head)
        self.assertEqual([call.args[0][1] for call in calls.call_args_list],
                         ["diff", "cat-file", "cat-file"])

    def test_retention_allows_deleting_a_shadowed_duplicate_def(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").write_text(
            "def test_kept():\n    assert False\n\n\ndef test_kept():\n    assert True\n")
        base = self.commit("shadowed duplicate")
        Path("tests/test_one.py").write_text("def test_kept():\n    assert True\n")
        self.assertIsNone(guard.preserve_tests(base, self.commit("drop the dead copy")))

    def test_retention_still_rejects_losing_the_same_name_in_another_file(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").unlink()
        with self.assertRaisesRegex(guard.TestRemoval, "test_kept"):
            guard.preserve_tests(base, self.commit("delete one of two same-named tests"))

    def test_retention_rejects_removed_scope(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").write_text("def test_new():\n    assert True\n")
        with self.assertRaisesRegex(guard.TestRemoval, "test_kept"):
            guard.preserve_tests(base, self.commit("replace existing test"))

    def test_retention_rejects_deleted_module(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").unlink()
        with self.assertRaisesRegex(guard.TestRemoval, "test_kept"):
            guard.preserve_tests(base, self.commit("delete test module"))

    def test_retention_rejects_type_change(self):
        base = self._retention_fixture()
        # Change the Git tree mode without relying on OS symlink permissions.
        blob = self.git("rev-parse", "HEAD:tests/test_one.py")
        self.git("update-index", "--cacheinfo", f"120000,{blob},tests/test_one.py")
        self.git("commit", "-qm", "replace module with link")
        with self.assertRaisesRegex(guard.TestRemoval, "removed or changed type"):
            guard.preserve_tests(base, self.git("rev-parse", "HEAD"))

    def test_retention_rejects_oversize_before_reading_payload(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").write_text("#" + "x" * (2 * 1024 * 1024))
        head = self.commit("oversized test")
        with patch.object(guard.subprocess, "run", wraps=subprocess.run) as calls:
            with self.assertRaisesRegex(guard.VersionHistoryError, "size budget"):
                guard.preserve_tests(base, head)
        self.assertEqual([call.args[0][1] for call in calls.call_args_list],
                         ["diff", "cat-file"])

    def test_retention_refuses_truncated_or_wrong_identity_batch(self):
        base = self._retention_fixture()
        Path("tests/test_one.py").write_text("def test_kept():\n    assert 2 == 2\n")
        head = self.commit("change tests")
        real = subprocess.run
        for mode in ("metadata", "payload", "wrong_identity"):
            with self.subTest(mode=mode):
                def corrupt(args, *, _mode=mode, **kwargs):
                    result = real(args, **kwargs)
                    if _mode == "metadata" and "--batch-check" in args:
                        result.stdout = result.stdout.splitlines()[0] + b"\n"
                    elif "--batch" in args:
                        if _mode == "payload":
                            result.stdout = result.stdout[:-1]
                        elif _mode == "wrong_identity":
                            result.stdout = b"0" * 40 + result.stdout[40:]
                    return result

                with patch.object(guard.subprocess, "run", side_effect=corrupt):
                    with self.assertRaises(guard.VersionHistoryError):
                        guard.preserve_tests(base, head)

    def test_ticket_on_current_base(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), source))
        guard.validate(self.base, self.commit(f"chore(version): advance shipment PATCH {MARKER}"), "sc/issue-1-test")

    def test_unversioned_source_refused(self):
        Path("feature").write_text("code")
        with self.assertRaisesRegex(guard.VersionHistoryError, "fresh source-bound PATCH"):
            guard.validate(self.base, self.commit("ticket"), "sc/issue-1-test")

    def test_stale_ticket_refused(self):
        Path("feature").write_text("code")
        head = self.commit("ticket")
        self.git("checkout", "-q", "--detach", self.base)
        Path("other").write_text("new develop")
        latest = self.commit("competing integration")
        with self.assertRaisesRegex(guard.VersionHistoryError, "rebase"):
            guard.validate(latest, head, "sc/issue-1-test")

    def test_ticket_cannot_bump_or_decrement_version(self):
        for number in (845, 847):
            self.git("checkout", "-q", "--detach", self.base)
            self.version(number)
            with self.assertRaises(guard.VersionHistoryError):
                guard.validate(self.base, self.commit("invalid ticket"), "sc/issue-1-test")

    def test_release_exact_increment(self):
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), self.base))
        guard.validate(self.base, self.commit("release"), "sc/release-patch-test")

    def test_release_with_other_files_refused(self):
        self.version(847)
        Path("feature").write_text("code")
        with self.assertRaisesRegex(guard.VersionHistoryError, "only advance"):
            guard.validate(self.base, self.commit("mixed"), "sc/release-patch-test")

    def test_older_committer_date_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), source))
        with patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}):
            head = self.commit(f"chore(version): advance shipment PATCH {MARKER}")
        with self.assertRaisesRegex(guard.VersionHistoryError, "date is older"):
            guard.validate(self.base, head, "sc/issue-1-test")


    def _patch_commit(self, source, subject=None, extra=None):
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), source))
        if extra:
            Path(extra).write_text("x")
        return self.commit(subject or f"chore(version): advance shipment PATCH {MARKER}")

    def _refused(self, base, head, branch="sc/issue-1-test"):
        with self.assertRaises(guard.VersionHistoryError):
            guard.validate(base, head, branch)

    def test_patch_commit_with_extra_file_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        self._refused(self.base, self._patch_commit(source, extra="smuggled"))

    def test_patch_commit_with_foreign_subject_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        self._refused(self.base, self._patch_commit(source, subject="chore: tidy"))

    def test_patch_bound_to_wrong_source_refused(self):
        Path("feature").write_text("code")
        self.commit("ticket")
        Path("more").write_text("code")
        self.commit("ticket 2")
        self._refused(self.base, self._patch_commit(self.base))

    def test_second_patch_allocation_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        first = self._patch_commit(source)
        self._refused(self.base, self._patch_commit(first))

    def test_merge_commit_as_patch_allocation_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        self.git("checkout", "-q", "-b", "side", self.base)
        Path("other").write_text("other")
        other = self.commit("other")
        self.git("checkout", "-q", "--detach", source)
        self.git("merge", "-q", "--no-ff", "-m",
                 f"chore(version): advance shipment PATCH {MARKER}", other)
        self._refused(self.base, self.git("rev-parse", "HEAD"))

    def test_ticket_minor_bump_refused(self):
        Path("feature").write_text("code")
        self.commit("ticket")
        Path("src/version.py").write_text("MAJOR = 2\nMINOR = 4\nPATCH = 0\n")
        self._refused(self.base, self.commit("minor"))

    def test_secondary_version_write_refused(self):
        Path("feature").write_text("code")
        source = self.commit("ticket")
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), source) + "PATCH += 1\n")
        self._refused(self.base, self.commit(f"chore(version): advance shipment PATCH {MARKER}"))

    def test_deleted_version_file_refused(self):
        Path("feature").write_text("code")
        self.commit("ticket")
        Path("src/version.py").unlink()
        self._refused(self.base, self.commit("drop version"))

    def test_malformed_or_equal_shas_refused(self):
        for base, head in (("abc", self.base), (self.base, self.base),
                           (self.base.upper(), self.base)):
            self._refused(base, head, "sc/issue-1-test")

    def test_release_patch_must_sit_directly_on_develop(self):
        Path("feature").write_text("code")
        self.commit("ticket")
        Path("feature").unlink()
        self.commit("revert ticket")
        path = Path("src/version.py")
        path.write_text(shipment_source(path.read_text(), self.base))
        self._refused(self.base, self.commit("release"), "sc/release-patch-test")

    def test_release_without_version_change_refused(self):
        Path("src/version.py").write_text(Path("src/version.py").read_text() + "\n")
        self._refused(self.base, self.commit("noop"), "sc/release-patch-test")

    def test_release_cannot_skip_minor(self):
        Path("src/version.py").write_text("MAJOR = 2\nMINOR = 5\nPATCH = 0\n")
        self._refused(self.base, self.commit("skip"), "sc/release-minor-test")


class NoAdminBypassTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_only_dedicated_release_writer_may_use_admin_merge(self):
        offenders = []
        for base in ("scripts", ".github/workflows"):
            for path in (self.ROOT / base).rglob("*"):
                if path.suffix not in {".py", ".yml", ".yaml", ".sh"} or not path.is_file():
                    continue
                for number, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                    stripped = line.strip()
                    if "--admin" in stripped and not stripped.startswith("#"):
                        offenders.append(f"{path.relative_to(self.ROOT).as_posix()}:{number}")
        self.assertEqual([o.split(":")[0] for o in offenders],
                         [".github/workflows/auto-patch.yml"])

    def test_identity_workflow_runs_trusted_base_guard(self):
        text = (self.ROOT / ".github/workflows/pr-identity.yml").read_text()
        self.assertIn('git show "$BASE:scripts/ci/$file"', text)
        self.assertIn('"$guard/check_pr_identity.py"', text)
        self.assertNotIn("--admin", text)


if __name__ == "__main__":
    unittest.main()
