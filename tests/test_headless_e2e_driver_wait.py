"""The e2e driver waits out the first receiver poll before playing (#6158). No daemon needed."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import headless_e2e as e2e  # noqa: E402


class SlowPoll(e2e.PortalClient):
    """Answers 409 NO_RECEIVER until ``refusals`` target requests have been made."""

    def __init__(self, refusals: int, final=(200, {"receiver": "tv", "target_id": "a" * 64}, b"")):
        super().__init__(0)
        self.refusals, self.final, self.asked, self.played = refusals, final, 0, []

    def request(self, method, path, body=None, *, headers=None):
        if path == "/api/uploads/target":
            self.asked += 1
            if self.asked <= self.refusals:
                return 409, {"error": "No reachable TV or speaker."}, b""
            return self.final
        self.played.append(body)
        return 200, {"ok": True}, b""


def test_play_queue_item_waits_out_a_slow_first_receiver_poll(monkeypatch):
    monkeypatch.setattr(e2e.time, "sleep", lambda s: None)
    client = SlowPoll(refusals=3)
    client.play_queue_item("item-1")
    assert client.asked == 4 and client.played[0]["cast_target"] == "a" * 64


def test_a_refusal_that_is_not_a_missing_receiver_still_fails_at_once(monkeypatch):
    monkeypatch.setattr(e2e.time, "sleep", lambda s: None)
    client = SlowPoll(refusals=0, final=(403, {"error": "forbidden"}, b""))
    with pytest.raises(AssertionError, match="403"):
        client.play_queue_item("item-1")
    assert client.asked == 1 and client.played == []
