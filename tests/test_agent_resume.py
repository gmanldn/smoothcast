"""#857 resume handover: compact, staleness-aware, backward-compatible.

Pure unit tests over the parser and successor brief; no GUI or network.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

SHA_OK = "a" * 40
SHA_STALE = "b" * 40
HEAD = "c" * 40


def comment(cid: int, body: str, **extra) -> dict:
    now = agent.utcnow().isoformat()
    return {"id": cid, "body": body, "created_at": now, "updated_at": now, **extra}


def test_no_handover_is_explicit():
    text = agent.resume_state(584, [], HEAD, integrated=lambda sha: False)
    assert "no durable handover" in text
    assert "next: inspect the issue" in text


def test_legacy_comment_yields_exact_next_step():
    comments = [comment(1, "Progress: started slice\nHandover: run pytest tests/test_x.py")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert "next: run pytest tests/test_x.py" in text
    assert "no integrated SHA recorded" in text
    assert "full evidence on the issue page" in text


def test_integrated_sha_is_accepted():
    comments = [comment(1, f"Progress: landed\nHandover: none\nCommit: {SHA_OK}")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: sha == SHA_OK)
    assert f"evidence SHA {SHA_OK[:12]} is on develop" in text
    assert "STALE" not in text


def test_stale_sha_invalidates_prior_test_evidence():
    comments = [comment(1, f"Progress: work\nHandover: finish it\nCommit: {SHA_STALE}\n"
                           "Verification: 12 passed")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert "NOT on develop" in text
    assert "STALE" in text
    assert "last verification: 12 passed" in text  # kept, but flagged stale


def test_current_develop_head_sha_is_accepted():
    comments = [comment(1, f"Progress: work\nHandover: finish\nCommit: {HEAD}")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert "is on develop" in text


def test_unparsed_sha_is_treated_as_stale_without_crashing():
    comments = [comment(1, "Progress: work\nHandover: finish\nCommit: not-a-sha")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert "no integrated SHA recorded" in text


def test_latest_contradictory_comment_wins():
    comments = [comment(1, "Progress: first\nHandover: do old thing"),
                comment(2, "Progress: second\nHandover: do new thing")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert "landed: second" in text
    assert "next: do new thing" in text
    assert "first" not in text


def test_free_and_live_lease_are_reported():
    free = agent.resume_state(1, [comment(1, "Handover: go")], HEAD, integrated=lambda s: False)
    assert "lease: free" in free
    claim = ("Claim: agent-z\n"
             "<!-- sc-claim v1 agent=agent-z ttl=90 beat=1 files=src/a.py -->")
    held = agent.resume_state(1, [comment(1, claim + "\nHandover: go", issue=1)], HEAD,
                              integrated=lambda s: False)
    assert "lease: HELD by agent-z" in held
    assert "do not duplicate" in held


def test_oversize_and_missing_fields_are_bounded():
    giant = "x" * 5000
    comments = [comment(1, f"Progress: {giant}\nHandover: {giant}")]
    text = agent.resume_state(584, comments, HEAD, integrated=lambda sha: False)
    assert len(text) < 2000
    assert "x" * 401 not in text


def test_malformed_empty_and_unrelated_comments_are_ignored():
    comments = [comment(1, ""), comment(2, "just chatter"), comment(3, "\x00garbage")]
    assert agent.latest_handover(comments) == {}
