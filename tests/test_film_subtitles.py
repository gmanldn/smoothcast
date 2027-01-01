"""A film's own subtitles for the room's web players: the list, the words, the first choice."""
import json
import os
import subprocess

import pytest

import film_subtitles
import media_tools
import portal_local_preview_http

SRT = ("1\n00:00:01,000 --> 00:00:03,000\n{\\an8}<i>Up</i> <font color=\"red\">here</font> & there\n\n"
       "2\n00:00:05,000 --> 00:00:06,500\nTwo lines\nof text\n\n")
HEBREW = "1\n00:00:01,000 --> 00:00:03,000\nשלום\n\n"


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    """One picture-only film with an English track of its own and three files beside it."""
    folder, parts = tmp_path_factory.mktemp("films"), tmp_path_factory.mktemp("parts")
    (parts / "a.srt").write_text(SRT, encoding="utf-8")
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x36:r=5:d=8",
                    "-i", str(parts / "a.srt"), "-map", "0", "-map", "1", "-c:v", "libx264", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", "-disposition:s:0", "default", str(folder / "Film.mkv")], check=True, timeout=60)
    (folder / "Film.fr.srt").write_text(SRT.replace("Two", "Deux"), encoding="utf-8")
    (folder / "Film.fr.forced.srt").write_text(SRT, encoding="utf-8")
    (folder / "Film.he.srt").write_bytes(HEBREW.encode("cp1255"))
    return folder / "Film.mkv"


@pytest.fixture
def films(tmp_path):
    service = film_subtitles.FilmSubtitles(tmp_path / "kept")
    yield service
    service.close()


def ready(ask):
    """Ask as the page does, until the background work has an answer."""
    for _ in range(40):
        found = ask()
        if found is not None:
            return found
    pytest.fail("no answer")


def test_the_list_names_every_track_without_naming_files(films, film):
    rows = ready(lambda: films.tracks(film))
    assert [(row["label"], row["forced"], row["beside"]) for row in rows] == [
        ("French · Forced · file beside the film", True, True), ("French · file beside the film", False, True),
        ("Hebrew · file beside the film", False, True), ("English", False, False)]
    assert "Film" not in json.dumps(rows)


def test_the_words_keep_their_lines_place_and_simple_marks(films, film):
    inside = next(row["id"] for row in ready(lambda: films.tracks(film)) if not row["beside"])
    cues = json.loads(ready(lambda: films.cues(film, inside)))
    assert cues == [[1.0, 3.0, "<i>Up</i> here & there", 1], [5.0, 6.5, "Two lines\nof text", 0]]


def test_a_person_can_say_which_writing_a_file_is_in(films, film):
    hebrew = next(row["id"] for row in ready(lambda: films.tracks(film)) if row["language"] == "heb")
    assert json.loads(ready(lambda: films.cues(film, hebrew, "cp1255")))[0][2] == "שלום"
    assert json.loads(ready(lambda: films.cues(film, hebrew, "cp1251")))[0][2] != "שלום"


def test_a_changed_file_is_read_again_and_a_missing_track_is_refused(films, film):
    beside = film.with_name("Film.de.srt")
    beside.write_text(SRT, encoding="utf-8")
    try:
        german = next(row["id"] for row in ready(lambda: films.tracks(film)) if row["language"] == "deu")
        assert json.loads(ready(lambda: films.cues(film, german)))[1][2] == "Two lines\nof text"
        before = beside.stat().st_mtime_ns
        beside.write_text(SRT.replace("Two", "Drei"), encoding="utf-8")
        os.utime(beside, ns=(before + 10**9, before + 10**9))    # file times are what tells one version from the next
        assert json.loads(ready(lambda: films.cues(film, german)))[1][2] == "Drei lines\nof text"
    finally:
        beside.unlink()
    with pytest.raises(film_subtitles.SubtitlesUnavailable):
        ready(lambda: films.cues(film, german))


def test_a_film_that_is_gone_says_so(films, tmp_path):
    with pytest.raises(film_subtitles.SubtitlesUnavailable):
        films.tracks(tmp_path / "gone.mkv")


def row(name, language="", **kind):
    return {"id": name, "language": language, "default": False, "forced": False, "beside": False, "kind": "text", **kind}


@pytest.mark.parametrize("rows, mode, preferred, first", [
    ([row("plain", "eng")], "auto", (), ""),                                     # nobody asked for it
    ([row("plain", "eng")], "auto", ("en",), "plain"),
    ([row("marked", "eng", default=True), row("signs", "eng", forced=True)], "auto", (), "marked"),
    ([row("signs", "eng", forced=True)], "auto", (), "signs"),
    ([row("marked", "eng", default=True), row("file", "fra", beside=True)], "auto", (), "file"),
    ([row("marked", "eng", default=True), row("file", "fra", beside=True)], "auto", ("en",), "marked"),
    ([row("marked", "eng", default=True), row("file", "fra", beside=True)], "embedded", (), "marked"),
    ([row("marked", "eng", default=True), row("file", "fra", beside=True)], "off", ("en",), ""),
    ([row("unreadable", "eng", default=True, kind="")], "auto", (), ""),
    ([row("picture", "eng", default=True, kind="picture")], "auto", (), "picture"),
    ([row("picture", "eng", kind="picture"), row("words", "eng")], "auto", ("en",), "words"),
    ([], "auto", ("en",), ""),
])
def test_what_shows_before_anyone_chooses(rows, mode, preferred, first):
    assert film_subtitles.first_choice(rows, mode, preferred) == first


def test_top_lines_in_webvtt_and_entities():
    text = "WEBVTT\n\n00:01.000 --> 00:02.000 line:0\nA &amp; B\n\n00:03.000 --> 00:04.000 line:90%\nlow\n\n00:05.000 --> 00:06.000 line:10%\nhigh\n"
    assert [(cue[2], cue[3]) for cue in film_subtitles.cue_rows(text, "webvtt")] == [("A & B", 1), ("low", 0), ("high", 1)]


def test_a_closed_room_reads_no_more_films():
    service = portal_local_preview_http.Renditions()
    first = service.subtitles()
    assert first is not None and service.subtitles() is first
    service.close()
    assert service.subtitles() is None


def test_webvtt_keeps_simple_marks_and_makes_everything_else_harmless():
    rows = [[0.0, 1.5, "<i>Up</i> & <img src=x>", 1], [3661.25, 3662.0, "two\nlines", 0]]
    assert film_subtitles.webvtt(rows) == (
        "WEBVTT\n\n00:00:00.000 --> 00:00:01.500 line:0\n<i>Up</i> &amp; &lt;img src=x&gt;\n"
        "\n01:01:01.250 --> 01:01:02.000\ntwo\nlines\n")
