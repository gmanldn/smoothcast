"""Author-only integration refusals are remembered, backed off and reported (#8387)."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ci import hold_ledger as h  # noqa: E402
import queue_health as q  # noqa: E402

HEAD, OTHER = "a" * 40, "b" * 40
REASON = "test scopes removed from changed test files: test_x"


def test_same_head_and_reason_counts_up_and_a_new_head_resets(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for i in range(3):
        entry = h.record(p, 7, HEAD, REASON, 1000.0 + i)
    assert entry["count"] == 3 and entry["since"] == 1000.0
    assert h.record(p, 7, OTHER, REASON, 2000.0)["count"] == 1
    assert h.record(p, 7, OTHER, "other reason", 2001.0)["count"] == 1


def test_backoff_starts_at_threshold_grows_and_is_capped(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for i in range(h.THRESHOLD - 1):
        h.record(p, 7, HEAD, REASON, 100.0)
    assert h.suppressed(p, 7, HEAD, 100.0) is None  # below threshold: retry freely
    h.record(p, 7, HEAD, REASON, 100.0)
    assert h.suppressed(p, 7, HEAD, 100.0 + h.BACKOFF_BASE - 1)
    assert h.suppressed(p, 7, HEAD, 100.0 + h.BACKOFF_BASE) is None
    assert h.suppressed(p, 7, OTHER, 100.0) is None  # a push is always retried
    for _ in range(40):
        entry = h.record(p, 7, HEAD, REASON, 100.0)
    assert h.delay(entry) == h.BACKOFF_CAP


def test_owner_is_notified_once(tmp_path):
    p = tmp_path / h.HOLDS_NAME
    for _ in range(h.THRESHOLD):
        entry = h.record(p, 7, HEAD, REASON, 5.0)
    assert h.needs_owner(entry) and HEAD in h.owner_comment(7, entry)
    h.mark_notified(p, 7, HEAD)
    assert not h.needs_owner(h.record(p, 7, HEAD, REASON, 6.0))


def test_bad_inputs_and_missing_state_are_ignored(tmp_path):
    assert h.record(None, 7, HEAD, REASON, 1.0) is None
    assert h.record(tmp_path / "x", 7, "nothex", REASON, 1.0) is None
    (tmp_path / "bad").write_text("[1]")
    assert h.load(tmp_path / "bad") == {} and h.suppressed(tmp_path / "bad", 7, HEAD, 1.0) is None


def test_queue_report_shows_the_real_reason_instead_of_not_established(tmp_path):
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    memo = tmp_path / "sc-integration-conflicts.json"
    memo.write_text("{}")
    for _ in range(h.THRESHOLD):
        h.record(tmp_path / h.HOLDS_NAME, 9, HEAD, REASON, now.timestamp() - 600)
    pr = {"number": 9, "created_at": "2026-12-19T00:00:00Z", "draft": False, "labels": [{"name": "sc-integration-ready"}],
          "head": {"ref": "sc/issue-9-x", "sha": HEAD, "repo": {"full_name": "gmanldn/smoothcast"}},
          "base": {"ref": "develop", "sha": OTHER}}
    out, _, _ = q._recovery_snapshot(lambda path: [pr] if "page=1" in path else [], now, memo)
    assert "needs owner fix x3" in out[1] and REASON in out[1] and "not established" not in out[1]


def test_report_reads_the_installed_coordinators_state_when_it_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "SERVICE_STATE_DIR", tmp_path)
    assert q._memo_path() != tmp_path / q.CONFLICTS_NAME  # absent: falls back to this checkout
    (tmp_path / q.CONFLICTS_NAME).write_text("{}")
    assert q._memo_path() == tmp_path / q.CONFLICTS_NAME
