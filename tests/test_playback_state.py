"""Regression tests for seeked HLS progress and Chromecast completion."""
import sys
from pathlib import Path
import unittest
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import playback_state

from gui_source import combined_source

from playback_state import absolute_encoded_position, playback_ended, direct_session_matches, start_offset


class PlaybackStateTests(unittest.TestCase):
    def test_seeked_progress_is_absolute(self):
        self.assertEqual(absolute_encoded_position(600, 4.5, 1000), 604.5)
        self.assertEqual(absolute_encoded_position(600, 500, 900), 900)
        self.assertEqual(absolute_encoded_position(0, 4.5, 1000), 4.5)
        self.assertIsNone(absolute_encoded_position(600, None))

    def test_nonunit_speed_maps_hls_time_to_original_media(self):
        self.assertEqual(absolute_encoded_position(45, 10, 120, speed=2.0), 65)
        self.assertEqual(absolute_encoded_position(90, 20, 120, speed=2.0), 120)
        self.assertEqual(absolute_encoded_position(45, 10, 120, speed=0.5), 50)
        self.assertIsNone(absolute_encoded_position(0, 5, 100, speed=0))

    def test_saved_direct_session_requires_live_matching_device(self):
        self.assertFalse(direct_session_matches(None, "Film"))
        self.assertFalse(direct_session_matches({"player_state": "IDLE", "title": "Film"}, "Film"))
        self.assertFalse(direct_session_matches({"player_state": "PLAYING", "title": "Other"}, "Film"))
        self.assertTrue(direct_session_matches({"player_state": "PAUSED", "title": "Film"}, "Film"))
        self.assertTrue(direct_session_matches({"player_state": "BUFFERING", "title": ""}, "Film"))

    def test_explicit_zero_seek_never_resumes_previous_position(self):
        self.assertEqual(start_offset(0.0, 658.0), 0.0)
        self.assertEqual(start_offset(12.5, 658.0), 12.5)
        self.assertEqual(start_offset(None, 658.0), 658.0)
        self.assertEqual(start_offset(None, "658.5"), 658.5)

    def test_invalid_resume_values_fail_safe_to_start(self):
        for value in (None, "", "not-a-number", float("inf"), -10, "nan"):
            with self.subTest(value=value):
                self.assertEqual(start_offset(None, value), 0.0)

    def test_queue_auto_next_starts_at_zero_not_saved_resume(self):
        source = combined_source()
        self.assertIn("self._cast_path(next_path, 0.0)", source)
        self.assertIn("self._cast_path(pathlib.Path(self.now_playing), target)", source)
        self.assertIn("w._cast_path(path, None)", source)
        self.assertIn('offset = playback_state.start_offset(', source)

    def test_only_device_completion_advances_the_queue(self):
        self.assertTrue(playback_ended("PLAYING", "IDLE", has_session=True, busy=False))
        self.assertTrue(playback_ended("PAUSED", "IDLE", has_session=True, busy=False))
        self.assertFalse(playback_ended("PLAYING", "OFFLINE", has_session=True, busy=False))
        self.assertFalse(playback_ended("PLAYING", "IDLE", has_session=True, busy=True))
        self.assertFalse(playback_ended("IDLE", "IDLE", has_session=True, busy=False))
        self.assertFalse(playback_ended("PLAYING", "IDLE", has_session=False, busy=False))


if __name__ == "__main__":
    unittest.main()


def test_external_runtime_reads_the_receivers_total_length():
    runtime = playback_state.external_runtime({"duration": 5400.5, "current_time": 61})
    assert runtime == (61.0, 5400.5)
    # Position is clamped to the runtime and never negative.
    assert playback_state.external_runtime({"duration": 100, "current_time": 250}) == (100.0, 100.0)
    assert playback_state.external_runtime({"duration": 100, "current_time": -5}) == (0.0, 100.0)
    assert playback_state.external_runtime({"duration": "90", "current_time": None}) == (0.0, 90.0)


def test_external_runtime_is_unknown_for_live_or_malformed_reports():
    for info in (None, {}, "x", {"duration": None}, {"duration": 0}, {"duration": -3},
                 {"duration": float("inf")}, {"duration": float("nan")},
                 {"duration": 10 ** 9}, {"duration": "soon"}, {"duration": [1]}):
        assert playback_state.external_runtime(info) is None, info


@pytest.mark.parametrize(("info", "expected"), [
    ({"duration": 3723.4}, "1:02:03"),
    ({"duration": 3723.6}, "1:02:04"),
    ({"duration": 60}, "1:00"),
    ({"duration": 0, "stream_type": "LIVE"}, "Live"),
    ({"duration": None}, "Length unknown"),
])
def test_external_length_label_reports_total_runtime_without_remaining_prefix(info, expected):
    assert playback_state.external_length_label(info) == expected
    details = playback_state.external_details(info)
    if expected not in {"Live", "Length unknown"}:
        assert expected in details


