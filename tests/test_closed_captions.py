"""Captions hidden in the picture's data: found without decoding the film, with the right words at the right time."""
import json
import re
import subprocess

import pytest

import closed_captions
import media_tools
from test_film_subtitles import films, ready  # noqa: F401 - the fixture

LINES = ((2.0, 4.0, "FIRST WORDS"), (6.0, 8.0, "SECOND"))


def parity(byte):
    return byte | 0x80 if byte.bit_count() % 2 == 0 else byte


def pairs(text):
    """The orders of a pop-on caption: start, clear, bottom row, then the letters."""
    letters = text.encode("ascii") + b"\0" * (len(text) % 2)
    return [(0x14, 0x20)] * 2 + [(0x14, 0x2e)] * 2 + [(0x14, 0x70)] * 2 + list(zip(letters[::2], letters[1::2]))


def unit(first=(0, 0), second=(0, 0)):
    """One frame's captions as a broadcast writes them, one pair for each of the two old fields."""
    return b"GA94\x03\x42\xff" + b"".join(bytes([0xfc + n, *map(parity, pair)]) for n, pair in enumerate((first, second))) + b"\xff"


@pytest.fixture(scope="module")
def broadcast(tmp_path_factory):
    folder = tmp_path_factory.mktemp("films")

    def ffmpeg(*args):
        subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-y", *map(str, args)], check=True, timeout=60)

    ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:r=25:d=10", "-c:v", "mpeg2video", "-bf", "0", "-f", "mpeg2video", folder / "plain.m2v")
    said = [(0, 0)] * 250
    for start, end, text in LINES:
        load = pairs(text)
        first = round(start * 25) - len(load)
        said[first:first + len(load) + 1] = [*load, (0x14, 0x2f)]           # the last order shows it
        said[round(end * 25)] = (0x14, 0x2c)
    frame = iter(said)
    data = re.sub(rb"\x00\x00\x01\x01", lambda found: b"\0\0\1\xb2" + unit(next(frame)) + found[0],
                  (folder / "plain.m2v").read_bytes())
    (folder / "with.m2v").write_bytes(data)
    ffmpeg("-fflags", "+genpts", "-r", "25", "-i", folder / "with.m2v", "-f", "lavfi", "-i", "sine=d=10", "-c:v", "copy", "-c:a", "mp2", folder / "Air.ts")
    ffmpeg("-i", folder / "Air.ts", "-c", "copy", folder / "Disc.mkv")
    ffmpeg("-fflags", "+genpts", "-r", "25", "-i", folder / "plain.m2v", "-c", "copy", folder / "None.mkv")
    return folder


@pytest.mark.parametrize("name", ["Air.ts", "Disc.mkv"])
def test_hidden_captions_are_offered_and_read_in_time(films, broadcast, name):  # noqa: F811
    film = broadcast / name
    row, = ready(lambda: films.tracks(film))
    assert (row["id"], row["label"], row["kind"]) == ("cc1", "Closed captions", "styled")
    rows = json.loads(ready(lambda: films.cues(film, "cc1")))
    assert [words for _a, _b, words, _top in rows] == [text for _a, _b, text in LINES]
    for (start, end, *_rest), (first, last, _text) in zip(rows, LINES):
        assert (start, end) == (pytest.approx(first, abs=0.1), pytest.approx(last, abs=0.1))


def test_a_film_without_them_offers_none(films, broadcast):  # noqa: F811
    assert ready(lambda: films.tracks(broadcast / "None.mkv")) == []


def test_letters_of_both_fields_and_nothing_from_other_data():
    assert closed_captions.letters(unit(b"Hi", b"No")) == [(1, bytes(map(parity, b"Hi"))), (2, bytes(map(parity, b"No")))]
    for silent in (unit(), b"GA94\x03", b"GA94\x03\x5f\xff\xfc", b"other data"):
        assert closed_captions.letters(silent) == []


def test_programme_data_between_the_captions_is_not_read_as_words():
    said = [(1, b"Hi"), (2, b"\x01\x03"), (2, b"My"), (1, b"yo"), (2, b" S"), (2, b"\x0f\x20"), (2, b"No"), (2, b"\x05\x01"), (2, b"XX"),
            (2, b"\x15\x2c"), (2, b"ok")]
    kept = closed_captions.spoken((0.0, field, pair) for field, pair in said)
    assert [(field, pair) for _at, field, pair in kept] == [(1, b"Hi"), (1, b"yo"), (2, b"No"), (2, b"\x15\x2c"), (2, b"ok")]


def test_frames_without_a_time_get_it_from_the_next_they_lead_to():
    none = -(1 << 63)
    #        an anchor without a time, two frames between, the next anchor, one more
    rows = [[0, none, 1, 9], [1, 1, 1, 9], [2, 2, 1, 9], [3, none, 1, 9], [4, 4, 1, 9]]
    assert closed_captions.shown_at(rows) == [3, 1, 2, 4, 4]
