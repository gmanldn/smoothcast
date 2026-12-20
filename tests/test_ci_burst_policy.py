"""CI burst-control contract: frequent develop pushes cannot flood runners (#539, #511).

Owner policy (#511, #579): Verify, CodeQL and packaging are opt-in/scheduled; only the
risk-scoped portal security check reacts to develop pushes. Main is never promoted.

No PyYAML, GTK, runner, network or GitHub API is needed; exercise the workflow
contracts from checked-in source. The regular CI syntax job runs these tests.
"""
from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
BURST = ("verify.yml", "portal-security.yml", "codeql.yml", "package.yml")


def workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def events(source: str) -> str:
    return source.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]


def event(source: str, name: str) -> str:
    """Read a top-level event mapping without loading PyYAML."""
    section = events(source)
    match = re.search(r"(?m)^  " + re.escape(name)
                      + r":(?:[^\n]*)\n(?P<body>(?:^(?!  [a-z_]+:)[^\n]*\n)*)",
                      section)
    if match is None:
        return ""
    return match.group("body")


def group(source: str) -> str:
    match = re.search(r"(?m)^concurrency:\n  group: (.+)\n  cancel-in-progress: (.+)\n",
                      source)
    if match is None:
        raise AssertionError("Missing explicit concurrency contract")
    if match.group(2) != "false":
        raise AssertionError("Active checks must finish, not be cancelled")
    return match.group(1)


class BurstCiWorkflowTests(unittest.TestCase):
    def test_every_expensive_workflow_keeps_one_group_per_ref(self):
        seen = set()
        for filename in BURST:
            with self.subTest(workflow=filename):
                match = re.search(r"(?m)^concurrency:\n  group: (.+)\n  cancel-in-progress: (.+)\n",
                                  workflow(filename))
                self.assertIsNotNone(match, "Missing explicit concurrency contract")
                value, cancel = match.group(1), match.group(2)
                self.assertIn("github.ref", value)
                if filename == "package.yml":
                    # #978/#981/#5704: retain the exact SHA and give each
                    # Windows-only run its own group so a pending MSI + Wine
                    # build cannot be replaced by a duplicate request.
                    self.assertRegex(
                        value,
                        r"\$\{\{ inputs\.qualification && format\('qualify-\{0\}', github\.run_id\) \|\| "
                        r"inputs\.windows_only && format\('windows-\{0\}-\{1\}', github\.sha, github\.run_id\) \|\| "
                        r"'standalone' \}\}$",
                    )
                else:
                    self.assertNotIn("github.sha", value)
                self.assertNotIn(value, seen, "different workflows must not cancel each other")
                seen.add(value)
                # Only the cheap, risk-scoped portal check may drop a superseded run;
                # full verification, scans and packaging always finish.
                if filename == "package.yml":
                    # #5704: only a superseded standalone push may be cancelled.
                    self.assertEqual(
                        cancel,
                        "${{ github.event_name == 'push' && github.ref == 'refs/heads/develop' "
                        "&& !inputs.qualification "
                        "&& !inputs.windows_only }}")
                else:
                    self.assertEqual(cancel, "true" if filename == "portal-security.yml" else "false")

    def test_portable_and_security_workflows_keep_their_branch_triggers(self):
        for filename in ("verify.yml", "codeql.yml"):
            with self.subTest(workflow=filename):
                self.assertEqual(event(workflow(filename), "pull_request"), "")
                self.assertNotIn("branches:", event(workflow(filename), "push"))
        portal = workflow("portal-security.yml")
        self.assertIn("branches: [develop]", event(portal, "push"))
        self.assertIn("branches: [develop]", event(portal, "pull_request"))
        self.assertNotIn("branches: [main", portal)

    def test_package_workflow_is_path_scoped_and_tag_builds_reuse_it(self):
        package = workflow("package.yml")
        push = event(package, "push")
        self.assertIn("branches: [develop]", push)
        self.assertIn("paths:", push)
        for path in (".github/workflows/package.yml", "packaging/**",
                     "scripts/build_windows_msi.py", "scripts/ci/smoke_windows_msi.py"):
            self.assertIn(f"'{path}'", push)
        self.assertEqual(event(package, "pull_request"), "")
        release = workflow("package-release.yml")
        self.assertIn("tags: ['v*']", event(release, "push"))
        self.assertIn("uses: ./.github/workflows/package.yml", release)

    def test_verify_is_manual_codeql_is_weekly_and_package_is_explicit_or_scoped(self):
        verify = events(workflow("verify.yml"))
        self.assertEqual(re.findall(r"(?m)^  ([a-z_]+):", verify),
                         ["workflow_dispatch", "workflow_call"])
        codeql = workflow("codeql.yml")
        self.assertIn("workflow_dispatch:", events(codeql))
        self.assertIn("cron:", event(codeql, "schedule"))
        self.assertEqual(event(codeql, "push"), "")
        package = workflow("package.yml")
        self.assertIn("workflow_dispatch:", events(package))
        self.assertIn("workflow_call:", events(package))
        self.assertIn("branches: [develop]", event(package, "push"))
        self.assertIn("tags: ['v*']", event(workflow("package-release.yml"), "push"))

    def test_portal_security_push_filter_is_risk_scoped_and_matches_nothing_cosmetic(self):
        push = event(workflow("portal-security.yml"), "push")
        paths = re.findall(r"(?m)^      - ('[^']+')$", push)
        self.assertGreater(len(paths), 5)
        for name in ("'src/portal.py'", "'src/portal_commands.py'", "'src/portal_uploads.py'"):
            self.assertIn(name, paths)
        # The weak-test and ruff baselines are CI contract inputs (#5833, #7776), not cosmetic prose.
        contract = {"'docs/weak-test-baseline.json'", "'docs/ruff-baseline.json'"}
        cosmetic = [p for p in paths if p.startswith(("'docs/", "'README")) and p not in contract]
        self.assertFalse(cosmetic)

    def test_scope_never_reads_main_as_a_development_baseline(self):
        source = workflow("verify.yml")
        scope = source.split("  scope:\n", 1)[1].split("  syntax:\n", 1)[0]
        self.assertIn('test_scope.py --base "$BASE" --head "$GITHUB_SHA"', scope)
        self.assertNotIn("git fetch origin main", scope)
        self.assertNotIn("rev-parse origin/main", scope)

    def test_verify_cannot_promote_or_publish_main(self):
        source = workflow("verify.yml")
        self.assertNotIn("promote-release", source)
        self.assertNotIn("--match-head-commit", source)
        self.assertIn("contents: read", source.split("\njobs:", 1)[0])


