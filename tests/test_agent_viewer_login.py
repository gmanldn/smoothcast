"""The signed-in login is asked of GitHub once per process; claim arbitration stays fresh (#5804)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def test_the_login_is_requested_once_per_process(monkeypatch):
    calls = []
    monkeypatch.setattr(agent, "gh", lambda *a: calls.append(a) or {"login": "octo"})
    assert [agent.viewer_login() for _ in range(3)] == ["octo"] * 3
    assert calls == [("user",)]


def test_a_failed_or_empty_lookup_is_retried_not_remembered(monkeypatch):
    answers = iter([None, {"login": ""}, {"login": "octo"}, {"login": "other"}])
    monkeypatch.setattr(agent, "gh", lambda *a: next(answers))
    assert agent.viewer_login() is None
    assert agent.viewer_login() is None
    assert agent.viewer_login() == "octo"
    assert agent.viewer_login() == "octo"      # remembered only once it is a real login


def test_a_lookup_error_propagates_and_is_not_remembered(monkeypatch):
    state = {"fail": True}

    def fake(*a):
        if state["fail"]:
            raise agent.td.DigestError("gh exited 1: boom")
        return {"login": "octo"}

    monkeypatch.setattr(agent, "gh", fake)
    try:
        agent.viewer_login()
    except agent.td.DigestError:
        pass
    else:
        raise AssertionError("the error must propagate")
    state["fail"] = False
    assert agent.viewer_login() == "octo"


def test_comment_reads_that_arbitrate_a_claim_are_never_served_from_memory(monkeypatch):
    """Negative control for the memo: a competing claim posted between two reads is seen by the second."""
    feed = [{"id": 1, "body": "first"}]
    reads = []

    def fake(path, *rest):
        if path == "user":
            return {"login": "octo"}
        reads.append(path)
        return [dict(c) for c in feed]

    monkeypatch.setattr(agent, "gh", fake)
    assert agent.viewer_login() == "octo"
    assert [c["id"] for c in agent.issue_comments(77)] == [1]
    feed.append({"id": 2, "body": "competing claim"})
    assert [c["id"] for c in agent.issue_comments(77)] == [1, 2]
    assert len(reads) == 2
