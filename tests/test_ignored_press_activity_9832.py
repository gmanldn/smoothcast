"""An ignored stale Next/Previous press is not logged in room activity (#9832)."""
from __future__ import annotations

import pytest

import headless_portal as hp
import portal_uploads
from test_headless_command_restart import _serve, _session


@pytest.fixture(autouse=True)
def _private_uploads(monkeypatch, tmp_path):
    real = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: real(
        tmp_path / "up", disk_usage=lambda p: None, active_playback_path=active_playback_path))


@pytest.mark.parametrize("action,start", [("next", 0), ("previous", 3)])
def test_only_presses_that_moved_are_logged(tmp_path, action, start):
    room, owner = _serve()
    try:
        host = room.host
        host._enqueue([str(tmp_path / f"{name}.wav") for name in "abcd"])
        host._portal_queue_action("queue_play", {"id": host._portal_queue_status()[start]["id"]})
        assert owner._load_idle.wait(5)
        call = _session(room)

        def press(**body):
            status, reply, _ = call("POST", "/api/action", {"action": action, **body})
            assert status == 202 and owner._load_idle.wait(5)
            return reply["message"]

        def logged():
            return [e["data"]["action"] for e in room.server.room.snapshot()["activity"]
                    if e["type"] == "action"]

        shown = host.status()["queue_playing_id"]
        press(current_id=shown)
        assert "Already" in press(current_id=shown)
        assert logged() == [action]
        press()  # an old page sends no current_id: it moves, so it is logged
        assert logged() == [action, action]
    finally:
        room.close()
