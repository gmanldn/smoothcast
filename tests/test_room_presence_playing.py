"""The room's one-bit "playing" advertisement (#9360), with fakes: no LAN."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import room_presence


@pytest.mark.parametrize("state,expected", [
    ({"active": True, "state": "PLAYING"}, True),
    ({"active": True, "state": "PAUSED"}, True),
    ({"active": True, "state": "BUFFERING"}, True),
    ({"active": True, "state": "IDLE"}, False),
    ({"active": False, "state": "EXTERNAL"}, False),
    ({"active": False, "state": "PLAYING"}, False),
    (None, False),
])
def test_only_this_rooms_own_session_counts(state, expected):
    assert room_presence.room_is_playing(state) is expected


def test_announcement_follows_status_and_rides_out_a_queue_gap(monkeypatch):
    playing = {"active": True, "state": "PLAYING", "title": "secret"}
    idle = {"active": False, "state": "IDLE"}
    # (published state, seconds since the start)
    steps = [(idle, 0.0), (playing, 1.0), (idle, 2.0), (playing, 3.0), (idle, 4.0), (idle, 9.0)]
    now, index, seen = [0.0], [0], []
    presence = room_presence.RoomPresence(object(), "192.168.1.10", 8765)
    monkeypatch.setattr(room_presence.time, "monotonic", lambda: now[0])

    def peek():
        state, now[0] = steps[index[0]]
        return index[0], state

    def wait(_version, _timeout):
        index[0] += 1
        if index[0] == len(steps):
            presence._stop.set()

    class Peers:
        set_playing = staticmethod(seen.append)

    presence._announce_playing(Peers(), peek, wait)
    assert seen == [False, True, True, True, True, False]
