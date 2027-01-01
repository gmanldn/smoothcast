"""Captions hidden in the picture's data: found without decoding the film, with the right words at the right time."""
import json
import re
import subprocess

import pytest

import closed_captions
import film_subtitles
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


@pytest.mark.parametrize("encoder", ["libx264", "libx265"])
def test_captions_in_h264_and_hevc_are_read_in_time_although_frames_stand_out_of_order(films, broadcast, tmp_path, encoder):  # noqa: F811
    """As channels and players write them today; the encoders carry a broadcast's captions over."""
    ffmpeg = media_tools.resolve_media_tool("ffmpeg")
    if "a53cc" not in subprocess.run([ffmpeg, "-hide_banner", "-h", f"encoder={encoder}"], capture_output=True, text=True, timeout=60).stdout:
        pytest.skip(f"this FFmpeg cannot write captions with {encoder}")
    film = tmp_path / "Film.mkv"
    subprocess.run([ffmpeg, "-v", "error", "-i", str(broadcast / "Air.ts"), "-map", "0:v", "-c:v", encoder, "-preset", "medium",
                    "-bf", "3", "-a53cc", "1", f"-{encoder[3:]}-params", "b-adapt=0", str(film)], check=True, capture_output=True, timeout=120)
    row, = ready(lambda: films.tracks(film))
    assert row["label"] == "Closed captions"
    rows = json.loads(ready(lambda: films.cues(film, row["id"])))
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


def order(first, second):
    return bytes([parity(first), parity(second)])


def test_two_languages_in_one_field_are_kept_apart_and_pages_of_text_are_not_captions():
    said = [order(0x14, 0x20), b"Hi", order(0x1c, 0x20), b"No", order(0x14, 0x2f), order(0x1c, 0x2a), b"xx", order(0x1c, 0x70), b"yy",
            order(0x14, 0x20), b"ok", order(0x1c, 0x25), b"si"]
    kept = [(service, pair) for _at, service, pair in closed_captions.spoken((0.0, 1, pair) for pair in said)]
    assert [pair for service, pair in kept if service == 1] == [order(0x14, 0x20), b"Hi", order(0x14, 0x2f), order(0x14, 0x20), b"ok"]
    # The second language is written with the orders of the first, which FFmpeg reads.
    assert [pair for service, pair in kept if service == 3] == [order(0x14, 0x20), b"No", order(0x14, 0x25), b"si"]


def test_a_dvd_writes_a_group_of_frames_at_once():
    def block(*pairs):
        return b"".join(b"\xff" + pair for pair in pairs)
    body = b"\0\0\1\xb2CC\x01\xf8\x9e" + block(b"Hi", b"\xa0\xa0", b"\x80\x80", b"No", b"yo") + b"\0"
    assert closed_captions.disc_letters(body) == [
        (0.0, 1, b"Hi"), (0.0, 2, b"\xa0\xa0"), (pytest.approx(1001 / 30000), 2, b"No"), (pytest.approx(2002 / 30000), 1, b"yo")]
    assert closed_captions.disc_letters(b"\0\0\1\xb2GA94") == [] == closed_captions.disc_letters(b"CC\x01\xf8")


def test_captions_of_a_dvd_are_read_from_the_film(films, tmp_path):  # noqa: F811
    """The same words as a broadcast's, a second's worth for each group of 25 frames."""
    ffmpeg = media_tools.resolve_media_tool("ffmpeg")
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30000/1001:d=9", "-c:v", "mpeg2video", "-g", "15", "-bf", "0",
                    "-sc_threshold", "1000000000", "-f", "mpeg2video", str(tmp_path / "plain.m2v")], check=True, timeout=60)
    said = [(0, 0)] * 300
    for start, end, text in LINES:
        load, rate = pairs(text), 30000 / 1001
        said[round(start * rate) - len(load):round(start * rate) + 1] = [*load, (0x14, 0x2f)]
        said[round(end * rate)] = (0x14, 0x2c)
    groups = iter(range(0, 300, 15))

    def group(found):
        n = next(groups)
        return b"\0\0\1\xb2CC\x01\xf8\x9e" + b"".join(
            b"\xff" + bytes(map(parity, pair)) + b"\xfe\x80\x80" for pair in said[n:n + 15]) + b"\0\0\1\0"
    disc = tmp_path / "Disc.m2v"
    disc.write_bytes(re.sub(rb"\x00\x00\x01\x00(?=[\x00-\xff][\x08-\x0f])", group, (tmp_path / "plain.m2v").read_bytes()))
    subprocess.run([ffmpeg, "-v", "error", "-fflags", "+genpts", "-r", "30000/1001", "-i", str(disc), "-c", "copy", str(tmp_path / "Disc.mkv")],
                   check=True, timeout=60)
    assert [row["label"] for row in ready(lambda: films.tracks(tmp_path / "Disc.mkv"))] == ["Closed captions"]
    rows = json.loads(ready(lambda: films.cues(tmp_path / "Disc.mkv", "cc1")))
    assert [(start, end, words) for start, end, words, _top in rows] == [
        (pytest.approx(start, abs=0.12), pytest.approx(end, abs=0.12), words) for start, end, words in LINES]


def test_captions_only_of_the_newer_kind_are_named_as_unreadable(films, broadcast, tmp_path):  # noqa: F811
    """A packet of the newer kind in every frame, and nothing in the two old fields."""
    newer = b"\0\0\1\xb2GA94\x03\x43\xff\xfc\x80\x80\xff\x02\x21\xfe\x41\x00\xff"
    (tmp_path / "new.m2v").write_bytes((broadcast / "plain.m2v").read_bytes().replace(b"\0\0\1\x01", newer + b"\0\0\1\x01"))
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-fflags", "+genpts", "-r", "25", "-i", str(tmp_path / "new.m2v"),
                    "-c", "copy", str(tmp_path / "New.mkv")], check=True, timeout=60)
    row, = ready(lambda: films.tracks(tmp_path / "New.mkv"))
    assert row["kind"] == "" and film_subtitles.first_choice([row], "on", ["en"]) == ""
    assert film_subtitles.unread([row]) == "The film also has subtitles that SmoothCast cannot read: Digital closed captions."
    assert film_subtitles.unread(ready(lambda: films.tracks(broadcast / "Disc.mkv"))) == ""
