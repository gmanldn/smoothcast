"""Agent-context routing is bounded, deterministic and completely headless."""
from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_agent_context", ROOT / "scripts" / "agent_context.py"
)
router = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(router)


def _build_identity_problems(text):
    """Pure Ring1 equivalent of the retained version-integrity assertion."""
    problems = [name for name in ("src/version.py", "--version", "Git commit SHA")
                if name not in text]
    if re.search(r"(?im)\bCurrent:\s*[`v]*\d+\.\d+\.\d+", text):
        problems.append("duplicated current release")
    return problems


def _skill_policy_problems(text):
    """Required first-read policy, independent of the agent brief renderer."""
    return [term for term in ("Ponytail", "Caveman",
                              "Correctness, safety and evidence override brevity")
            if term not in text]


# Independent first-read anchors from the retained token-efficiency, backlog,
# quality-gates, ticket-efficiency, version, brief and CI2 declaration suites.
# Keep this pure: the full suites still verify their other obligations.
_ROOT_POLICY_ANCHORS = (
    "docs/agents/README.md",
    "docs/agents/workflow.md",
    "docs/agents/testing.md",
    "docs/agents/architecture.md",
    "docs/agents/efficiency.md",
    "docs/AGENT_REFERENCE.md",
    "docs/ISSUES.md",
    "GitHub Issues",
    ".kilo/skills/caveman/SKILL.md",
    ".kilo/skills/ponytail/SKILL.md",
    "src/version.py",
    "python3 -m pytest -q tests",
    "scripts/test_gui_isolated.py",
    "Never launch the real GUI",
    "Only `develop` receives agent changes",
    "`main` is owner-controlled",
    "auto-promote, tag or publish main",
    "force-push",
    "private detached worktree",
    "stable unique slot",
    "agent.py start",
    "agent.py ship",
    "agent.py finish",
    "scripts/ticket_digest.py",
    "CANONICAL_TEST_SYSTEM.md",
    "Ring1",
    "Ring2",
    "Ring3",
    "earliest feasible regression",
    "retain higher-ring tests",
    "Only passed runner snapshots certify candidates",
    "Legacy latch, `test` and hosted CI are evidence only",
    "Correctness, safety and evidence override brevity",
    "Git commit SHA",
    "--version",
)


def _root_policy_problems(text):
    problems = [term for term in _ROOT_POLICY_ANCHORS if term not in text]
    if len(text) >= 3500:
        problems.append("root guide exceeds context budget")
    if ("Only `develop` receives agent changes" in text and "## Product and quality" in text
            and text.index("Only `develop` receives agent changes") >= text.index("## Product and quality")):
        problems.append("development authority must precede product guidance")
    return problems


