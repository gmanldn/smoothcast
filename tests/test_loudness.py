"""Optional EBU R128 loudness normalisation (no GTK, FFmpeg or network)."""
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import loudness
import streamer


class LoudnessChoiceTests(unittest.TestCase):
    def test_off_is_the_default_and_produces_no_filter(self):
        self.assertEqual(loudness.normalize("off"), "off")
        self.assertEqual(loudness.filter_args("off"), [])
        self.assertEqual(loudness.filter_args("nonsense"), [])
        self.assertEqual(loudness.filter_args(None), [])
        self.assertEqual(loudness.target_lufs("off"), 0.0)

    def test_programme_and_album_targets_are_measured_and_peak_limited(self):
        programme = loudness.filter_args("programme")
        album = loudness.filter_args("album")
        self.assertEqual(programme, ["loudnorm=I=-16:TP=-1.5:LRA=11"])
        self.assertEqual(album, ["loudnorm=I=-18:TP=-1.5:LRA=11"])

    def test_choices_are_stable_for_the_ui(self):
        self.assertEqual(loudness.choices(), [
            ("Off", "off"),
            ("Programme (-16 LUFS)", "programme"),
            ("Album (-18 LUFS)", "album"),
            ("Streaming (-14 LUFS)", "streaming"),
        ])
        self.assertEqual(loudness.filter_args("streaming"), ["loudnorm=I=-14:TP=-1.5:LRA=11"])
        self.assertEqual(loudness.target_lufs("programme"), -16.0)
        self.assertEqual(loudness.label("album"), "Album (-18 LUFS)")

    def test_scheduled_analysis_uses_scoped_runtime_and_coalesces(self):
        runtime = loudness.task_runtime.Runtime(limits={"cpu": 1})
        started = threading.Event()
        release = threading.Event()

        def analyze(*_args, **_kwargs):
            started.set()
            release.wait(2)
            return None

        key = "scheduled-analysis-test"
        try:
            with mock.patch.object(loudness.task_runtime, "shared", return_value=runtime), \
                 mock.patch.object(loudness, "cache_key", return_value=key), \
                 mock.patch.object(loudness, "get_cached", return_value=None), \
                 mock.patch.object(loudness, "analyze", side_effect=analyze):
                first = loudness.schedule_analysis("file", 0, "programme")
                self.assertIsNotNone(first)
                self.assertTrue(started.wait(1))
                self.assertIs(loudness.schedule_analysis("file", 0, "programme"), first)
                self.assertIn(key, loudness._SCHEDULE_SCOPES)
                self.assertIsNotNone(loudness._SCHEDULE_SCOPES[key]._deadline)
                release.set()
                self.assertIsNone(first.result(timeout=1))
                self.assertNotIn(key, loudness._SCHEDULE_SCOPES)
        finally:
            release.set()
            runtime.shutdown(budget=1)


class StreamerChainTests(unittest.TestCase):
    def test_audio_filters_appends_loudness_after_the_limiter(self):
        chain = streamer.audio_filters("dialogue", 6.0, "programme")
        self.assertEqual(chain[0], "volume=6dB")
        self.assertIn(streamer._LIMITER, chain)
        self.assertEqual(chain[-1], "loudnorm=I=-16:TP=-1.5:LRA=11")

    def test_original_profile_can_still_be_normalised(self):
        self.assertEqual(streamer.audio_filters("original"), [])
        self.assertEqual(streamer.audio_filters("original", 0.0, "album"),
                         ["loudnorm=I=-18:TP=-1.5:LRA=11"])

    def test_effective_chain_preserves_manual_gain_without_auto_trim(self):
        with mock.patch.object(streamer, "auto_trim_gain", side_effect=AssertionError):
            chain = streamer.effective_chain("film.mkv", "dialogue", 1.0, loudness_mode="programme")
        self.assertEqual(chain[0], "volume=1dB")
        self.assertEqual(chain[-1], "loudnorm=I=-16:TP=-1.5:LRA=11")

    def test_effective_chain_skips_measurement_for_original_unless_enabled(self):
        with mock.patch.object(streamer, "auto_trim_gain") as trim:
            self.assertEqual(streamer.effective_chain("film.mkv", "original"), [])
            trim.assert_not_called()
            self.assertEqual(
                streamer.effective_chain("film.mkv", "original", loudness_mode="album"),
                ["loudnorm=I=-18:TP=-1.5:LRA=11"],
            )
            trim.assert_not_called()


if __name__ == "__main__":
    unittest.main()
