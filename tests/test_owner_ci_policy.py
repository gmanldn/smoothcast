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


def job_has_normal_priority(block: str) -> bool:
    """Inspect a job-level env mapping, never a step-level or nested setting."""
    env = re.search(r"(?m)^    env:[ \t]*\n((?:^ {6,}[^\n]*\n|^[ \t]*\n)*)", block)
    if env is None:
        return False
    values = re.findall(r"(?m)^      SMOOTHCAST_TEST_PRIORITY:[ \t]*([^\n]*)$", env.group(1))
    return values == ["normal"]


class OwnerCIPolicyTests(unittest.TestCase):
    def test_job_priority_ignores_env_order_but_not_scope_or_value(self):
        good = "    env:\n      SC_EVIDENCE_SHA: exact\n      SMOOTHCAST_TEST_PRIORITY: normal\n"
        self.assertTrue(job_has_normal_priority(good))
        self.assertTrue(job_has_normal_priority(
            "    env:\n      SMOOTHCAST_TEST_PRIORITY: normal\n      SC_EVIDENCE_SHA: exact\n"))
        for invalid in (
            "    env:\n      SC_EVIDENCE_SHA: exact\n",
            good.replace("normal", "idle"),
            "    steps:\n      - env:\n          SMOOTHCAST_TEST_PRIORITY: normal\n",
            "    env:\n      OTHER:\n        SMOOTHCAST_TEST_PRIORITY: normal\n",
            good + "      SMOOTHCAST_TEST_PRIORITY: idle\n",
        ):
            with self.subTest(invalid=invalid):
                self.assertFalse(job_has_normal_priority(invalid))

    def test_verify_only_runs_on_explicit_request(self):
        text = triggers(workflow("verify.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertNotIn("  push:", text)
        self.assertNotIn("  pull_request:", text)
        self.assertNotIn("  schedule:", text)

    def test_full_verify_skips_focused_suite_covered_by_full_regressions(self):
        verify = workflow("verify.yml")
        focused = verify.split("\n  focused-contracts:\n", 1)[1].split(
            "\n  mesh-protocol-contract:\n", 1)[0]
        self.assertIn("if: inputs.lane != 'full'", focused)
        qualification = workflow("qualify-test.yml")
        self.assertIn("lane: full", qualification)
        regressions = workflow("develop-regressions.yml")
        self.assertIn('python -m pytest -q tests "${coverage_args[@]}"', regressions)

    def test_develop_regression_gate_is_exact_sha_and_all_platforms(self):
        text = workflow("develop-regressions.yml")
        self.assertNotIn("  push:", triggers(text))
        self.assertIn("  workflow_call:", triggers(text))
        self.assertIn("  workflow_dispatch:", triggers(text))
        self.assertIn("ref: ${{ github.sha }}", text)
        concurrency = re.search(r"(?m)^  group: (.+)$", text)
        self.assertIsNotNone(concurrency)
        self.assertEqual(concurrency.group(1), "smoothcast-develop-regression-${{ github.ref }}")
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
        self.assertIn("windows_only: false\n      qualification: true", text)
        self.assertIn("Native artifact qualification (Linux, macOS, Windows and Wine)", text)
        self.assertIn("if: always()", text)
        self.assertIn('test "$PORTABLE" = success', text)
        self.assertIn("needs: [classify, portable, windows-artifact]", text)
        # Owner policy (29 Nov 2026): only MINOR/MAJOR bumps run the full gate;
        # PATCH-class pushes qualify instantly, and a failed classifier fails closed.
        self.assertIn("scripts/ci/release_class.py", text)
        self.assertIn("needs.classify.outputs.class == 'minor_major'", text)
        self.assertIn("PATCH-class push", text)
        self.assertIn('test "$CLASSIFY" = success', text)
        self.assertIn("contents: read", text)
        # Owner #4754 (widened 11 Dec 2026) makes only the native macOS lane
        # advisory, for every well-formed release. Never soften Linux/Windows.
        exception = ("    continue-on-error: ${{ matrix.os == 'macos-15' && "
                     "needs.classify.outputs.macos_advisory == 'true' }}")
        portable = text.split("\n  portable:\n", 1)[1].split("\n  windows-artifact:\n", 1)[0]
        self.assertIn(exception + "\n", portable)
        self.assertEqual(text.count("continue-on-error"), 1)
        self.assertIn("macos_native_advisory(canonical_version())", text)
        self.assertNotIn("promote_release.py", text)

    def test_full_regressions_use_normal_priority_only_on_hosted_jobs(self):
        for name, job, runner in (
            ("develop-regressions.yml", "portable", "${{ matrix.os }}"),
            ("verify.yml", "portable-tests", "ubuntu-24.04"),
            ("verify.yml", "candidate-native", "${{ matrix.os }}"),
        ):
            with self.subTest(workflow=name):
                content = workflow(name)
                match = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  [\w-]+:\n|\Z)", content)
                self.assertIsNotNone(match)
                block = match.group(1)
                self.assertIn(f"    runs-on: {runner}\n", block)
                self.assertTrue(job_has_normal_priority(block), f"{name}: job-level normal priority missing")
                self.assertNotIn("self-hosted", block)
                self.assertEqual(content.count("SMOOTHCAST_TEST_PRIORITY: normal"),
                                 2 if name == "verify.yml" else 1)
                self.assertIn(" -n logical ", block)
                self.assertIn("--timeout=180", block)
                self.assertIn("--max-worker-restart=8", block)

    def test_no_gtk_lane_remains_in_the_regression_gate(self):
        text = workflow("develop-regressions.yml")
        self.assertNotIn("\n  selfhosted:\n", text)
        self.assertNotIn("SELFHOSTED", text)
        self.assertNotIn("smoothcast-public-isolated", text)
        self.assertNotIn("--system-site-packages", text)
        hosted = text.split("\n  verdict:\n", 1)[0]
        self.assertIn("persist-credentials: false", hosted)
        self.assertIn("cache: pip", hosted)
        self.assertIn("cache-dependency-path: pyproject.toml", hosted)
        self.assertIn("--durations=25 -n logical", hosted)

    def test_portable_regression_lane_uses_actions_python_without_gtk(self):
        text = workflow("develop-regressions.yml")
        portable = text.split("\n  portable:\n", 1)[1].split("\n  windows-artifact:\n", 1)[0]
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

    def test_native_artifact_jobs_require_every_output_and_verify_checksums(self):
        text = workflow("package.yml")
        for job, end, files, checker in (
            ("linux", "macos", ("smoothcast-linux.tar.gz",), "sha256sum -c"),
            ("macos", "windows", ("smoothcast-darwin.tar.gz", "smoothcast-macos.dmg"),
             "shasum -a 256 -c"),
        ):
            with self.subTest(job=job):
                lane = text.split(f"\n  {job}:\n", 1)[1].split(f"\n  {end}:\n", 1)[0]
                for filename in files:
                    self.assertIn(f"test -s dist/{filename}\n", lane)
                    self.assertIn(f"test -s dist/{filename}.sha256\n", lane)
                    self.assertIn(f"{checker} {filename}.sha256", lane)
                    self.assertIn(f"            dist/{filename}\n", lane)
                    self.assertIn(f"            dist/{filename}.sha256\n", lane)
                self.assertIn("if-no-files-found: error", lane)
                self.assertNotIn("continue-on-error", lane)

    def test_weekly_codeql_is_not_per_commit(self):
        text = triggers(workflow("codeql.yml"))
        self.assertIn("  workflow_dispatch:", text)
        self.assertIn("  schedule:", text)
        self.assertNotIn("  push:", text)
        self.assertNotIn("  pull_request:", text)

    def test_portal_runs_only_for_safety_risks_and_has_no_gtk_job(self):
        text = workflow("portal-security.yml")
        events = triggers(text)
        self.assertIn("  workflow_dispatch:", events)
        self.assertIn("  pull_request:", events)
        self.assertIn("  push:", events)
        for path in ("src/portal.py", "src/portal_room.py",
                     "src/portal_commands.py", "src/portal_uploads.py",
                     "tests/test_owner_ci_policy.py"):
            self.assertIn(f"      - '{path}'", events)
        self.assertNotIn("src/design_tokens.py", events)
        self.assertNotIn("gtk-portal-smoke", text)
        self.assertNotIn("Xvfb", text)
        self.assertIn("  cancel-in-progress: true", text)

    def test_portal_named_evidence_comes_from_the_existing_exact_checkout(self):
        import shlex
        try:
            import yaml
        except ModuleNotFoundError:  # the stdlib-only Fast syntax lane; full regressions install PyYAML
            self.skipTest("PyYAML is not installed in the stdlib-only fast lane")

        job = yaml.safe_load(workflow("portal-security.yml"))["jobs"]["portal-security"]
        steps = job["steps"]
        test_step, = [step for step in steps if step.get("id") == "portal_tests"]
        args = shlex.split(test_step["run"])
        self.assertEqual(args[:3], ["python", "-m", "pytest"])
        self.assertIn("--junitxml=portal-results.xml", args)
        self.assertIn("tests/test_ring1_mock_torrent.py", args)
        self.assertIn("tests/test_portal_link_clarity.py", args)
        node, = [step for step in steps if step.get("name") == "Require Node for the acquisition UI contract"]
        self.assertEqual(node["run"], "node --version")
        self.assertLess(steps.index(node), steps.index(test_step))
        events = triggers(workflow("portal-security.yml"))
        self.assertIn("      - 'src/portal_page_js.py'", events)
        self.assertIn("      - 'tests/test_portal_link_clarity.py'", events)
        self.assertEqual(sum("python -m pytest" in step.get("run", "") for step in steps), 1)
        bind, = [step for step in steps if step.get("name") == "Bind portal evidence to the actual tested checkout"]
        upload, = [step for step in steps if step.get("name") == "Preserve named portal test evidence"]
        condition = "always() && (steps.portal_tests.outcome == 'success' || steps.portal_tests.outcome == 'failure')"
        self.assertEqual(bind["if"], condition)
        self.assertEqual(bind["id"], "portal_evidence")
        self.assertEqual(upload["if"], condition + " && steps.portal_evidence.outcome == 'success'")
        self.assertEqual(bind["run"], "python3 scripts/ci/portal_receipt.py")
        clear, = [step for step in steps if step.get("name") == "Clear prior portal receipts"]
        self.assertEqual(shlex.split(clear["run"]), ["rm", "-f", "--", "portal-results.xml",
                                                    "portal-identity.txt", "portal-results.sha256"])
        self.assertLess(steps.index(clear), steps.index(test_step))
        self.assertLess(steps.index(test_step), steps.index(bind))
        self.assertLess(steps.index(bind), steps.index(upload))
        self.assertIn("tests/test_portal_receipt_contract.py", args)
        for path in ("scripts/ci/portal_receipt.py", "scripts/ci/closure_evidence.py",
                     "tests/test_portal_receipt_contract.py"):
            self.assertIn(f"      - '{path}'", events)
        self.assertIn("${{ github.sha }}", upload["with"]["name"])
        self.assertIn("${{ github.run_attempt }}", upload["with"]["name"])
        self.assertEqual(set(upload["with"]["path"].split()),
                         {"portal-results.xml", "portal-identity.txt", "portal-results.sha256"})
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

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


def test_qualification_runs_ubuntu_313_once_and_preserves_coverage():
    verify = workflow("verify.yml")
    assert "fromJSON(inputs.skip_native_suite" in verify
    assert "'[\"3.10\"]'" in verify
    regressions = workflow("develop-regressions.yml")
    assert 'coverage_args=(--cov=src --cov-report=term --cov-fail-under=38)' in regressions
    assert 'python -m coverage report --include="src/settings_catalog.py" --fail-under=97' in regressions
    from scripts.ci.qualify_baseline import STRICT_RELEASE_JOBS
    assert "Verify / Portable regressions (Python 3.13)" not in STRICT_RELEASE_JOBS
    assert "Regressions / Regression suite (ubuntu-24.04)" in STRICT_RELEASE_JOBS


def test_browser_shards_cache_chromium_by_playwright_version_but_install_system_packages_fresh():
    text = workflow("qualify-test.yml")
    assert "importlib.metadata as m; print(m.version(\"playwright\"))" in text
    assert "path: ~/.cache/ms-playwright" in text
    assert "key: playwright-${{ runner.os }}-${{ steps.playwright.outputs.version }}" in text
    # The cache restore sits between the version read and the (always executed) install.
    order = [text.index(marker) for marker in (
        "id: playwright", "path: ~/.cache/ms-playwright",
        "python -m playwright install --with-deps chromium")]
    assert order == sorted(order)


def test_qualification_may_be_dispatched_at_a_pinned_ref_but_never_pushed_from_one():
    """Dispatch at a ref (#6144): plan admits only explicit dispatch (#6461); nothing pushes into it."""
    text = workflow("qualify-test.yml")
    plan = text.split("  plan:\n", 1)[1].split("    runs-on:", 1)[0]
    assert "github.event_name == 'workflow_dispatch'" in plan
    # No push trigger: a run exists solely by explicit owner/manual or release dispatch.
    assert not re.search(r"(?m)^  push:", text)
    # The strict identity check follows the dispatched ref instead of hard-coding develop.
    assert 'run.get("head_branch") != os.environ["GITHUB_REF_NAME"]' in text
    # Promotion still moves test only to the exact qualified SHA.
    assert '--sha "$GITHUB_SHA"' in text