def test_external_display_clock_projects_only_playing_and_keeps_unknowns_independent(monkeypatch):
    import position_tracker
    now = [100.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    playing = playback_state.external_display_clock({"current_time": 12, "duration": 60}, "PLAYING")
    paused = playback_state.external_display_clock({"current_time": 12, "duration": 60}, "PAUSED")
    buffering = playback_state.external_display_clock({"current_time": 12, "duration": 60}, "BUFFERING")
    now[0] = 105.0
    assert playing.value() == 17
    assert paused.value() == buffering.value() == 12
    now[0] = 200.0
    assert playing.value() == 60
    length_only = playback_state.external_display_clock({"duration": 60}, "PLAYING")
    assert length_only.value() is None and length_only.duration == 60
    live = playback_state.external_display_clock({"current_time": 0}, "PLAYING")
    assert live.value() == 0 and live.duration == 0
    bad = playback_state.external_display_clock({"current_time": "nan", "duration": -5}, "PLAYING")
    assert bad.value() is None and bad.duration == 0


def test_external_metadata_is_receiver_only_and_never_invents_bytes():
    assert playback_state.external_media_labels({"title": " Film ", "size_bytes": 4820000000}) == (
        "Film", "4.82 GB"
    )
    assert playback_state.external_media_labels({"content_id": "http://private/token"}) == (
        "External stream", "Size unavailable"
    )
    assert playback_state.external_media_labels({"title": "Live", "size_bytes": True}) == (
        "Live", "Size unavailable"
    )


def test_catt_nested_metadata_title_rejects_another_apps_media():
    # `catt info -j` has no top-level title; it is inside media_metadata (#686).
    other = {"player_state": "PLAYING", "content_id": "http://192.168.0.16:8010/x",
             "media_metadata": {"title": "Someone else's film"}}
    assert not playback_state.direct_session_matches(other, "My film.mkv")
    ours = dict(other, media_metadata={"title": "My film.mkv"})
    assert playback_state.direct_session_matches(ours, "My film.mkv")


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abcdefghijk",
    "https://youtube.com/watch?v=abcdefghijk",
    "https://youtu.be/abcdefghijk",
])
def test_external_public_video_identity(url):
    assert playback_state.external_public_video_id({"content_id": url}) == "abcdefghijk"


@pytest.mark.parametrize("url", [
    "http://youtu.be/abcdefghijk",
    "https://youtu.be/abcdefghijk?token=secret",
    "https://youtube.com/watch?v=abcdefghijk&v=lmnopqrstuv",
    "https://youtube.com.evil.example/watch?v=abcdefghijk",
    "https://user:secret@youtube.com/watch?v=abcdefghijk",
    "http://127.0.0.1/private",
    "https://youtu.be/abc",
    "https://youtu.be/abcdef\nghijk",
])
def test_external_public_video_identity_rejects_untrusted_urls(url):
    assert playback_state.external_public_video_id({"content_id": url}) is None


def test_external_duration_is_display_only_and_receiver_wins():
    info = {"content_id": "https://youtu.be/abcdefghijk", "current_time": 12}
    resolved = ("generation-1", "abcdefghijk", 100.0)
    assert playback_state.external_display_duration(
        info, generation="generation-1", resolved=resolved) == (100.0, "provider")
    assert playback_state.external_runtime(info) is None
    assert playback_state.external_display_duration(
        dict(info, duration=80), generation="generation-1", resolved=resolved) == (80.0, "receiver")
    assert playback_state.external_display_duration(
        dict(info, stream_type="LIVE"), generation="generation-1", resolved=resolved) == (0.0, "live")
    for stale in (("generation-2", "abcdefghijk", 100.0),
                  ("generation-1", "lmnopqrstuv", 100.0),
                  ("generation-1", "abcdefghijk", float("nan")),
                  ("generation-1", "abcdefghijk", 10.0),
                  ("generation-1", "abcdefghijk", True), ()):
        assert playback_state.external_display_duration(
            info, generation="generation-1", resolved=stale) == (0.0, "unknown")


def test_external_provider_duration_does_not_invent_elapsed_time(monkeypatch):
    import position_tracker
    now = [100.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    info = {"content_id": "https://youtu.be/abcdefghijk", "current_time": 12}
    opts = {"generation": "g1", "resolved": ("g1", "abcdefghijk", 60.0)}
    playing = playback_state.external_display_clock(info, "PLAYING", **opts)
    paused = playback_state.external_display_clock(info, "PAUSED", **opts)
    unknown = playback_state.external_display_clock(
        {"content_id": info["content_id"]}, "PLAYING", **opts)
    now[0] = 105.0
    assert playing.duration == 60 and playing.value() == 17
    assert paused.value() == 12
    assert unknown.duration == 60 and unknown.value() is None
