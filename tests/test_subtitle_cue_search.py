from types import SimpleNamespace

import cue_search
import subtitle_encoding as se
from cast_subtitle_files import SubtitleFileController

SRT = """1
00:00:01,000 --> 00:00:02,000
Hello, World!

2
00:01:05,500 --> 00:01:07,000
<i>Café</i> au lait, こんにちは

3
00:02:00,000 --> 00:02:01,000
hello world again
"""


def cues():
    return se._parse_timed_cues(SRT, ".srt")


def test_search_matches_all_words_in_time_order_ignoring_case_and_punctuation():
    hits = cue_search.search_cues(cues(), "WORLD hello")
    assert [h[0] for h in hits] == [1.0, 120.0]


def test_search_folds_accents_and_non_latin():
    assert cue_search.search_cues(cues(), "cafe")[0][0] == 65.5
    assert cue_search.search_cues(cues(), "こんにちは")[0][0] == 65.5


def test_search_bounds_query_limit_and_bad_input():
    c = cues()
    assert cue_search.search_cues(c, "x" * 101) == []
    assert cue_search.search_cues(c, "!!!") == []
    assert cue_search.search_cues(c, None) == []
    assert len(cue_search.search_cues(c, "hello", limit=1)) == 1
    assert cue_search.search_cues(c, "hello", limit=True) == []
    assert cue_search.search_cues(se.TimedCues(), "hello") == []


def test_controller_searches_cache_only_and_reports_first_hit():
    text = []
    w = SimpleNamespace(subs_detail=SimpleNamespace(set_text=text.append),
                        _subs_status_text=lambda: "status")
    ctl = SubtitleFileController(w)
    assert ctl.find_caption("hello") == []  # nothing loaded: no load, no UI change
    assert text == []
    ctl._caption_cue_cache = (("k",), cues())
    hits = ctl.find_caption("hello")
    assert [h[0] for h in hits] == [1.0, 120.0]
    assert text == ["status\nFound at 0:01: Hello, World!"]


def test_search_finds_non_decomposing_letters_from_ascii_query():
    c = se._parse_timed_cues(
        "1\n00:00:09,000 --> 00:00:10,000\nWelcome to Ærø, Łódź and Œuvre\n", ".srt")
    for query in ("aero", "lodz", "oeuvre", "ærø"):
        assert [h[0] for h in cue_search.search_cues(c, query)] == [9.0], query
    assert cue_search.search_cues(c, "zzzz") == []
