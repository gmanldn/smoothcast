"""#5560: staged receiver SRT cues follow the transcoded stream timeline."""
from __future__ import annotations

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer
import subtitle_encoding

SRT = (
    "1\n00:00:05,000 --> 00:00:08,000\nbefore\n\n"
    "2\n00:00:18,000 --> 00:00:24,000\nstraddle\n\n"
    "3\n00:00:30,000 --> 00:00:34,000\nafter\n\n"
)


def times(text: str) -> list[tuple[str, str]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        start, end = lines[1].split(" --> ")
        out.append((start, end))
    return out


def bodies(text: str) -> list[str]:
    return [b.splitlines()[2] for b in text.strip().split("\n\n")]


class ShiftSrtTests(unittest.TestCase):
    def test_default_offset_and_speed_leave_text_unchanged(self):
        self.assertEqual(subtitle_encoding.shift_srt_text(SRT, 0.0, 1.0), SRT)

    def test_offset_only_subtracts_and_drops_cues_ending_before_zero(self):
        out = subtitle_encoding.shift_srt_text(SRT, 20.0, 1.0)
        self.assertEqual(bodies(out), ["straddle", "after"])
        self.assertEqual(times(out), [("00:00:00,000", "00:00:04,000"),
                                      ("00:00:10,000", "00:00:14,000")])

    def test_straddling_cue_start_is_clamped_to_zero(self):
        out = subtitle_encoding.shift_srt_text(SRT, 20.0, 1.0)
        self.assertEqual(times(out)[0][0], "00:00:00,000")

    def test_speed_only_divides_times(self):
        out = subtitle_encoding.shift_srt_text(SRT, 0.0, 2.0)
        self.assertEqual(times(out)[0], ("00:00:02,500", "00:00:04,000"))
        self.assertEqual(times(out)[2], ("00:00:15,000", "00:00:17,000"))

    def test_offset_then_speed(self):
        out = subtitle_encoding.shift_srt_text(SRT, 20.0, 2.0)
        self.assertEqual(bodies(out), ["straddle", "after"])
        self.assertEqual(times(out), [("00:00:00,000", "00:00:02,000"),
                                      ("00:00:05,000", "00:00:07,000")])

    def test_cue_ending_exactly_at_offset_is_dropped(self):
        out = subtitle_encoding.shift_srt_text(SRT, 8.0, 1.0)
        self.assertEqual(bodies(out), ["straddle", "after"])

    def test_indexes_are_renumbered_and_text_kept(self):
        out = subtitle_encoding.shift_srt_text(SRT, 20.0, 1.0)
        self.assertEqual([b.splitlines()[0] for b in out.strip().split("\n\n")], ["1", "2"])

    def test_invalid_speed_is_treated_as_normal(self):
        for bad in (0.0, -1.0, float("nan")):
            self.assertEqual(subtitle_encoding.shift_srt_text(SRT, 0.0, bad), SRT)

    def test_crlf_input_is_handled(self):
        out = subtitle_encoding.shift_srt_text(SRT.replace("\n", "\r\n"), 20.0, 1.0)
        self.assertEqual(bodies(out), ["straddle", "after"])


class StageReceiverSubsTests(unittest.TestCase):
    def stage(self, offset, speed):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "cache"
            source = Path(tmp) / "movie.srt"
            source.write_text(SRT, encoding="utf-8")
            with mock.patch.object(streamer, "ROOT", root):
                session = streamer.Session.__new__(streamer.Session)
                staged = session._stage_subs(
                    source, receiver=True, offset=offset, speed=speed)
                return staged.read_text(encoding="utf-8"), source.read_text(encoding="utf-8")

    def test_staged_copy_is_shifted_and_source_untouched(self):
        staged, source = self.stage(20.0, 2.0)
        self.assertEqual(bodies(staged), ["straddle", "after"])
        self.assertEqual(source, SRT)

    def test_no_offset_no_speed_stages_unshifted(self):
        staged, _ = self.stage(0.0, 1.0)
        self.assertEqual(staged, SRT)


if __name__ == "__main__":
    unittest.main()
