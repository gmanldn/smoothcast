"""Regression tests for seeked HLS progress and Chromecast completion."""
import sys
from pathlib import Path
import unittest
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import playback_state

from gui_source import combined_source, requires_gui_modules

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

    @requires_gui_modules("doomed")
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

    def test_idle_standby_or_lost_receivers_never_trigger_autonext(self):
        """#5291/#5285: only a played-then-IDLE device advances; no unsolicited LOAD."""
        for previous in ("IDLE", "UNKNOWN", "STANDBY", "OFFLINE", "", "LAUNCHING"):
            for current in ("IDLE", "UNKNOWN", "STANDBY", "OFFLINE", "", "PLAYING"):
                self.assertFalse(
                    playback_ended(previous, current, has_session=True, busy=False),
                    (previous, current))
        for current in ("UNKNOWN", "STANDBY", "OFFLINE", "", "BUFFERING"):
            self.assertFalse(
                playback_ended("PLAYING", current, has_session=True, busy=False), current)

    def test_autonext_off_or_empty_queue_chooses_no_successor(self):
        self.assertIsNone(playback_state.next_media(
            "a", ["a", "b"], repeat_current=False, auto_next=False))
        self.assertIsNone(playback_state.next_media(
            None, ["a", "b"], repeat_current=False, auto_next=True))
        self.assertIsNone(playback_state.next_media(
            "b", ["a", "b"], repeat_current=False, auto_next=True))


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


# --- #1978: observational external-stream duration selection ----------------
VIDEO = "dQw4w9WgXcQ"  # canonical 11-character public YouTube id


@pytest.mark.parametrize("info, expected", [
    ({"content_id": VIDEO, "display_name": "YouTube"}, VIDEO),
    ({"content_id": f"https://www.youtube.com/watch?v={VIDEO}"}, VIDEO),
    ({"content_id": f"https://youtube.com/watch?v={VIDEO}&t=30"}, VIDEO),
    ({"content_id": f"https://m.youtube.com/watch?v={VIDEO}"}, VIDEO),
    ({"content_id": f"https://youtu.be/{VIDEO}"}, VIDEO),
    # Anything that is not a canonical public YouTube identity is rejected and
    # never turned into a lookup target.
    ({"content_id": VIDEO}, None),                                   # bare id needs the provider mark
    ({"content_id": f"http://www.youtube.com/watch?v={VIDEO}"}, None),   # not https
    ({"content_id": f"https://youtube.com:443/watch?v={VIDEO}"}, None),  # explicit port
    ({"content_id": f"https://u:p@youtube.com/watch?v={VIDEO}"}, None),  # embedded credentials
    ({"content_id": f"https://www.youtube.com/watch?v={VIDEO}&v={VIDEO}"}, None),  # ambiguous id
    ({"content_id": f"https://www.youtube.com/playlist?list={VIDEO}"}, None),      # wrong path
    ({"content_id": f"https://evil.example/watch?v={VIDEO}"}, None),     # foreign host
    ({"content_id": "https://192.168.0.16:8010/stream?token=x"}, None),  # private LAN URL
    ({"content_id": "too-short"}, None),
    ({"content_id": 42}, None),
    ({"content_id": "a" * 3000}, None),
    (None, None),
    ("not a dict", None),
])
def test_external_video_identity_accepts_only_canonical_public_youtube_ids(info, expected):
    assert playback_state.external_video_identity(info) == expected


def test_external_display_duration_prefers_receiver_then_exact_provider():
    identity = VIDEO
    info = {"content_id": f"https://youtu.be/{identity}", "current_time": 30}
    meta = playback_state.ExternalDuration(video_id=identity, generation=7, seconds=245.0)
    # No receiver duration: an exact, in-generation provider result supplies one.
    assert playback_state.external_display_duration(info, meta, generation=7) == (245.0, "provider")
    # A valid receiver-reported duration always supersedes the lookup.
    reported = dict(info, duration=300)
    assert playback_state.external_display_duration(reported, meta, generation=7) == (300.0, "receiver")
    # Nothing to add when neither the receiver nor a fenced provider can help.
    assert playback_state.external_display_duration(info) == (0.0, "unknown")


