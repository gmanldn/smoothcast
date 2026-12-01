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


if __name__ == "__main__":
    unittest.main()
