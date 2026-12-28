"""Owned finite local MKV never reads as LIVE or length-less in the status the
pages poll (#2071); a foreign LIVE stream stays read-only. Fake host, no GTK."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_host_core
import portal_status_view
from position_tracker import PositionTracker

LIVE_REPORT = {"player_state": "PLAYING", "current_time": 0, "duration": 0,
               "stream_type": "LIVE"}


def host(*, external, info, tracker, session):
    h = SimpleNamespace(
        cfg={}, queue=[], now_playing="/media/Film.2020.1080p.mkv", session=session,
        external=external, busy=False, device_info=info, device_state="PLAYING",
        tracker=tracker, media=SimpleNamespace(path=Path("/media/Film.2020.1080p.mkv"),
                                               duration=5400.0, has_video=True),
        _device=lambda: "Living Room TV", _device_host=lambda _d: "192.0.2.10",
        _portal_queue_status=lambda: [], _portal_observe_queue=lambda: 1,
        _portal_copy_status=lambda: [], _network_activity_entries=[],
        _portal_fence=None, _external_runtime=None)
    h._portal_timing = lambda: portal_host_core.portal_timing(h)
    return h


def test_owned_finite_mkv_reporting_live_keeps_source_duration_and_seek():
    tracker = PositionTracker(clock=lambda: 100.0)
    tracker.start(35.0, 5400.0, True)
    state = SimpleNamespace(file="/media/Film.2020.1080p.mkv", subs=None, audio_track_index=-1,
                            embedded_subtitle_index=-1, speed=1.0)
    owned = host(external=False, info=LIVE_REPORT, tracker=tracker,
                 session=SimpleNamespace(state=state))
    status = portal_status_view.build(owned, title="Film")
    assert status["duration"] == 5400.0 and status["position"] == 35.0
    assert status["can_seek"] is True and status["state"] == "PLAYING"
    assert "live" not in str(status["state_label"]).lower()


def test_foreign_live_stream_stays_read_only_without_a_source_duration():
    tracker = PositionTracker(clock=lambda: 100.0)
    foreign = host(external=True, info=LIVE_REPORT, tracker=tracker, session=None)
    status = portal_status_view.build(foreign, title="")
    assert status["can_seek"] is False and not status["duration"]
