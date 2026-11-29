"""Playback status remains an independent GTK-free state object."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from playback_status_state import PlaybackStatusState


def test_playback_status_defaults_and_independent_instances():
    first = PlaybackStatusState()
    second = PlaybackStatusState()

    assert (first.device_info, first.device_state, first.external, first.now_playing,
            first.url_cast_url, first.url_cast_seen) == (None, "IDLE", False, None, None, False)
    info = {"player_state": "PLAYING"}
    first.device_info = info
    first.device_state = "PLAYING"
    first.external = True
    first.now_playing = "Film title"
    first.url_cast_url = "https://media.example/movie.m3u8"
    first.url_cast_seen = True
    assert (first.device_state, first.external, first.now_playing) == ("PLAYING", True, "Film title")
    assert first.device_info is info
    assert (first.url_cast_url, first.url_cast_seen) == (
        "https://media.example/movie.m3u8", True)
    assert (second.device_info, second.device_state, second.external, second.now_playing,
            second.url_cast_url, second.url_cast_seen) == (None, "IDLE", False, None, None, False)
    assert first.stream_watchdog is not second.stream_watchdog
