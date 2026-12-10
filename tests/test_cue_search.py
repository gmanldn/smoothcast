"""Local timestamped subtitle/chapter search (#5150). Pure, no UI."""
import unittest

from src import chapters, cue_search

SRT = """1
00:00:01,000 --> 00:00:03,500
Hello, <i>world</i>!

2
00:01:02,250 --> 00:01:04,000
Bonjour le monde
second line

3
00:01:05,000 --> 00:01:06,000
Hello, world!

4
00:00:01,000 --> 00:00:03,500
Hello, world!
"""
VTT = """WEBVTT

00:05.000 --> 00:07.000
こんにちは 世界

01:00:00.000 --> 01:00:01.000
<v Bob>Late cue</v>
"""


class ParseTests(unittest.TestCase):
    def test_srt_strips_markup_and_dedupes(self):
        cues = cue_search.parse_cues(SRT)
        self.assertEqual([c.start for c in cues], [1.0, 62.25, 65.0])
        self.assertEqual(cues[0].text, "Hello, world!")
        self.assertEqual(cues[1].text, "Bonjour le monde second line")

    def test_vtt_short_and_hour_timestamps(self):
        cues = cue_search.parse_cues(VTT)
        self.assertEqual([c.start for c in cues], [5.0, 3600.0])
        self.assertEqual(cues[1].text, "Late cue")

    def test_malformed_and_oversized_are_bounded(self):
        self.assertEqual(cue_search.parse_cues("garbage\n--> x\n"), [])
        self.assertEqual(cue_search.parse_cues(None), [])
        big = "".join(f"00:00:{i % 60:02d},000 --> 00:00:59,000\nline {i}\n\n"
                      for i in range(cue_search.MAX_CUES + 50))
        self.assertLessEqual(len(cue_search.parse_cues(big)), cue_search.MAX_CUES)
        long_text = "00:00:01,000 --> 00:00:02,000\n" + "x" * 10000
        self.assertLessEqual(len(cue_search.parse_cues(long_text)[0].text),
                             cue_search.MAX_TEXT)


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.index = cue_search.build(
            cue_search.parse_cues(SRT + "\n" + VTT),
            chapters.parse({"chapters": [
                {"start_time": "0", "end_time": "60", "tags": {"title": "Intro"}},
                {"start_time": "60", "end_time": "120", "tags": {"title": "Monde"}},
            ]}))

    def test_case_and_punctuation_insensitive(self):
        hits = cue_search.search(self.index, "HELLO world")
        self.assertEqual([h.start for h in hits], [1.0, 65.0])

    def test_non_latin_and_accent_fold(self):
        self.assertEqual([h.start for h in cue_search.search(self.index, "世界")], [5.0])
        self.assertTrue(cue_search.search(self.index, "bonjour"))

    def test_chapters_are_hits_in_time_order(self):
        hits = cue_search.search(self.index, "monde")
        self.assertEqual([(h.kind, h.start) for h in hits],
                         [("chapter", 60.0), ("cue", 62.25)])

    def test_query_and_output_caps(self):
        self.assertEqual(cue_search.search(self.index, "   "), [])
        self.assertEqual(cue_search.search(self.index, "x" * 5000), [])
        many = cue_search.build([cue_search.Cue(float(i), "a") for i in range(500)], [])
        self.assertEqual(len(cue_search.search(many, "a")), cue_search.MAX_RESULTS)
        self.assertEqual(len(cue_search.search(many, "a", limit=3)), 3)

    def test_labels_are_plain_text(self):
        hit = cue_search.search(self.index, "late")[0]
        self.assertEqual(hit.label, "1:00:00")

    def test_fingerprint_changes_with_source(self):
        a = cue_search.build(cue_search.parse_cues(SRT), [])
        b = cue_search.build(cue_search.parse_cues(VTT), [])
        self.assertNotEqual(a.fingerprint, b.fingerprint)


if __name__ == "__main__":
    unittest.main()
