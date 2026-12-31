from dataclasses import replace
import random
import string
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import lyrics_sync as ly

LRC = """[ar: Band]
[ti:Song]
[00:12.00]First line
[00:17.50]Second <00:17.50>Se<00:18.00>cond <00:18.50>word
[00:05.00][01:30.00]Chorus
garbage line
[bad:xx]
[99:99.99]Late
"""


def test_parse_sorted_repeated_stamps_metadata_and_malformed_skipped():
    p = ly.parse(LRC)
    assert p["synced"] and p["meta"]["ar"] == "Band"
    assert [(line["t"], line["text"]) for line in p["lines"]] == [(5.0, "Chorus"), (12.0, "First line"), (17.5, "Second Second word"),
                                                         (90.0, "Chorus"), (6039.99, "Late")]      # prefix text kept; garbage/[bad:xx] dropped


def test_enhanced_word_timing():
    p = ly.parse("[00:17.50]<00:17.50>Se<00:18.00>cond <00:18.50>word")
    assert p["lines"][0]["text"] == "Second word"
    assert [(w["t"], w["text"]) for w in p["lines"][0]["words"]] == [(17.5, "Se"), (18.0, "cond "), (18.5, "word")]
    assert ly.current(p, 18.1) == {"line": 0, "word": 1} and ly.current(p, 18.6)["word"] == 2


def test_current_line_before_first_between_and_after_last_with_offset():
    p = ly.parse("[00:10.00]a\n[00:20.00]b")
    assert ly.current(p, 5) == {"line": None, "word": None}
    assert ly.current(p, 10)["line"] == 0 and ly.current(p, 19.9)["line"] == 0 and ly.current(p, 20)["line"] == 1 and ly.current(p, 999)["line"] == 1
    assert ly.current(p, 18, offset=2.0)["line"] == 1 and ly.current(p, 18, offset=99)["line"] == 1   # offset clamped to +-5
    assert ly.current(p, 14, offset=-5)["line"] is None


def test_unsynced_text_is_static_and_empty_is_safe():
    p = ly.parse("Just words\nmore words")
    assert not p["synced"] and [line["text"] for line in p["lines"]] == ["Just words", "more words"] and ly.current(p, 3) == {"line": None, "word": None}
    assert ly.parse("") == {"synced": False, "lines": [], "meta": {}} and ly.parse(None)["lines"] == []


def test_offset_tag_and_long_line_and_line_cap():
    assert ly.parse("[offset:+500]\n[00:10.00]x")["lines"][0]["t"] == 9.5  # the format: + is sooner
    assert len(ly.parse("[00:01.00]" + "a" * 5000)["lines"][0]["text"]) == ly.MAX_LINE_CHARS
    assert len(ly.parse("\n".join(f"[00:{i % 60:02d}.00]l{i}" for i in range(9000)))["lines"]) <= ly.MAX_LINES


def test_fuzz_never_raises_and_stays_sorted():
    rnd = random.Random(3)
    alphabet = string.printable + "[]<>:.éあ"
    for _ in range(300):
        s = "".join(rnd.choice(alphabet) for _ in range(rnd.randrange(0, 200)))
        p = ly.parse(s)
        if p["synced"]:
            t = [line["t"] for line in p["lines"]]
            assert t == sorted(t)
        ly.current(p, rnd.uniform(-5, 500), rnd.uniform(-20, 20))


def test_sidecar_language_preference_and_offsets_persist(tmp_path):
    names = ["Song.lrc", "Song.fr.lrc", "Other.lrc"]
    assert ly.pick_sidecar(names, "Song", "fr") == "Song.fr.lrc" and ly.pick_sidecar(names, "Song", "en") == "Song.lrc"
    assert ly.pick_sidecar(["Song.de.lrc"], "Song", "en") == "Song.de.lrc" and ly.pick_sidecar(["x.lrc"], "Song") is None
    o = ly.Offsets(tmp_path / "o.json")
    assert o.set("qh:1", 2.5) == 2.5 and o.set("qh:2", 99) == 5.0
    assert ly.Offsets(tmp_path / "o.json").get("qh:1") == 2.5 and ly.Offsets(tmp_path / "o.json").get("qh:2") == 5.0
    o.set("qh:1", 0)
    assert ly.Offsets(tmp_path / "o.json").get("qh:1") == 0.0


RECORDING = "sha256:" + "a" * 64
LYRIC = "Café tonight! Café tonight!"


def word_pass(model="model-a@v1", delta=0.0):
    return ly.WordPass(RECORDING, ly.lyric_revision(LYRIC), model, tuple(
        ly.TimedWord(text, start + delta, end + delta, 0.9)
        for text, start, end in [(" CAFE\u0301", 0.2, 0.7), ("tonight", 1.0, 1.4),
                                 ("café", 5.0, 5.6), ("tonight", 6.1, 7.5)]))


