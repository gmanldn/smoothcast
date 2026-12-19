"""Agent pickup packet stays bounded while retaining completion instructions."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def test_large_issue_pickup_is_one_screen_and_keeps_checklist_and_latest_handover(monkeypatch):
    monkeypatch.setattr(agent, "brief_topic_line",
                        lambda _words: "Topic route (one document): docs/agents/workflow.md")
    body = ("Objective: fix the room.\n" + "Old context.\n" * 5000 +
            "Acceptance: all room commands fenced and civil.\n")
    comments = [
        {"id": 1, "created_at": "2026-01-01T00:00:00Z",
         "body": "Progress: legacy work.\nHandover: old next step"},
        {"id": 2, "created_at": "2026-01-01T00:01:00Z",
         "body": "Progress: modern fix done.\nHandover: check final receiver path"},
    ]
    packet = agent.issue_context_packet(584, {"title": "Scoped work", "body": body},
                                        comments, "a" * 40)
    assert len(packet) < 8600
    assert "Objective: fix the room." in packet
    assert "Acceptance: all room commands fenced" in packet
    assert "Handover: check final receiver path" in packet
    # #584 keeps several recent handovers (oldest to newest) so a successor does
    # not redo finished slices; the newest must come last and the packet stays bounded.
    assert "Handover: old next step" in packet
    assert packet.index("Handover: old next step") < packet.index("Handover: check final receiver path")
    assert "Recent durable handovers (oldest to newest" in packet
    assert "https://github.com/gmanldn/smoothcast/issues/584" in packet
    assert "background abbreviated" in packet


def test_short_issues_are_never_abbreviated(monkeypatch):
    monkeypatch.setattr(agent, "brief_topic_line", lambda _words: "Topic route: read source")
    body = "Implement #512. Files: src/errors.py. Tests: 3 failures."
    packet = agent.issue_context_packet(512, {"title": "Errors", "body": body},
                                        [], "f" * 40)
    assert body in packet
    assert "background abbreviated" not in packet
    assert "No prior handover" in packet


def test_pickup_brief_routes_agents_to_the_bounded_history_read(monkeypatch):
    """#1749: every brief names the capped read and flags the unbounded one."""
    monkeypatch.setattr(agent, "brief_topic_line", lambda _words: "Topic route: read source")
    packet = agent.issue_context_packet(512, {"title": "Errors", "body": "B"}, [], "f" * 40)
    assert "ticket_digest.py --show 512 --history 6" in packet
    assert "gh issue view --comments" in packet
    assert len(packet) < 8600          # the pointer must not reopen the brief budget
