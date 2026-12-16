"""Tagged-release rules (issue #257): offline, GTK-free."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import release_artifacts as ra  # noqa: E402

SCRIPT = ROOT / "scripts" / "ci" / "release_artifacts.py"


class TagTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "version.py"
        self.file.write_text("MAJOR = 2\nMINOR = 3\nPATCH = 4\n")

    def test_matching_tag_returns_bare_version(self):
        self.assertEqual(ra.check_tag("v2.3.4", self.file), "2.3.4")

    def test_mismatch_and_malformed_tags_are_rejected(self):
        for tag in ("v2.3.5", "2.3.4", "v2.3", "v2.3.4-rc1", "v2.3.4.1", "", "vx.y.z", "v02.3.4x"):
            with self.subTest(tag=tag), self.assertRaises(ra.ReleaseError):
                ra.check_tag(tag, self.file)

    def test_unreadable_version_file_is_rejected(self):
        self.file.write_text("raise SystemExit")
        with self.assertRaises(ra.ReleaseError):
            ra.check_tag("v2.3.4", self.file)

    def test_the_real_repository_version_is_taggable(self):
        self.assertEqual(ra.expected_tag(), "v" + ra.check_tag(ra.expected_tag()))

    def test_cli_exit_codes(self):
        good = subprocess.run([sys.executable, str(SCRIPT), "check-tag", ra.expected_tag()],
                              capture_output=True, text=True)
        bad = subprocess.run([sys.executable, str(SCRIPT), "check-tag", "v0.0.1"],
                             capture_output=True, text=True)
        self.assertEqual(good.returncode, 0)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("does not match", bad.stderr)


class ChecksumTests(unittest.TestCase):
    def test_sha256sums_matches_sha256sum_format_and_covers_both_artifacts(self):
        with tempfile.TemporaryDirectory() as work:
            dist = Path(work)
            (dist / "smoothcast-1.0.0.tar.gz").write_bytes(b"sdist")
            (dist / "smoothcast-1.0.0-py3-none-any.whl").write_bytes(b"wheel")
            (dist / "notes.txt").write_text("ignored")
            lines = ra.checksums(dist).read_text().splitlines()
            self.assertEqual(lines, [
                f"{hashlib.sha256(b'wheel').hexdigest()}  smoothcast-1.0.0-py3-none-any.whl",
                f"{hashlib.sha256(b'sdist').hexdigest()}  smoothcast-1.0.0.tar.gz",
            ])

    def test_missing_wheel_or_sdist_refuses_to_checksum(self):
        with tempfile.TemporaryDirectory() as work:
            dist = Path(work)
            with self.assertRaises(ra.ReleaseError):
                ra.checksums(dist)
            (dist / "only.tar.gz").write_bytes(b"x")
            with self.assertRaises(ra.ReleaseError):
                ra.checksums(dist)


class NotesTests(unittest.TestCase):
    def test_notes_list_subjects_and_state_the_verification_limits(self):
        text = ra.notes("v1.2.3", "v1.2.2", subjects=["fix: a", "", "feat: b"])
        self.assertIn("# SmoothCast v1.2.3", text)
        self.assertIn("since v1.2.2", text)
        self.assertIn("- fix: a\n- feat: b", text)
        self.assertIn("sha256sum -c SHA256SUMS", text)
        self.assertIn("not native receiver", text)

    def test_empty_history_is_stated_not_blank(self):
        self.assertIn("No changes recorded", ra.notes("v1.0.0", subjects=[]))

    def test_notes_read_real_git_history_between_tags_without_merges(self):
        with tempfile.TemporaryDirectory() as work:
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}

            def git(*args):
                subprocess.run(["git", *args], cwd=work, env=env, check=True,
                               capture_output=True)
            git("init", "-q")
            for index, subject in enumerate(("first", "second", "third")):
                Path(work, f"f{index}").write_text(subject)
                git("add", "-A")
                git("commit", "-q", "-m", subject)
                if subject == "first":
                    git("tag", "v0.0.1")
            with unittest.mock.patch.object(ra, "ROOT", Path(work)), \
                 unittest.mock.patch.dict(os.environ, env):
                text = ra.notes("v0.0.2", "v0.0.1", ref="HEAD")
            self.assertIn("- third\n- second", text)
            self.assertNotIn("first", text.split("Changes", 1)[1])


class WorkflowContractTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / ".github/workflows/release.yml").read_text("utf-8")

    def test_tag_match_main_ancestry_and_checksums_are_enforced(self):
        for needle in ("release_artifacts.py check-tag", 'git("merge-base", "--is-ancestor"',
                       "release_artifacts.py checksums dist", "--verify-tag",
                       "python -m build", "verify_installed_artifact.py"):
            self.assertIn(needle, self.workflow)

    def test_default_is_a_dry_run_and_writes_only_for_the_release_job(self):
        self.assertIn("default: false", self.workflow)
        self.assertIn("permissions:\n  contents: read", self.workflow)
        self.assertIn("if: env.PUBLISH == 'true'", self.workflow)
        self.assertNotIn("test_gui_isolated", self.workflow)

    def test_procedure_is_documented(self):
        doc = (ROOT / "docs/RELEASE_FLOW.md").read_text("utf-8")
        self.assertIn("owner", doc)       # main promotion is documented as an owner-only manual step


class ExactReleaseSourceTests(unittest.TestCase):
    def test_release_workflow_binds_actual_tag_and_rechecks_it(self):
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text("utf-8"))
        steps = {s.get("name"): s for s in workflow["jobs"]["release"]["steps"]}
        prepare = steps["Bind release source to exact tag and main"]["run"]
        recheck = steps["Recheck exact published source and main"]["run"]
        cases = ("manual-exact", "not-main", "missing-tag", "push-mismatch",
                 "push-exact", "dry-run", "moved-tag", "retag-same-commit", "changed-head")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                origin = root / "origin"
                origin.mkdir()

                def git(repo, *args):
                    return subprocess.check_output(["git", *args], cwd=repo, text=True,
                                                   stderr=subprocess.PIPE).strip()

                git(origin, "init", "-q", "-b", "main")
                git(origin, "config", "user.name", "Fixture")
                git(origin, "config", "user.email", "fixture@example.invalid")
                (origin / "version").write_text("2.8.0", encoding="utf-8")
                git(origin, "add", ".")
                git(origin, "commit", "-qm", "base")
                base = git(origin, "rev-parse", "HEAD")
                git(origin, "checkout", "-qb", "candidate")
                (origin / "source").write_text("qualified", encoding="utf-8")
                git(origin, "add", ".")
                git(origin, "commit", "-qm", "qualified")
                candidate = git(origin, "rev-parse", "HEAD")
                if case != "missing-tag":
                    git(origin, "tag", "-a", "v2.8.0", "-m", "release", candidate)
                git(origin, "checkout", "-q", "main")
                if case != "not-main":
                    git(origin, "merge", "--ff-only", candidate)
                git(origin, "checkout", "-qb", "develop")
                (origin / "source").write_text("different same-version source", encoding="utf-8")
                git(origin, "add", ".")
                git(origin, "commit", "-qm", "different source")
                checkout = root / "checkout"
                git(root, "clone", "-q", "--no-local", str(origin), str(checkout))
                if case == "push-exact":
                    git(checkout, "checkout", "--detach", candidate)
                event = git(checkout, "rev-parse", "HEAD")
                env_path = root / "env"
                env = {**os.environ, "TAG": "v2.8.0", "GITHUB_SHA": event,
                       "GITHUB_EVENT_NAME": "push" if case.startswith("push-") else "workflow_dispatch",
                       "PUBLISH": "false" if case == "dry-run" else "true",
                       "GITHUB_ENV": str(env_path)}

                def run(code):
                    return subprocess.run([sys.executable, "-I", "-c", code], cwd=checkout,
                                          env=env, capture_output=True, text=True, timeout=30)

                result = run(prepare)
                if case in ("not-main", "missing-tag", "push-mismatch"):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(env_path.exists())
                    self.assertEqual(git(checkout, "rev-parse", "HEAD"), event)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                env.update(line.split("=", 1) for line in env_path.read_text().splitlines())
                expected = event if case == "dry-run" else candidate
                self.assertEqual(env["RELEASE_SHA"], expected)
                self.assertEqual(git(checkout, "rev-parse", "HEAD"), expected)
                if case == "dry-run":
                    self.assertEqual(env["RELEASE_TAG_OBJECT"], "")
                    continue
                if case in ("moved-tag", "retag-same-commit"):
                    target = base if case == "moved-tag" else candidate
                    git(origin, "tag", "-fa", "v2.8.0", target, "-m", "different annotation")
                elif case == "changed-head":
                    git(checkout, "checkout", "--detach", event)
                result = run(recheck)
                self.assertEqual(result.returncode == 0,
                                 case not in ("moved-tag", "retag-same-commit", "changed-head"), result.stderr)


if __name__ == "__main__":
    unittest.main()