def test_external_display_duration_live_veto_and_unknown_never_invents():
    assert playback_state.external_display_duration(
        {"stream_type": "LIVE", "duration": 300}, generation=1) == (300.0, "receiver")
    identity = VIDEO
    info = {"content_id": f"https://youtu.be/{identity}"}
    good = playback_state.ExternalDuration(video_id=identity, generation=1, seconds=100.0)
    for generation in (None, "1", 2):                       # missing or mismatched epoch
        assert playback_state.external_display_duration(info, good, generation=generation) == (0.0, "unknown")
    other = playback_state.ExternalDuration(video_id="aaaaaaaaaaa", generation=1, seconds=100.0)
    assert playback_state.external_display_duration(info, other, generation=1) == (0.0, "unknown")
    for seconds in (0, -5, None, "soon", float("nan"), 10 ** 9):
        bad = playback_state.ExternalDuration(video_id=identity, generation=1, seconds=seconds)
        assert playback_state.external_display_duration(info, bad, generation=1) == (0.0, "unknown")
    # A playhead already past the proposed length rejects the estimate.
    late = {"content_id": f"https://youtu.be/{identity}", "current_time": 200}
    assert playback_state.external_display_duration(late, good, generation=1) == (0.0, "unknown")
    assert playback_state.external_display_duration(None, good, generation=1) == (0.0, "unknown")


def test_external_display_clock_uses_a_fenced_provider_duration_only(monkeypatch):
    import position_tracker
    now = [100.0]
    monkeypatch.setattr(position_tracker.time, "monotonic", lambda: now[0])
    identity = VIDEO
    info = {"content_id": f"https://www.youtube.com/watch?v={identity}", "current_time": 10}
    meta = playback_state.ExternalDuration(video_id=identity, generation=3, seconds=100.0)
    clock = playback_state.external_display_clock(info, "PLAYING", meta, generation=3)
    assert playback_state.external_display_duration(info, meta, generation=3) == (100.0, "provider")
    assert clock.duration == 0.0  # display estimate is not a source-clock ceiling
    now[0] = 105.0
    assert clock.value() == 15                       # advances read-only while playing
    now[0] = 200.0
    assert clock.value() == 110.0  # the actual source can outlast its catalogue edition
    # A stale generation or a different stream must not borrow the length.
    assert playback_state.external_display_clock(info, "PLAYING", meta, generation=4).duration == 0.0
    assert playback_state.external_display_clock(
        {"content_id": "https://youtu.be/aaaaaaaaaaa"}, "PLAYING", meta, generation=3).duration == 0.0
    # A receiver-reported duration still wins, and live stays live.
    assert playback_state.external_display_clock(
        dict(info, duration=50), "PLAYING", meta, generation=3).duration == 50.0
    assert playback_state.external_display_clock(
        {"stream_type": "LIVE", "current_time": 5}, "PLAYING", meta, generation=3).duration == 0.0


def test_external_duration_selection_stays_offline_and_pure():
    from import_purity import modules_loaded_by_import
    loaded = modules_loaded_by_import("playback_state")
    assert not loaded & {"subprocess", "socket", "http", "ssl", "gi", "asyncio"}, sorted(loaded)
    # The selector performs no network or process execution of its own.
    for forbidden in ("urlopen", "urlretrieve", "subprocess"):
        assert not hasattr(playback_state, forbidden), forbidden


def test_finite_identity_can_recover_from_receiver_live_hint():
    info = {"title": "Example Programme", "stream_type": "LIVE", "current_time": 30}
    assert playback_state.external_title_query(info) == ("programme", "example programme", 0, 0)
    assert playback_state.external_display_duration(info) == (0.0, "unknown")
    assert playback_state.external_length_label(info) == "Length unknown"
    identity = playback_state.external_title_identity(info)
    meta = playback_state.ExternalDuration(identity, 4, 1800.0)
    assert playback_state.external_display_duration(info, meta, generation=4) == (1800.0, "provider")
    assert playback_state.external_display_duration(info, meta, generation=5) == (0.0, "unknown")
    assert playback_state.external_display_duration({"stream_type": "LIVE"}) == (0.0, "live")


def test_external_display_clock_uses_injected_clock_for_all_transitions():
    now = [100.0]
    tracker = playback_state.external_display_clock(
        {"current_time": 409, "duration": 600}, "PLAYING", clock=lambda: now[0])
    assert tracker.value() == 409
    now[0] += 10
    assert tracker.value() == 419
    tracker.set_state(False)
    now[0] += 30
    assert tracker.value() == 419 and tracker.paused_for() == 30
    tracker.set_state(True)
    now[0] += 5
    assert tracker.value() == 424
    tracker.device_update(450, 600)
    now[0] += 3
    assert tracker.value() == 453
    tracker.rebase(590)
    now[0] += 20
    assert tracker.value() == 600
