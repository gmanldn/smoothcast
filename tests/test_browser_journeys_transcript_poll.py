"""#9642 the journey host answers the room page's idle transcript poll, and only that."""
from __future__ import annotations

import pytest

from browser_journeys import Room
from portal_errors import PortalRequestError


def test_journey_host_answers_transcript_status_without_recording_an_action():
    room = Room([])
    try:
        reply = room.app.dispatch("transcript", {"op": "status", "_portal_host": False})
        assert reply["follow"] is False and reply["can_control"] is False
        assert room.app.actions == []
        with pytest.raises(PortalRequestError) as refused:
            room.app.dispatch("transcript", {"op": "start", "_portal_host": True})
        assert refused.value.status == 501
    finally:
        room.close()