def test_word_agreement_preserves_authored_words_and_primary_timing():
    first = word_pass()
    result = ly.verify_word_agreement(RECORDING, LYRIC, 10, first, word_pass("model-b", 0.1))
    assert result.agreed
    assert [w.text for w in result.words] == LYRIC.split()
    assert [(w.start, w.end) for w in result.words] == [(w.start, w.end) for w in first.words]
    assert result.max_onset_delta == pytest.approx(0.1)
    assert result.max_end_delta == pytest.approx(0.1)


@pytest.mark.parametrize("damage,reason", [
    ("recording", "recording_mismatch"), ("revision", "revision_mismatch"),
    ("same_model", "model_identity"), ("missing", "lexical_mismatch"),
    ("extra", "lexical_mismatch"), ("reordered", "lexical_mismatch"),
    ("accent", "lexical_mismatch"), ("overlap", "invalid_timing"),
    ("nan", "invalid_timing"), ("weak", "weak_evidence"),
    ("outside", "invalid_timing"), ("offset", "boundary_disagreement"),
    ("onset", "boundary_disagreement"),
])
def test_word_agreement_abstains_on_bad_or_conflicting_evidence(damage, reason):
    first, second = word_pass(), word_pass("model-b")
    words = list(second.words)
    if damage == "recording":
        second = replace(second, recording="sha256:" + "b" * 64)
    elif damage == "revision":
        second = replace(second, revision=ly.lyric_revision(LYRIC + "\n"))
    elif damage == "same_model":
        second = replace(second, model=first.model.upper())
    elif damage == "missing":
        words.pop()
    elif damage == "extra":
        words.append(ly.TimedWord("yeah", 8, 9, 0.99))
    elif damage == "reordered":
        words[0] = replace(words[0], text="tonight")
    elif damage == "accent":
        words[0] = replace(words[0], text="cafe")
    elif damage == "overlap":
        words[1] = replace(words[1], start=0.5)
    elif damage == "nan":
        words[0] = replace(words[0], end=float("nan"))
    elif damage == "weak":
        words[0] = replace(words[0], probability=0.69)
    elif damage == "outside":
        words[-1] = replace(words[-1], end=11)
    elif damage == "offset":
        words[-1] = replace(words[-1], end=8)
    elif damage == "onset":
        words[-1] = replace(words[-1], start=6.5)
    result = ly.verify_word_agreement(RECORDING, LYRIC, 10, first, replace(second, words=tuple(words)))
    assert not result.agreed and result.reason == reason and not result.words


def test_lyric_revision_is_exact_and_bounded():
    assert ly.lyric_revision(LYRIC) != ly.lyric_revision(LYRIC + "\n")
    assert ly.lyric_revision(" ") is None
    assert ly.lyric_revision("é" * ly.MAX_BYTES) is None
    assert ly.lyric_revision("\ud800") is None


@pytest.mark.parametrize("lyrics,expected", [
    ("我爱唱歌", "unsupported_segmentation"),
    ("歌を歌う", "unsupported_segmentation"),
    ("うたいます", "unsupported_segmentation"),
    ("カラオケ", "unsupported_segmentation"),
    ("ร้องเพลง", "unsupported_segmentation"),
    ("ຮ້ອງເພງ", "unsupported_segmentation"),
    ("ច្រៀងចម្រៀង", "unsupported_segmentation"),
    ("သီချင်းဆို", "unsupported_segmentation"),
    ("གླུ་གཞས", "unsupported_segmentation"),
    ("Sing 東京 tonight", "unsupported_segmentation"),
    ("\U00020000歌", "unsupported_segmentation"),
    ("Sing café tonight!", "agreement"),
    ("أغني الآن", "agreement"),
    ("אני שר", "agreement"),
    ("노래를 불러요", "agreement"),
    ("मैं गाता हूँ", "agreement"),
    ("Я пою", "agreement"),
])
def test_word_agreement_requires_supported_segmentation(lyrics, expected):
    words = tuple(ly.TimedWord(token, i, i + 0.5, 0.99) for i, token in enumerate(lyrics.split()))
    revision = ly.lyric_revision(lyrics)
    first = ly.WordPass(RECORDING, revision, "model-a", words)
    second = ly.WordPass(RECORDING, revision, "model-b", words)
    result = ly.verify_word_agreement(RECORDING, lyrics, 20, first, second)
    assert result.reason == expected
    if expected == "agreement":
        assert result.words == words
    else:
        assert not result.agreed and not result.words
        assert result.max_onset_delta is None and result.max_end_delta is None
