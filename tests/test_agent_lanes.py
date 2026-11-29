"""#858 advisory model-lane routing: deterministic, safety-first, no model calls.

Pure unit tests over the classifier; no network, GUI or model purchase.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def issue(title="t", body="b", labels=(), priority="P1"):
    return {"title": title, "body": body, "labels": list(labels), "priority": priority}


def test_p0_high_risk_escalates():
    lane, why = agent.model_lane(
        issue("[P0] updater rollback and activation trust", labels=["P0"]),
        {"src/update_installed.py"}, )
    assert lane == "high"
    assert any("risk" in r for r in why)


def test_trivial_p0_narrow_regression_test_is_not_low_or_high():
    lane, _ = agent.model_lane(
        issue("[P0] add regression test for queue ids", "Acceptance: one unit test",
              labels=["agent-ready"], priority="P0"),
        {"tests/test_queue_ids.py"})
    assert lane == "standard"  # a narrow slice is not forced high, but P0 is not low


def test_missing_metadata_escalates():
    lane, why = agent.model_lane(issue("unclear", "no scope"), set())
    assert lane == "high"
    assert any("unclear" in r for r in why)


def test_live_lease_blocks():
    lane, why = agent.model_lane(issue("x"), {"src/a.py"}, live_lease=True)
    assert lane == "blocked"
    assert any("live lease" in r for r in why)


def test_open_dependency_blocks():
    lane, why = agent.model_lane(issue("x"), {"src/a.py"}, blocked=(581,))
    assert lane == "blocked"
    assert "#581" in why[0]


def test_multi_module_change_escalates():
    lane, why = agent.model_lane(issue("x"), {"src/a.py", "src/b.py", "src/c.py"})
    assert lane == "high"
    assert any("multi-module" in r for r in why)


def test_repeated_failures_escalate_with_handover():
    lane, why = agent.model_lane(issue("x"), {"src/a.py"}, failures=2)
    assert lane == "high"
    assert any("failed attempts" in r for r in why)


def test_docs_only_is_low():
    lane, why = agent.model_lane(issue("fix typo"), {"docs/agents/workflow.md"})
    assert lane == "low"
    assert why == ["documentation-only change"]


def test_single_low_priority_production_file_is_low():
    lane, _ = agent.model_lane(issue("[P2] small fix", priority="P2"), {"src/portal.py"})
    assert lane == "low"


def test_ordinary_bounded_change_is_standard():
    lane, _ = agent.model_lane(issue("[P1] add feature"), {"src/a.py", "src/b.py"})
    assert lane == "standard"


def test_cost_never_overrides_safety():
    # A risky P0 stays high even when labelled agent-ready and cheaply scoped.
    lane, _ = agent.model_lane(
        issue("[P0] receiver ownership under concurrent lifecycle",
              labels=["agent-ready"], priority="P0"),
        {"src/cast_session.py"})
    assert lane == "high"


def test_lane_line_is_concise_and_names_the_lane():
    text = agent.lane_line(issue("[P2] docs"), {"docs/x.md"})
    assert text.startswith("lane: low")
    assert len(text) < 200