class PackageSupersessionTests(unittest.TestCase):
    def test_standalone_push_cancels_but_qualification_and_windows_only_never_do(self):
        text = workflow("package.yml")
        match = re.search(r"(?m)^  cancel-in-progress: (.+)$", text)
        self.assertIsNotNone(match)
        expr = match.group(1)
        # Evaluate the four-condition expression for each run kind.
        def cancels(event_name, ref, qualification, windows_only):
            self.assertEqual(
                expr, "${{ github.event_name == 'push' && github.ref == 'refs/heads/develop' "
                "&& !inputs.qualification "
                "&& !inputs.windows_only }}")
            return (event_name == "push" and ref == "refs/heads/develop"
                    and not qualification and not windows_only)
        self.assertTrue(cancels("push", "refs/heads/develop", False, False))
        self.assertFalse(cancels("push", "refs/heads/develop", True, False))
        self.assertFalse(cancels("push", "refs/heads/develop", False, True))
        self.assertFalse(cancels("workflow_dispatch", "refs/heads/develop", False, False))
        self.assertFalse(cancels("push", "refs/tags/v2.8.0", False, False))

    def test_linux_and_macos_package_jobs_restore_the_pip_cache(self):
        text = workflow("package.yml")
        self.assertIn("path: ~/.cache/pip", text)
        self.assertIn("path: ~/Library/Caches/pip", text)
        self.assertIn("hashFiles('pyproject.toml')", text)


if __name__ == "__main__":
    unittest.main()
