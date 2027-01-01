"""Subtitles drawn as pictures: when each shows, how many there can be, and that they look as FFmpeg burns them in."""
import base64
import json
import subprocess
import sys
import threading
import time

import pytest

import film_subtitles
import media_probe_runner
import media_tools
import subtitle_pictures
from test_film_subtitles import films, ready  # noqa: F401 - the fixture
from test_headless_e2e_dlna import until
from test_tv_apps_subtitles import pgs, vobsub

HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 160
PlayResY: 90

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Sans,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,5,5,5,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def line(start, end, words, effect=""):
    return f"Dialogue: 0,0:00:{start:05.2f},0:00:{end:05.2f},Default,,0,0,0,{effect},{words}\n"


def ffmpeg(*args, cwd=None):
    return subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-y", *map(str, args)], check=True,
                          capture_output=True, timeout=60, cwd=cwd).stdout


@pytest.mark.parametrize("frames, expected", [
    ([(1, None, 1), (3, None, 0), (4, None, 1)], [[1, 3], [4, 12]]),                 # Blu-ray: ends when cleared; the last has no end
    ([(1, 2000, 1), (9, 2000, 1)], [[1, 3], [9, 11]]),                               # DVD: says how long
    ([(1, 30000, 1), (4, 30000, 1), (6, 30000, 0)], [[1, 4], [4, 6]]),               # broadcast: the next one replaces it
    ([(2, None, 0)], []),
])
def test_when_each_picture_shows(frames, expected):
    said = [{"pts_time": str(at), "start_display_time": 0, "end_display_time": 4294967295 if lasts is None else lasts, "num_rects": n}
            for at, lasts, n in frames]
    assert subtitle_pictures.spans([*said, {"pts_time": "N/A"}]) == expected


def test_a_still_line_is_one_picture_and_a_moving_one_is_many():
    events = subtitle_pictures.ass_events(HEAD + line(1, 3, "still") + line(5, 6, r"{\move(0,0,50,50)}goes") + line(8, 9, r"{\fad(200,0)}comes"))
    parts = subtitle_pictures.scenes(events, 0, 10)
    assert parts[0] == (1, 3)
    assert 10 <= sum(5 <= a < 6 for a, _b in parts) <= 14
    fading = [a for a, _b in parts if a >= 8]
    assert 2 <= len(fading) <= 5 and parts[-1][1] == 9 and max(fading) == pytest.approx(8.2)
    assert not any(3 <= a < 5 or 6 <= a < 8 for a, _b in parts)


@pytest.mark.parametrize("code, why", [("import sys; sys.stdout.write('x' * 40_000_000)", "limit"),
                                       ("import time; time.sleep(60)", "cancelled"), ("raise SystemExit(3)", "")])
def test_asking_for_the_times_has_the_limits_of_every_probe(tmp_path, monkeypatch, code, why):
    """A damaged track may make ffprobe write without end or hang; closing the room ends it at once."""
    asked, real = [], media_probe_runner._ffprobe_cancellable
    monkeypatch.setattr(media_probe_runner, "_ffprobe_cancellable", lambda args, stop, **given:
                        (asked.append(args), real([sys.executable, "-c", code], stop, **given))[1])
    programs = subtitle_pictures.Programs()
    if why == "cancelled":
        threading.Timer(0.3, programs.close).start()
    began = time.monotonic()
    with pytest.raises(subtitle_pictures.CannotDraw, match=why):
        programs.probe(["track.mks"], tmp_path)
    assert time.monotonic() - began < 15 and asked[0][-1] == "track.mks"


def test_however_busy_a_file_is_the_pictures_are_few():
    events = subtitle_pictures.ass_events(HEAD + "".join(line(n * 0.03, n * 0.03 + 5, r"{\t(\fscx200)}x") for n in range(1500)))
    parts = subtitle_pictures.scenes(events, 10, 20)
    assert len(parts) <= subtitle_pictures._MOST and parts[0][0] == 10 and parts[-1][1] == 20
    assert all(b == c for (_a, b), (c, _d) in zip(parts, parts[1:]))


@pytest.fixture(scope="module")
def drawn(tmp_path_factory):
    """A blue film with styled, Blu-ray and (in two languages) DVD subtitles beside it."""
    folder = tmp_path_factory.mktemp("films")
    ffmpeg("-f", "lavfi", "-i", "color=0x283C8C:s=160x90:r=10:d=24", "-c:v", "libx264", "-pix_fmt", "yuv444p", "-qp", "0", folder / "Film.mkv")
    (folder / "Film.en.ass").write_text(HEAD + line(1, 3, r"{\pos(40,30)\1c&H00FFFF&\1a&H80&}SIGN") + line(12, 14, "later"), encoding="utf-8")
    pgs(folder / "Film.de.sup", 2, 4)
    vobsub(folder, "Film", folder / "Film.de.sup", {"fr": 2, "it": 12})
    return folder / "Film.mkv"


