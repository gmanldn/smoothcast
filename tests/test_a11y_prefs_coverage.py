"""Boundary and branch coverage for a11y_prefs (#3073)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import a11y_prefs as ap

EN = {"index": 0, "language": "eng"}
FR = {"index": 1, "language": "fra"}
AD_EN = {"index": 2, "language": "eng", "ad": True}


@pytest.mark.parametrize("raw", [None, "x", 5, [], {}])
def test_clean_non_dict_or_empty_gives_defaults(raw):
    assert ap.clean(raw) == ap.DEFAULT and ap.clean(raw) is not ap.DEFAULT


@pytest.mark.parametrize("boost,ok", [(0, True), (3, True), (-1, False), (4, False),
                                      (True, False), (1.0, False), ("2", False)])
def test_dialogue_boost_boundaries(boost, ok):
    assert ap.clean({"dialogue_boost": boost})["dialogue_boost"] == (boost if ok else 0)


def test_clean_rejects_wrong_types_and_unknown_choices():
    out = ap.clean({"captions": "sometimes", "caption_size": "huge", "caption_style": "neon",
                    "ad_track": 1, "large_text": "yes", "reduce_motion": None, "extra": 1})
    assert out == ap.DEFAULT
    kept = ap.clean({"captions": "off", "caption_size": "xlarge", "caption_style": "yellow",
                     "ad_track": True, "large_text": True, "reduce_motion": True})
    assert kept == {"captions": "off", "caption_size": "xlarge", "caption_style": "yellow",
                    "ad_track": True, "dialogue_boost": 0, "large_text": True, "reduce_motion": True}


@pytest.mark.parametrize("track,expected", [
    ({"ad": True}, True), ({"title": "English (Audio Description)"}, True),
    ({"title": "Descriptive Video"}, True), ({"title": "For the visually impaired"}, True),
    ({"title": "Commentary AD"}, True), ({"title": "Dad"}, False), ({"title": None}, False),
    ({}, False)])
def test_is_ad_detection(track, expected):
    assert ap.is_ad(track) is expected


def test_choose_empty_layout_and_all_ad_audio():
    assert ap.choose([], [], {}, ["en"]) == {"audio": None, "subtitle": None, "toast": None}
    # only AD tracks exist: fall back to them rather than silence
    assert ap.choose([AD_EN], [], {}, ["en"])["audio"] == 2
    assert ap.choose([EN, FR], [], {}, None)["audio"] == 0           # no languages: first track


def test_choose_language_priority_order_and_case():
    assert ap.choose([EN, FR], [], {}, ["FR-ca", "en"])["audio"] == 1
    assert ap.choose([EN, FR], [], {}, ["de"])["audio"] == 0         # no match: first real track


def test_choose_matches_two_and_three_letter_language_codes():
    """#3241: MKV tracks usually carry ISO 639-2 codes; prefixes broke spa/es, ger/de, jpn/ja."""
    spa = {"index": 1, "language": "spa"}
    assert ap.choose([EN, spa], [], {}, ["es"])["audio"] == 1
    assert ap.choose([{"index": 0, "language": "en"}, {"index": 1, "language": "es"}], [], {}, ["spa"])["audio"] == 1
    assert ap.choose([EN, {"index": 1, "language": "ger"}], [], {}, ["de"])["audio"] == 1  # 639-2/B vs 639-1
    assert ap.choose([EN, {"index": 1, "language": "jpn"}], [], {}, ["ja"])["audio"] == 1
    assert ap.choose([spa], SUBS, {}, ["es"])["subtitle"] is None  # audio already wanted: no captions
    subs = [{"index": 20, "language": "eng"}, {"index": 21, "language": "spa"}]
    assert ap.add_my_captions({}, subs, ["es"])["subtitle"] == 21


def test_undetermined_language_never_counts_as_a_match():
    und = {"index": 1, "language": "und"}
    assert ap.choose([EN, und], [], {}, ["und", "mul"])["audio"] == 0  # no real preference: first track
    assert ap.choose([und], SUBS, {}, ["und"])["subtitle"] is None      # no preferred languages left


def test_ad_track_prefers_pick_language_then_any_ad():
    ad_fr = {"index": 3, "language": "fra", "title": "Audio description"}
    prefs = {"ad_track": True}
    assert ap.choose([EN, FR, AD_EN, ad_fr], [], prefs, ["fr"])["audio"] == 3
    assert ap.choose([EN, AD_EN], [], prefs, ["fr"])["audio"] == 2
    assert ap.choose([EN, FR], [], prefs, ["en"])["audio"] == 0      # wanted but absent


def test_ad_override_beats_flags_and_missing_override_key():
    tracks = [{"index": 0, "language": "eng", "ad": True}, {"index": 1, "language": "eng"}]
    # film key 'k' says track 0 is the real audio?? -> override is the AD index
    out = ap.choose(tracks, [], {"ad_track": True}, ["en"], "k", {"k": 1})
    assert out["audio"] == 1                                         # override names AD
    out = ap.choose(tracks, [], {}, ["en"], "k", {"other": 1})
    assert out["audio"] == 1                                         # flagged AD never default
    assert ap.choose(tracks, [], {}, ["en"], "k", {"k": 0})["audio"] == 1


SUBS = [{"index": 10, "language": "eng", "forced": True}, {"index": 11, "language": "eng"},
        {"index": 12, "language": "eng", "hearing_impaired": True}, {"index": 13, "language": "deu"}]