class AgentContextTests(unittest.TestCase):
    def test_release_convergence_policy_matrix(self):
        with mock.patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import agent_dispatch
        cases = (
            ({"P0", "release-2.8.0", "CI_BLOCKED"}, (400, "2.8 qualification blocker")),
            ({"P0", "2.8-must-ship", "CI_BLOCKED"}, (400, "2.8 qualification blocker")),
            ({"P0", "release-2.8.0", "regression"}, (200, "2.8 release-critical defect")),
            ({"P0", "release-2.8.0", "bug"}, (200, "2.8 release-critical defect")),
            ({"P0", "release-2.8.0", "release-blocker"}, (200, "2.8 release-critical defect")),
            ({"P0", "release-2.8.0", "CI2", "enhancement"}, (0, "")),
            ({"P0", "release-2.9.0", "CI_BLOCKED"}, (0, "")),
            ({"P1", "release-2.8.0", "CI_BLOCKED"}, (0, "")),
            ({"P0", "CI_BLOCKED"}, (0, "")),
            (set(), (0, "")),
        )
        for labels, expected in cases:
            with self.subTest(labels=labels):
                self.assertEqual(agent_dispatch.convergence_bonus(labels), expected)


    def test_first_read_policy_category_survives_compression(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(_root_policy_problems(root), [])

    def test_first_read_policy_guard_rejects_each_missing_anchor(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for term in _ROOT_POLICY_ANCHORS:
            with self.subTest(term=term):
                self.assertIn(term, _root_policy_problems(root.replace(term, "")))
        self.assertIn("root guide exceeds context budget",
                      _root_policy_problems(root + " " * 3500))
        anchor = "Only `develop` receives agent changes"
        moved = root.replace(anchor, "") + "\n" + anchor
        self.assertIn("development authority must precede product guidance",
                      _root_policy_problems(moved))


    def test_root_preserves_skill_evidence_priority(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(_skill_policy_problems(root), [])

    def test_skill_policy_guard_detects_loss_during_compression(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for term in ("Ponytail", "Caveman", "Correctness, safety and evidence override brevity"):
            with self.subTest(term=term):
                self.assertEqual(_skill_policy_problems(root.replace(term, "")), [term])
        self.assertEqual(_skill_policy_problems(root.replace(
            "Correctness, safety and evidence override brevity", "Safety/evidence first")),
            ["Correctness, safety and evidence override brevity"])


    def test_agent_guide_build_identity_is_canonical(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(_build_identity_problems(root), [])

    def test_build_identity_guard_rejects_missing_authority_and_pinned_release(self):
        valid = "src/version.py; smoothcast --version; Git commit SHA"
        self.assertEqual(_build_identity_problems(valid), [])
        for term in ("src/version.py", "--version", "Git commit SHA"):
            with self.subTest(term=term):
                self.assertEqual(_build_identity_problems(valid.replace(term, "")), [term])
        for suffix in ("Current: v2.8.0", "CURRENT: `2.8.0`"):
            with self.subTest(suffix=suffix):
                self.assertEqual(_build_identity_problems(valid + "\n" + suffix),
                                 ["duplicated current release"])

    def test_routes_common_tasks_to_relevant_first_guide(self):
        cases = [
            (["P0", "issue", "worktree", "PR"], "workflow"),
            (["pytest", "CI", "focus", "Xvfb"], "testing"),
            (["src/cast_av.py", "subtitles"], "architecture"),
            (["src/streamer.py", "ffmpeg"], "architecture"),
            (["Caveman", "token", "cost"], "efficiency"),
        ]
        for words, expected in cases:
            with self.subTest(words=words):
                self.assertEqual(router.route(words)[0], expected)

    def test_unmatched_tasks_get_navigation_not_full_archive(self):
        self.assertEqual(router.route([]), [])
        self.assertEqual(router.route(["unknownwordxyz"]), [])
        hint = router.route_hint(["unknownwordxyz"])
        self.assertIn("docs/agents/README.md", hint)
        self.assertNotIn("docs/AGENT_REFERENCE.md", hint)

    def test_routes_are_short_and_do_not_load_source(self):
        with mock.patch.object(Path, "read_text",
                               side_effect=AssertionError("route read a file")):
            output = router.route_hint(["src/cast_queue.py", "DLNA"])
        self.assertIn("docs/agents/architecture.md", output)
        self.assertLess(len(output), router.MAX_HINT_CHARS)

    def test_list_and_read_are_bounded_and_use_only_known_topics(self):
        names = router.list_topics()
        self.assertLess(len(names), router.MAX_HINT_CHARS)
        for name in router.TOPICS:
            with self.subTest(name=name):
                path = router.guide(name)
                self.assertEqual(path.parent, ROOT / "docs" / "agents")
                self.assertTrue(path.is_file())
                self.assertLessEqual(len(path.read_text("utf-8")),
                                     router.MAX_READ_CHARS)
        with self.assertRaises(ValueError):
            router.guide("../AGENT_REFERENCE")

    def test_cli_uses_no_gui_and_never_truncates_oversized_guides(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(router.main(["route", "audio", "subtitles"]), 0)
        self.assertIn("architecture.md", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        with mock.patch.object(Path, "read_text", return_value="x" * (router.MAX_READ_CHARS + 500)):
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(router.main(["read", "testing"]), 2)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("refusing lossy truncation", stderr.getvalue())

    def test_path_routes_show_guarding_safety_invariants(self):
        hint = router.route_hint(["src/stream_watchdog.py", "stalled"])
        self.assertIn("INV-002", hint)
        self.assertIn("docs/INVARIANTS.md", hint)
        other = router.route_hint(["src/direct_probe.py"])
        self.assertIn("INV-003", other)
        self.assertNotIn("INV-001", other)

    def test_preview_is_not_misread_as_pr_and_named_docs_win(self):
        self.assertEqual(router.route(["preview"])[0], "architecture")
        self.assertNotIn("workflow", router.route(["preview", "player"]))
        self.assertNotIn("workflow", router.route(["improve"]))
        self.assertEqual(router.route(["PR"])[0], "workflow")
        self.assertEqual(router.route(["subtitles"])[0], "architecture")
        self.assertEqual(router.route(["docs/agents/workflow.md"])[0], "workflow")
        self.assertEqual(router.route(["docs/agents/efficiency.md"])[0], "efficiency")

    def test_root_points_to_the_claim_aware_workflow_without_large_context(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("scripts/agent.py start", root)
        self.assertIn("docs/agents/efficiency.md", root)
        for relative, _ in router.SKILLS.values():
            self.assertIn(relative, root)
        self.assertLess(len(root), 3500)

    def test_bundled_token_skills_are_static_bounded_files(self):
        self.assertEqual(set(router.SKILLS), {"caveman", "ponytail"})
        for name, (relative, purpose) in router.SKILLS.items():
            with self.subTest(name=name):
                path = ROOT / relative
                self.assertTrue(path.is_file(), path)
                text = path.read_text(encoding="utf-8")
                self.assertLess(len(text), 4000)
                self.assertIn(f"name: {name}", text)
                self.assertIn("../../../docs/agents/efficiency.md", text)
                self.assertIn("bundled", text.lower())
                self.assertTrue(purpose)

    def test_efficiency_route_names_bundled_skill_paths(self):
        hint = router.route_hint(["caveman", "token"])
        self.assertLess(len(hint), router.MAX_HINT_CHARS)
        for relative, _ in router.SKILLS.values():
            self.assertIn(relative, hint)

    def test_symbols_cli_preserves_renderer_byte_budget(self):
        rendered = "x" * 199 + "\n"
        stdout = io.StringIO()
        with mock.patch.object(router, "symbols_report", return_value=rendered):
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(router.main(["symbols", "queue", "--max-bytes", "200"]), 0)
        self.assertEqual(stdout.getvalue(), rendered)
        self.assertEqual(len(stdout.getvalue().encode("utf-8")), 200)

    def test_skills_command_lists_the_bundle_without_reading_it(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(Path, "read_text",
                               side_effect=AssertionError("skills read a file")):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(router.main(["skills"]), 0)
        self.assertEqual(stderr.getvalue(), "")
        output = stdout.getvalue()
        self.assertLess(len(output), router.MAX_HINT_CHARS)
        for relative, _ in router.SKILLS.values():
            self.assertIn(relative, output)

    def test_workflow_stays_readable_while_release_details_remain_available(self):
        guide = (ROOT / "docs/agents/workflow.md").read_text(encoding="utf-8")
        detail = (ROOT / "docs/RELEASE_FLOW.md").read_text(encoding="utf-8")
        self.assertLess(len(guide), router.MAX_READ_CHARS - 100)
        self.assertIn("../COORDINATION.md", guide)   # claim and handover protocol
        self.assertIn("promote_release.py", detail)  # historical helper stays documented
        self.assertIn("owner", detail)               # and main stays an owner-only action
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(router.main(["read", "workflow"]), 0)
        self.assertIn("Main — manual owner action only", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_new_agents_receive_the_ci2_authority_before_legacy_release_notes(self):
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        handbook = (ROOT / "docs/agents/README.md").read_text(encoding="utf-8")
        workflow = (ROOT / "docs/agents/workflow.md").read_text(encoding="utf-8")
        canonical = (ROOT / "docs/CANONICAL_TEST_SYSTEM.md").read_text(encoding="utf-8")
        release = (ROOT / "docs/RELEASE_FLOW.md").read_text(encoding="utf-8")
        self.assertLess(root.index("CI2 — mandatory first read"), root.index("## Transport"))
        for document in (root, handbook, workflow, release):
            self.assertIn("CANONICAL_TEST_SYSTEM.md", document)
            self.assertIn("CI2", document)
        for ring in ("Ring1", "Ring2", "Ring3"):
            self.assertIn(ring, root)
            self.assertIn(ring, canonical)
        self.assertIn("Only passed runner snapshots certify candidates", root)
        self.assertIn("Legacy latch, `test` and hosted CI are evidence only", root)
        self.assertIn("Owner-authorised runner `promote.py`", canonical)
        self.assertIn("not agent instructions or release authority", release)
        self.assertNotIn("review the qualified test candidate", release)
        self.assertIn("Preserve all tests", canonical)

    def test_ci2_failure_isolation_and_exhaustive_release_contract(self):
        canonical = (ROOT / "docs/CANONICAL_TEST_SYSTEM.md").read_text(encoding="utf-8")
        root = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

        def problems(guide, onboarding):
            required = (
                "confirmed failure blocks qualification, not independent testing",
                "Independent tests continue",
                "no runnable tests remain and failures are unresolved",
                "Carried passes cannot authorise a MINOR release",
                "Exhaustive execution on the exact final head",
                "with no carried passes is mandatory",
            )
            missing = [term for term in required if term not in guide]
            if "continue independent tests" not in onboarding.lower():
                missing.append("onboarding failure isolation")
            if "first failure **pauses" in guide or "Pause failing snapshots only" in onboarding:
                missing.append("obsolete global pause")
            return missing

        self.assertEqual(problems(canonical, root), [])
        self.assertIn("obsolete global pause", problems(
            canonical + "\nThe first failure **pauses", root))
        self.assertIn("Carried passes cannot authorise a MINOR release", problems(
            canonical.replace("Carried passes cannot authorise a MINOR release",
                              "Carried passes authorise a MINOR release"), root))
        self.assertIn("with no carried passes is mandatory", problems(
            canonical.replace("with no carried passes is mandatory", ""), root))
        self.assertIn("onboarding failure isolation", problems(
            canonical, root.replace("Continue independent tests", "")))

    def test_module_import_avoids_network_child_process_and_ui_modules(self):
        code = r'''
import builtins
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd() / "scripts"))
forbidden = {"gi", "requests", "subprocess", "socket"}
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name.split(".", 1)[0] in forbidden:
        raise AssertionError(f"forbidden import: {name}")
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
import agent_context
'''
        subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT,
                       check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