def window(films, film, kind, at):  # noqa: F811
    row = next(row for row in ready(lambda: films.tracks(film)) if row["kind"] == kind)
    return json.loads(ready(lambda: films.pictures(film, row["id"], "", at)))


def flat(image, tmp_path, size="160x90"):
    """The picture laid over the film's blue, as bytes."""
    (tmp_path / "one.png").write_bytes(base64.b64decode(image))
    return ffmpeg("-f", "lavfi", "-i", f"color=0x283C8C:s={size}:d=1,format=gbrp", "-i", "one.png", "-filter_complex",
                  f"[1:v]scale={size.replace('x', ':')}[p];[0:v][p]overlay=format=gbrp", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
                  cwd=tmp_path)


def test_styled_text_looks_as_it_does_burned_in(films, drawn, tmp_path):  # noqa: F811
    answer = window(films, drawn, "styled", 2)
    assert [row[:2] for row in answer["pictures"]] == [[1, 3]] and answer["shape"] == pytest.approx(16 / 9, abs=0.01)
    mine = flat(answer["pictures"][0][2], tmp_path, "1920x1080")
    (tmp_path / "x.ass").write_bytes((drawn.parent / "Film.en.ass").read_bytes())
    burned = ffmpeg("-f", "lavfi", "-i", "color=0x283C8C:s=1920x1080:d=1,format=gbrp,setpts=PTS+2/TB,ass=x.ass:original_size=160x90",
                    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-", cwd=tmp_path)
    assert len(mine) == len(burned)
    far = sum(abs(a - b) > 24 for a, b in zip(mine[::7], burned[::7]))
    ink = sum(abs(a - b) > 24 for a, b in zip(burned[::7], (b"\x28\x3c\x8c" * (1920 * 1080))[::7]))
    assert ink > 2000 and far < ink / 50


def test_a_window_holds_only_its_own_stretch(films, drawn):  # noqa: F811
    assert [row[:2] for row in window(films, drawn, "styled", 13)["pictures"]] == [[12, 14]]
    empty = window(films, drawn, "styled", 21)
    assert empty["pictures"] == [] and (empty["from"], empty["to"]) == (20, 30)


@pytest.mark.parametrize("language, shown, hidden", [("deu", 2, 4), ("fra", 2, 6), ("ita", 12, 16)])
def test_blu_ray_and_dvd_pictures_show_when_they_should(films, drawn, tmp_path, language, shown, hidden):  # noqa: F811
    row = next(row for row in ready(lambda: films.tracks(drawn)) if row["kind"] == "picture" and row["language"] == language)
    (start, end, image), = json.loads(ready(lambda: films.pictures(drawn, row["id"], "", shown)))["pictures"]
    assert (start, end) == (pytest.approx(shown, abs=0.05), pytest.approx(hidden, abs=0.05))
    assert flat(image, tmp_path) != b"\x28\x3c\x8c" * (160 * 90)


def test_a_broadcast_that_does_not_start_at_zero_keeps_its_words_in_time(films, tmp_path):  # noqa: F811
    sup = tmp_path / "x.sup"
    pgs(sup, 5, 7)
    ffmpeg("-copyts", "-f", "lavfi", "-i", "color=navy:s=160x90:r=25:d=10", "-i", sup, "-map", "0", "-map", "1", "-c:v", "libx264", "-g", "25",
           "-c:s", "copy", "-f", "mpegts", "-mpegts_m2ts_mode", "1", tmp_path / "Air.m2ts")
    (start, end, _image), = window(films, tmp_path / "Air.m2ts", "picture", 0)["pictures"]
    assert (start, end) == (pytest.approx(5, abs=0.1), pytest.approx(7, abs=0.1))


def test_pictures_go_when_the_film_has_ended_and_words_stay(films, drawn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(film_subtitles, "PICTURES_REST", 0.3)
    window(films, drawn, "styled", 0)
    row = next(one for one in ready(lambda: films.tracks(drawn)) if one["kind"] == "styled")
    ready(lambda: films.cues(drawn, row["id"]))
    assert until(lambda: not any(key[0] == "pictures" for key in list(films._answers)))
    assert any(key[0] == "cues" for key in films._answers)
    assert window(films, drawn, "styled", 0)["pictures"]                          # and come back when asked for
