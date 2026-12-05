"""Workflow contracts for tiered CI checks (#3891). No network or subprocesses."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import check_agent_context_budget as budget  # noqa: E402


def workflow(name: str) -> str:
    return (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")


def test_budget_caps_match_the_authoritative_limits():
    import re
    ctx = (ROOT / "tests/test_agent_context.py").read_text("utf-8")
    assert "assertLess(len(root), 3500)" in ctx
    assert budget.CAPS["AGENTS.md"] == 3500
    src = (ROOT / "scripts/agent_context.py").read_text("utf-8")
    assert int(re.search(r"MAX_READ_CHARS = (\d+)", src).group(1)) == budget.CAPS["docs/agents/efficiency.md"]


def test_current_context_files_are_within_budget():
    assert budget.check() == []


def test_budget_check_fails_at_or_over_the_cap(tmp_path):
    (tmp_path / "docs/agents").mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("x" * 3500, encoding="utf-8")
    (tmp_path / "docs/agents/efficiency.md").write_text("y" * 8999, encoding="utf-8")
    problems = budget.check(tmp_path)
    assert len(problems) == 1 and problems[0].startswith("AGENTS.md")
    (tmp_path / "docs/agents/efficiency.md").write_text("y" * 9000, encoding="utf-8")
    assert len(budget.check(tmp_path)) == 2


def test_budget_workflow_runs_on_pull_requests_to_develop():
    text = workflow("agent-context-budget.yml")
    assert "pull_request:" in text and "branches: [develop]" in text
    assert "push:" not in text
    assert "scripts/ci/check_agent_context_budget.py" in text
    assert "persist-credentials: false" in text and "contents: read" in text


def test_patch_push_verdict_is_green_and_minor_major_deferral_stays_red():
    verdict = workflow("develop-regressions.yml").split("\n  verdict:\n", 1)[1]
    patch, rest = verdict.split('if [ "$FORCE_FULL" != true ]; then', 1)
    # PATCH-class: summary explains it, then exit 0 before any deferral logic.
    assert 'if [ "$CLASS" != "minor_major" ]; then' in patch
    assert "exit 0" in patch and "exit 1" not in patch
    # Release-class deferral stays red by owner decision (#3891 open question).
    deferral = rest.split("\n          fi", 1)[0]
    assert "MINOR/MAJOR deployment deferred" in deferral and "exit 1" in deferral
    assert "test \"$CLASSIFY\" = success" in patch
