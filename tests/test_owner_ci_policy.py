"""Guard the owner's instant-develop / manual-main / lazy-CI policy.

No GitHub access, network, GTK, packages or subprocesses needed.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


def workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def triggers(text: str) -> str:
    """Top-level YAML on section, excluding comments and job-specific blocks."""
    match = re.search(r"(?m)^on:\n(.*?)(?=^[^\s#][^:]*:|\Z)", text, re.S | re.M)
    assert match, "workflow has no top-level event configuration"
    return match.group(1)


class OwnerCIPolicyTests(unittest.TestCase):
    def test_verify_only_runs_on_explicit_request(self):
        text = triggers(workflow("verify.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertNotIn("  push:", text)
        self.assertNotIn("  pull_request:", text)
        self.assertNotIn("  schedule:", text)

    def test_develop_regression_gate_is_exact_sha_and_all_platforms(self):
        text = workflow("develop-regressions.yml")
        self.assertIn("    branches: [develop]", triggers(text))
        self.assertIn("ref: ${{ github.sha }}", text)
        self.assertIn("group: smoothcast-develop-regression-${{ github.ref }}", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertIn("os: [ubuntu-24.04, macos-15, windows-2025]", text)
        self.assertIn("fail-fast: false", text)
        self.assertIn("python -m pytest -q tests", text)
        self.assertIn("--junitxml=regression-results.xml", text)
        self.assertIn("version.RUNNING_COMMIT_DATE==date", text)
        self.assertIn("version.RUNNING_REVISION==sha", text)
        self.assertIn("check_version_history.py", text)
        self.assertNotIn("group: smoothcast-develop-regression-${{ github.sha }}", text)
        self.assertIn("git merge-base --is-ancestor \"$anchor\" \"$candidate\"", text)
        self.assertIn("git merge-base --is-ancestor \"$checked\" \"$candidate\"", text)
        self.assertIn("git merge-base --is-ancestor \"$candidate\" \"$GITHUB_SHA\"", text)
        self.assertIn('checked="$anchor"', text)
        self.assertIn('test "$WINDOWS_ARTIFACT" = success', text)
        self.assertIn("if: always()", text)
        self.assertIn('test "$PORTABLE" = success', text)
        self.assertIn("needs: [classify, portable, selfhosted, windows-artifact]", text)
        # Owner policy (29 Nov 2026): only MINOR/MAJOR bumps run the full gate;
        # PATCH-class pushes qualify instantly, and a failed classifier fails closed.
        self.assertIn("scripts/ci/release_class.py", text)
        self.assertIn("needs.classify.outputs.class == 'minor_major'", text)
        self.assertIn("PATCH-class push", text)
        self.assertIn('test "$CLASSIFY" = success', text)
        self.assertIn("contents: read", text)
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("promote_release.py", text)

    def test_selfhosted_gtk_lane_is_private_and_fails_closed(self):
        text = workflow("develop-regressions.yml")
        lane = text.split("\n  selfhosted:\n", 1)[1].split("\n  verdict:\n", 1)[0]
        # The owner's private runner serves a public repository: never on a pull request.
        self.assertIn("github.repository == 'gmanldn/smoothcast'", lane)
        self.assertIn("github.event_name != 'pull_request'", lane)
        self.assertIn("github.event_name != 'pull_request_target'", lane)
        self.assertIn("runs-on: [self-hosted, linux, x64, smoothcast-public-isolated]", lane)
        # GTK coverage is proven, not assumed, and a real failure can never be excused.
        self.assertIn("from gi.repository import Gtk, Adw", lane)
        self.assertIn("--system-site-packages", lane)
        verdict = text.split("\n  verdict:\n", 1)[1]
        self.assertIn('case "$SELFHOSTED" in', verdict)
        self.assertIn("success)", verdict)
        self.assertIn("skipped)", verdict)
        self.assertNotIn("continue-on-error", text)

    def test_regression_workflow_profiles_tests_and_limits_private_runner_load(self):
        text = workflow("develop-regressions.yml")
        hosted, private = text.split("\n  selfhosted:\n", 1)
        lane = private.split("\n  verdict:\n", 1)[0]
        self.assertIn("persist-credentials: false", hosted)
        self.assertIn("persist-credentials: false", lane)
        self.assertNotIn("smoothcast-ci]", lane)
        self.assertIn("cache: pip", hosted)
        self.assertIn("cache-dependency-path: pyproject.toml", hosted)
        self.assertIn("--durations=25 -n auto", hosted)
        self.assertIn("github.ref == 'refs/heads/develop'", lane)
        self.assertIn("nice -n 15 python -m pytest", lane)
        self.assertIn("--durations=25 -n 2", lane)
        self.assertNotIn("-n auto", lane)

    def test_portable_regression_lane_uses_actions_python_without_gtk(self):
        text = workflow("develop-regressions.yml")
        portable = text.split("\n  portable:\n", 1)[1].split("\n  selfhosted:\n", 1)[0]
        python_setup = portable.split("actions/setup-python@", 1)[1].split("      - ", 1)[0]
        self.assertNotIn("if:", python_setup)
        self.assertIn("python-version: '3.13'", python_setup)
        self.assertNotIn("install_gtk_import_deps.py", portable)
        self.assertNotIn("--system-site-packages", portable)

    def test_fast_public_checks_cache_dependencies_and_ignore_prose_only(self):
        portal = workflow("portal-security.yml")
        agent = workflow("agent-control-plane.yml")
        for text in (portal, agent):
            self.assertIn("cache: pip", text)
            self.assertIn("persist-credentials: false", text)
        self.assertIn("paths-ignore:", triggers(portal))
        self.assertIn("'**/*.md'", triggers(portal))
        self.assertIn("'pyproject.toml'", triggers(portal))

    def test_coordinator_ci_ignores_prose_but_covers_closure_evidence(self):
        source = workflow("agent-control-plane.yml")
        events = triggers(source)
        for prose in ("AGENTS.md", "docs/COORDINATION.md", "docs/ISSUES.md",
                      "docs/agents/workflow.md", "docs/agents/testing.md"):
            self.assertNotIn(prose, events)
        for path in ("scripts/agent.py", "scripts/agent_network.py",
                     "scripts/ticket_digest.py", "scripts/ci/closure_evidence.py",
                     "tests/test_closure_evidence.py"):
            self.assertIn(path, events)
        suite = source.split("- name: Regression tests", 1)[1]
        self.assertIn("tests/test_closure_evidence.py", suite)
        self.assertIn("tests/test_agent_lifecycle.py", suite)

    def test_manual_patch_verify_covers_canonical_launcher_and_windows_setup(self):
        text = workflow("verify.yml")
        self.assertIn("python -m py_compile sc.py smoothcast", text)
        self.assertIn("ruff check src scripts setup tests sc.py smoothcast setup.py", text)
        setup = text.split("\n  setup-contract:\n", 1)[1].split("\n  installed-artifact:", 1)[0]
        self.assertNotIn("needs.scope.outputs.lane", setup)
        self.assertIn("windows-2025", setup)
        self.assertIn("test_setup_bootstrap.py", setup)
        self.assertIn("test_portable_install_routing.py", setup)
        self.assertIn("test_block_gui_launch.py", setup)
        self.assertIn("test_checkout_refresh.py", setup)

    def test_native_packages_build_only_for_packaging_changes_on_develop(self):
        text = triggers(workflow("package.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertIn("  push:", text)
        self.assertNotIn("  pull_request:", text)
        self.assertIn("  workflow_call:", text)
        self.assertIn("branches: [develop]", text)
        self.assertIn("paths:", text)
        release = triggers(workflow("package-release.yml"))
        self.assertIn("    tags: ['v*']", release)

    def test_weekly_codeql_is_not_per_commit(self):
        text = triggers(workflow("codeql.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertIn("  schedule:", text)
        self.assertNotIn("  push:", text)
        self.assertNotIn("  pull_request:", text)

    def test_portal_runs_only_for_safety_risks_and_full_gtk_is_deferred(self):
        text = workflow("portal-security.yml")
        events = triggers(text)
        self.assertIn("  workflow_dispatch:", events)
        self.assertIn("  pull_request:", events)
        self.assertIn("  push:", events)
        for path in ("src/portal.py", "src/portal_room.py",
                     "src/portal_commands.py", "src/portal_uploads.py"):
            self.assertIn(f"      - '{path}'", events)
        self.assertNotIn("src/design_tokens.py", events)
        self.assertRegex(text, r"(?m)^    if: github.event_name != 'push'$")
        self.assertIn("  cancel-in-progress: true", text)

    def test_deferred_checks_batch_develop_without_writing_main(self):
        text = workflow("deferred-health.yml")
        events = triggers(text)
        self.assertIn("  schedule:", events)
        self.assertIn("  workflow_dispatch:", events)
        self.assertNotIn("  push:", events)
        self.assertIn("          ref: develop", text)
        self.assertIn("  contents: read", text)
        self.assertIn("  SMOOTHCAST_TEST_CONTEXT: '1'", text)
        self.assertIn("  cancel-in-progress: true", text)
        self.assertNotIn("gh pr merge", text)
        self.assertNotIn("promote_release.py", text)

    def test_no_scheduled_release_or_automatic_main_sync(self):
        text = triggers(workflow("sync-main.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertNotIn("  push:", text)
        self.assertNotIn("  pull_request:", text)
        verify = workflow("verify.yml")
        self.assertNotIn("gh pr merge", verify)
        self.assertNotIn("gh pr create", verify)
        self.assertNotIn("promote_release.py", verify)


if __name__ == "__main__":
    unittest.main()