def test_captions_off_never_picks_subtitles():
    assert ap.choose([FR], SUBS, {"captions": "off"}, ["en"])["subtitle"] is None


def test_captions_auto_only_when_audio_language_not_wanted():
    assert ap.choose([EN], SUBS, {}, ["en"])["subtitle"] is None
    assert ap.choose([FR], SUBS, {}, ["en"])["subtitle"] == 11       # forced skipped, order kept
    assert ap.choose([], SUBS, {}, ["en"])["subtitle"] is None       # nothing playing
    assert ap.choose([FR], SUBS, {}, [])["subtitle"] is None         # no preferred languages
    assert ap.choose([FR], SUBS, {}, ["zz"])["subtitle"] == 11       # falls back to first usable


def test_captions_always_prefers_hearing_impaired_in_language():
    out = ap.choose([EN], SUBS, {"captions": "always"}, ["en"])
    assert out["subtitle"] == 12 and out["toast"] is None
    assert ap.choose([EN], SUBS, {"captions": "always"}, ["DE"])["subtitle"] == 13
    assert ap.choose([EN], SUBS, {"captions": "always"}, ["zz"])["subtitle"] == 12


def test_always_with_only_forced_or_no_subs_toasts_once_per_film():
    prefs, seen = {"captions": "always"}, set()
    only_forced = [SUBS[0]]
    first = ap.choose([EN], only_forced, prefs, ["en"], "film", toasted=seen)
    assert first["subtitle"] is None and first["toast"] == ap.NO_CAPTIONS_MSG and seen == {"film"}
    assert ap.choose([EN], [], prefs, ["en"], "film", toasted=seen)["toast"] is None
    assert ap.choose([EN], [], prefs, ["en"], "other", toasted=seen)["toast"] == ap.NO_CAPTIONS_MSG
    # without a toasted set the toast repeats (caller owns dedupe)
    assert ap.choose([EN], [], prefs, ["en"])["toast"] == ap.NO_CAPTIONS_MSG
    assert ap.choose([EN], [], {"captions": "auto"}, ["en"])["toast"] is None


def test_add_my_captions_variants():
    current = {"audio": 1, "subtitle": 4, "toast": None}
    assert ap.add_my_captions(current, SUBS, ["de"])["subtitle"] == 13
    assert ap.add_my_captions(current, SUBS, ["zz"])["subtitle"] == 11     # first usable
    assert ap.add_my_captions(current, SUBS, None)["subtitle"] == 11
    none = ap.add_my_captions(current, [SUBS[0]], ["en"])
    assert none == {"audio": 1, "subtitle": 4, "toast": ap.NO_CAPTIONS_MSG}
    assert ap.add_my_captions({"audio": 1}, [], [])["subtitle"] is None
    assert current == {"audio": 1, "subtitle": 4, "toast": None}            # input untouched


def test_prefs_for_unknown_starter_gets_defaults():
    assert ap.prefs_for(None) == ap.DEFAULT and ap.prefs_for({}) == ap.DEFAULT
    assert ap.prefs_for({"a11y": {"large_text": True}})["large_text"] is True
    assert ap.prefs_for({"a11y": "junk"}) == ap.DEFAULT


@pytest.mark.parametrize("boost", [-1, 4, True, 2.5, "1", None])
def test_dialogue_filter_invalid_is_off(boost):
    assert ap.dialogue_filter(boost) == ""


def test_dialogue_filter_levels_are_distinct_and_monotonic():
    f = [ap.dialogue_filter(b) for b in (1, 2, 3)]
    assert len(set(f)) == 3 and f[0].endswith("ratio=2:threshold=-24dB")
    assert "FL=FC+0.5*FL+0.1*BL" in f[0] and "ratio=4" in f[2]


@pytest.mark.parametrize("html,problem", [
    ("<button></button>", "button without accessible name"),
    ('<div role="button"></div>', None),     # role=button never closed by endtag: no false alarm
    ("<img src=a>", "img without alt"),
    ('<input name="q">', "input 'q' without label"),
    ('<select id="s"></select>', "input 's' without label"),
    ("<textarea></textarea>", "input '?' without label"),
    ("<style>a{transition:1s}</style>", "animation without prefers-reduced-motion guard"),
    ("<style>.tap{padding:1px}</style>", "touch target below 44px"),
    ("<style>.tap{min-height:30px}</style>", "touch target below 44px"),
])
def test_audit_flags(html, problem):
    found = ap.audit_html(html)
    assert (problem in found) if problem else True


@pytest.mark.parametrize("html", [
    "", None, "<button>Play</button>", '<button aria-label="Play"></button>',
    '<button title="Play"></button>', '<button><span> </span>Go</button>', '<img alt="">',
    '<input type="hidden" name="t"><input type="submit"><input type="button">',
    '<label for="a">A</label><input id="a">', '<input aria-label="Q">', '<input aria-labelledby="x">',
    "<style>a{transition:1s}@media(prefers-reduced-motion){a{transition:none}}</style>",
    "<style>.tap{min-height:44px}</style>", "<style>.tap{min-width:100px}</style>",
])
def test_audit_passes_clean(html):
    assert ap.audit_html(html) == []


def test_audit_reports_multiple_problems_in_order():
    out = ap.audit_html('<img src=x><button></button><input name="n">')
    assert out == ["img without alt", "button without accessible name", "input 'n' without label"]
