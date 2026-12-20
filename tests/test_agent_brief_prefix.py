"""Deterministic, cache-friendly agent briefs (#854)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

ISSUE_A = {"title": "Queue cleanup",
           "body": "Edit src/cast_queue.py.\nAcceptance: rows move without prompts."}
ISSUE_B = {"title": "Portal retry",
           "body": "Fix src/cast_portal_host.py.\nAcceptance: bounded retry windows."}


def _packet(number, issue, comments=()):
    return agent.issue_context_packet(number, issue, list(comments), "a" * 40)


def _split(packet):
    prefix, marker, suffix = packet.partition(agent.BRIEF_VOLATILE_MARKER)
    assert marker, "volatile marker missing from brief"
    assert suffix, "issue-specific suffix missing from brief"
    return prefix, suffix


def test_policy_prefix_is_byte_identical_for_unrelated_issues():
    prefix_a, _ = _split(_packet(101, ISSUE_A))
    prefix_b, _ = _split(_packet(202, ISSUE_B))
    assert prefix_a == prefix_b == agent.brief_policy()
    hexdigest = lambda text: hashlib.sha256(text.encode("utf-8")).hexdigest()  # noqa: E731
    assert hexdigest(prefix_a) == hexdigest(prefix_b)
    for required in ("never pushed directly", "never bypass", "owner-only",
                     "never launch the real GUI", "ponytail", "caveman",
                     "client-controlled"):
        assert required in prefix_a


def test_policy_change_invalidates_the_prefix(monkeypatch):
    prefix_a, _ = _split(_packet(101, ISSUE_A))
    monkeypatch.setattr(agent, "BRIEF_POLICY_VERSION", agent.BRIEF_POLICY_VERSION + 1)
    prefix_b, _ = _split(_packet(101, ISSUE_A))
    assert prefix_a != prefix_b
    assert f"version {agent.BRIEF_POLICY_VERSION}" in prefix_b


def test_suffix_is_task_specific_and_keeps_acceptance_and_handovers():
    prefix, suffix_a = _split(_packet(101, ISSUE_A))
    _, suffix_b = _split(_packet(202, ISSUE_B))
    assert suffix_a != suffix_b
    assert "Acceptance: rows move without prompts." in suffix_a
    assert "src/cast_queue.py" in suffix_a
    assert "issues/101" in suffix_a and "issues/202" in suffix_b
    assert "Acceptance: bounded retry windows." in suffix_b
    assert "src/cast_portal_host.py" in suffix_b
    handover = [{"id": 7, "created_at": "2026-01-01T00:00:00Z",
                 "body": "Progress: slice done.\nHandover: run focused tests"}]
    packet = _packet(101, ISSUE_A, handover)
    assert "Handover: run focused tests" in packet


def test_repeated_runs_are_byte_identical():
    comments = [{"id": 2, "created_at": "2026-01-01T00:01:00Z", "body": "Progress: second"},
                {"id": 1, "created_at": "2026-01-01T00:00:00Z", "body": "Progress: first"}]
    assert _packet(101, ISSUE_A, comments) == _packet(101, ISSUE_A, comments)


def test_routes_exactly_one_topic_with_retrieval_commands(monkeypatch):
    import agent_context
    monkeypatch.setattr(agent_context, "route",
                        lambda _words: ["architecture", "workflow", "testing"])
    line = agent.brief_topic_line(["x"])
    assert "read architecture (docs/agents/architecture.md)" in line
    assert "read workflow" not in line and "read testing" not in line
    assert "Additional topics available: workflow, testing" in line
    assert "python3 scripts/agent_context.py list" in line
    assert "source ranges and direct callers" in line


def test_missing_route_yields_a_bounded_fallback(monkeypatch):
    import agent_context
    monkeypatch.setattr(agent_context, "route", lambda _words: [])
    line = agent.brief_topic_line(["x"])
    assert "no confident match" in line
    assert "docs/agents/README.md" in line
    assert "python3 scripts/agent_context.py list" in line
    assert len(line) < 400


def test_brief_records_policy_and_issue_bytes_separately():
    prefix, tail = _split(_packet(101, ISSUE_A))
    body = tail[:tail.rindex("\nBrief sizes: ")]
    assert f"policy={len(prefix.encode('utf-8'))} bytes" in tail
    assert f"issue={len(body.encode('utf-8'))} bytes" in tail
    assert "bytes, not tokens" in tail
    assert len(prefix.encode("utf-8")) < 2000  # no blind padding to cache thresholds


def test_default_skills_are_automatic_and_preserve_evidence():
    prefix, _ = _split(_packet(101, ISSUE_A))
    for required in ("automatic; no invocation needed", "plan, implement and review",
                     "progress, review and handover", "normal prose for risky actions",
                     "correctness, safety, tests or evidence"):
        assert required in prefix
    root = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text("utf-8")
    # Root AGENTS.md was deliberately condensed (#3674): the default skills stay
    # referenced and the evidence-over-brevity rule must remain.
    assert "Ponytail" in root and "Caveman" in root
    assert "Correctness, safety and evidence override brevity" in root
    assert len(root) < 3500
