"""The canonical test system declaration stays declared and linked (CI2, #7065/#7073)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/CANONICAL_TEST_SYSTEM.md"
LINKERS = ["AGENTS.md", "docs/RELEASE_FLOW.md", "docs/TESTING.md", "docs/COORDINATION.md",
           "docs/PROMOTION_SHIELD.md", "docs/agents/testing.md"]


def _guard():
    spec = importlib.util.spec_from_file_location("check_release_authority", ROOT / "scripts/ci/check_release_authority.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_declaration_names_every_obligation():
    text = DOC.read_text()
    for needle in ("snapshot", "CI_BLOCKED", "Fast-gate:", "promote.py", "never tag", "candidates/v",
                   "Refs #", "CI2", "release/v"):
        assert needle.lower() in text.lower(), needle


def test_ring1_names_its_bounded_ship_tests_and_deferred_unit_selector():
    text = DOC.read_text(encoding="utf-8")
    assert "scripts/ci/fast_gate.py" in text
    assert "pytest -m unit" in text
    assert "has not met the under-60-second budget" in text


@pytest.mark.parametrize("path", LINKERS)
def test_every_entry_point_links_the_declaration(path):
    assert "CANONICAL_TEST_SYSTEM.md" in (ROOT / path).read_text(), path


def test_agents_md_stays_within_its_context_budget():
    assert len((ROOT / "AGENTS.md").read_text(encoding="utf-8")) < 3500


def test_release_authority_guard_allows_only_release_branch_minor_bumps():
    guard = _guard()
    assert guard.authority_error((2, 7, 10), (2, 7, 11), "sc/issue-7-x") is None
    assert guard.authority_error((2, 7, 10), (2, 8, 0), "release/v2.8.0") is None
    assert guard.authority_error((2, 7, 10), (3, 0, 0), "release/v3.0.0") is None
    for ref in ("sc/issue-7-x", "release/v2.8.0-evil", "xrelease/v2.8.0", "", None):
        assert "promote.py" in guard.authority_error((2, 7, 10), (2, 8, 0), ref)
    assert "release/v3.0.0" in guard.authority_error((2, 7, 10), (3, 0, 0), "release/v2.8.0")
    assert guard.main(["--before", "2.7.1", "--after", "2.8.0", "--head-ref", "sc/x"]) == 1
    assert guard.main(["--before", "2.7.1", "--after", "2.7.2"]) == 0


def test_release_authority_guard_runs_on_develop_pull_requests():
    workflow = (ROOT / ".github/workflows/release-authority.yml").read_text()
    assert "pull_request:" in workflow
    assert "branches: [develop]" in workflow
    assert "scripts/ci/check_release_authority.py" in workflow
    assert '"--base-sha", base, "--head-sha", head, "--head-ref", ref' in workflow
    assert 'guard.write_bytes(git("show", f"{base}:scripts/ci/check_release_authority.py"))' in workflow
    assert 'parents[0] != event or parents[2] != head' in workflow
    assert 'os.environ["HEAD_REPO_ID"] != base_id' in workflow


def test_three_rings_and_regression_obligations_remain_visible():
    text = DOC.read_text(encoding="utf-8")
    for phrase in ("**Ring1**", "**Ring2**", "**Ring3**", "every Ring 2/3 failure",
                   "red-before-green", "never remove, weaken or replace",
                   "fast_gate.EARLY_WARNING_TESTS", "UNVERIFIED"):
        assert phrase in text, phrase
    onboarding = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for phrase in ("Ring1", "Ring2", "Ring3", "earliest feasible regression",
                   "retain higher-ring tests"):
        assert phrase in onboarding, phrase
    guide = (ROOT / "docs/agents/testing.md").read_text(encoding="utf-8")
    assert "Every regression: earliest feasible guard; retain higher-ring tests" in guide
    assert "CANONICAL_TEST_SYSTEM.md" in guide
