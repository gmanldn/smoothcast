"""TV apps: subtitles as text over HTTP and drawn into the picture, from real files."""
import json
import re
import struct
import subprocess
import threading


import pytest
from test_tv_apps_hls import fetch, ffmpeg, films, playlist, start  # noqa: F401 - fixture and helpers

import tv_apps_media
import tv_apps_subtitles as subtitles

SRT = ("1\n00:00:01,000 --> 00:00:03,000\n<i>Hello</i> <font color=\"red\">there</font>\n\n"
       "2\n00:00:08,000 --> 00:00:12,500\nTwo lines\nof text\n\n3\n00:00:15,000 --> 00:00:16,000\n{\\an8}Last & least\n")
ASS = subtitles.ASS_HEAD.replace("Arial,18", "Arial,40") + (
    "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\b1}Hello{\\b0}, you\\Nthere\n"
    "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}\n"
    "Dialogue: 0,0:00:08.00,0:00:12.00,Default,,0,0,0,,Second\n")


def pgs(path, when, until, width=160, height=90):
    """A Blu-ray subtitle: one white block in the lower half, from *when* to *until*."""
    def part(at, kind, body):
        return b"PG" + struct.pack(">IIBH", round(at * 90000), 0, kind, len(body)) + body

    wide, high, left, top = 60, 16, 40, 60
    drawn = (b"\x00" + bytes([0x80 | wide]) + b"\x01\x00\x00") * high       # a run of colour 1, then the end of the line
    show = struct.pack(">HHBHBBBB", width, height, 0x10, 1, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, left, top)
    hide = struct.pack(">HHBHBBBB", width, height, 0x10, 2, 0, 0, 0, 0)
    window = b"\x01" + struct.pack(">BHHHH", 0, left, top, wide, high)
    picture = struct.pack(">HBB", 0, 0, 0xC0) + (len(drawn) + 4).to_bytes(3, "big") + struct.pack(">HH", wide, high) + drawn
    path.write_bytes(part(when, 0x16, show) + part(when, 0x17, window) + part(when, 0x14, bytes([0, 0, 1, 235, 128, 128, 255]))
                     + part(when, 0x15, picture) + part(when, 0x80, b"")
                     + part(until, 0x16, hide) + part(until, 0x17, window) + part(until, 0x80, b""))


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    """Black films, so that anything drawn is easy to see."""
    folder, parts = tmp_path_factory.mktemp("clips"), tmp_path_factory.mktemp("parts")
    (parts / "a.srt").write_text(SRT, encoding="utf-8")
    (parts / "a.ass").write_text(ASS, encoding="utf-8")
    pgs(parts / "a.sup", 8, 12)
    black = ["-f", "lavfi", "-i", "color=black:s=160x90:r=25:d=20", "-f", "lavfi", "-i", "sine=d=20:r=48000"]
    made = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", 50, "-c:a", "flac"]     # no padding, so times are exact
    ffmpeg(*black, "-i", parts / "a.srt", "-i", parts / "a.ass", "-itsoffset", 8, "-i", parts / "a.sup", "-map", 0, "-map", 1, "-map", 2, "-map", 3,
           "-map", 4, *made, "-c:s:0", "copy", "-c:s:1", "copy", "-c:s:2", "copy", "-metadata:s:s:0", "language=eng", folder / "inside.mkv")
    ffmpeg("-i", folder / "inside.mkv", "-map", "0:v", "-map", "0:a", "-map", "0:s:0", "-c:v", "copy", "-c:a", "aac", "-c:s", "mov_text", folder / "text.mp4")
    ffmpeg("-i", folder / "inside.mkv", "-map", "0:v", "-map", "0:a", "-c:v", "copy", "-c:a", "aac", folder / "beside.mp4")
    russian = SRT.replace("Hello", "Привет, как твои дела сегодня").replace("Two lines", "Мы все здесь и ждём тебя")
    (folder / "beside.ru.srt").write_bytes(russian.encode("cp1251"))
    (folder / "beside.en.srt").write_bytes(("\ufeff" + SRT).encode("utf-16-le"))
    (folder / "beside.de.vtt").write_text("WEBVTT\n\nNOTE not shown\n\nfirst\n01:01.500 --> 01:02.000 line:0\nGrüße\n\nNOTE nor this\n",
                                          encoding="utf-8")
    return folder


def ask(films, name, index, rest, token=None):  # noqa: F811
    ident = films.items[name].id
    more = {} if token is None else {"token": token}
    return films.call("GET", f"/Videos/{ident}/{ident}/Subtitles/{index}/{rest}", **more)


def number(films, name, codec, language=""):  # noqa: F811
    found = tv_apps_media.media(films.service, films.items[name])
    return next(t.index for t in found.tracks if t.kind == "Subtitle" and t.codec.lower() == codec
                and language in ("", t.info.get("Language")))


def test_a_track_inside_comes_in_every_format(films):  # noqa: F811
    index = number(films, "inside", "subrip")
    status, headers, body = ask(films, "inside", index, "0/Stream.vtt")
    assert (status, headers["Content-Type"]) == (200, "text/vtt")
    assert body.decode() == ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<i>Hello</i> there\n\n00:00:08.000 --> 00:00:12.500\nTwo lines\n"
                             "of text\n\n00:00:15.000 --> 00:00:16.000\nLast & least\n")
    rows = json.loads(ask(films, "inside", index, "0/Stream.js")[2])["TrackEvents"]
    assert rows[0] == {"Id": "1", "Text": "<i>Hello</i> there", "StartPositionTicks": 10_000_000, "EndPositionTicks": 30_000_000}
    assert ask(films, "inside", index, "0/Stream.subrip")[1]["Content-Type"] == "application/x-subrip"
    assert b"Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\i1}Hello{\\i0} there" in ask(films, "inside", index, "0/Stream.ass")[2]
    styled = number(films, "inside", "ass")
    assert ask(films, "inside", styled, "0/Stream.ass")[2].count(b"{\\p1}") == 1             # left as it was written
    assert [c.text for c in subtitles.cues(ask(films, "inside", styled, "Stream.srt")[2].decode(), "subrip")] == ["Hello, you\nthere", "Second"]
    assert b"Two lines" in ask(films, "text", number(films, "text", "mov_text"), "0/Stream.srt")[2]


@pytest.mark.parametrize("language, first", [("rus", "<i>Привет, как твои дела сегодня</i> there"), ("eng", "<i>Hello</i> there"),
                                             ("deu", "Grüße")])
def test_a_file_beside_the_film_is_read_in_its_own_encoding(films, language, first):  # noqa: F811
    codec = "webvtt" if language == "deu" else "subrip"
    rows = json.loads(ask(films, "beside", number(films, "beside", codec, language), "0/Stream.js")[2])["TrackEvents"]
    assert rows[0]["Text"] == first and (language != "deu" or len(rows) == 1)


def test_a_blank_line_inside_a_subtitle_does_not_end_it_early():
    text = "1\n00:00:01,000 --> 00:00:03,000\nAbove\n\nbelow\n\n2\n00:00:04,000 --> 00:00:05,000\nNext\n"
    rows = subtitles.cues(subtitles.convert(text, "subrip", "webvtt"), "webvtt")
    assert [" ".join(c.text.split()) for c in rows] == ["Above below", "Next"]


def test_a_part_of_the_film_counts_from_where_it_starts(films):  # noqa: F811
    index = number(films, "inside", "subrip")
    times = r"\d\d:\d\d:\d\d\.\d{3}"
    later = ask(films, "inside", index, "100000000/Stream.vtt")[2].decode()
    assert re.findall(f"({times}) --> ({times})", later) == [("00:00:00.000", "00:00:02.500"), ("00:00:05.000", "00:00:06.000")]
    kept = ask(films, "inside", index, "Stream.vtt?copyTimestamps=true&addVttTimeMap=true&startPositionTicks=100000000"
                                       "&endPositionTicks=140000000")[2].decode()
    assert re.findall(f"({times}) --> ({times})", kept) == [("00:00:08.000", "00:00:12.500")]
    assert "X-TIMESTAMP-MAP=MPEGTS:900000,LOCAL:00:00:00.000" in kept


def test_who_may_read_subtitles_and_what_is_refused(films):  # noqa: F811
    index = number(films, "inside", "subrip")
    answer, _ = start(films, "inside")
    play = f"playSessionId={answer['PlaySessionId']}"
    assert ask(films, "inside", index, "0/Stream.vtt", token="")[0] == 401
    assert ask(films, "inside", index, f"0/Stream.vtt?{play}", token="")[0] == 200
    assert ask(films, "beside", 0, f"0/Stream.vtt?{play}", token="")[0] == 401                 # another film's
    assert ask(films, "inside", index, f"subtitles.m3u8?{play}", token="")[0] == 401
    assert ask(films, "inside", index, "0/Stream.exe")[0] == 400
    assert ask(films, "inside", number(films, "inside", "pgssub"), "0/Stream.vtt")[0] == 400
    for wrong in (0, 99, "x", "-1"):            # the picture, nothing, not a number
        assert ask(films, "inside", wrong, "0/Stream.vtt")[0] == 404


def test_the_tracks_are_taken_out_of_a_film_once(films, monkeypatch):  # noqa: F811
    index, other = number(films, "inside", "subrip"), number(films, "inside", "ass")
    third, runs, real = number(films, "text", "mov_text"), [], subtitles.Texts._extract
    monkeypatch.setattr(subtitles.Texts, "_extract", lambda *args: (runs.append(1), real(*args))[1])
    answers = []
    askers = [threading.Thread(target=lambda: answers.append(ask(films, "inside", index, "0/Stream.srt")[2])) for _ in range(4)]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(20)
    ask(films, "inside", other, "0/Stream.ass")
    assert len(runs) == 1 and len(answers) == 4 and len(set(answers)) == 1
    monkeypatch.setattr(subtitles, "KEPT_FILMS", 1)
    ask(films, "text", third, "0/Stream.srt")
    assert len(list(films.cache.rglob("tv-apps-text/*"))) == 1


def test_a_text_that_cannot_be_read_is_not_found(films):  # noqa: F811
    index, path = number(films, "beside", "subrip", "eng"), films.clips / "beside.en.srt"
    whole = path.read_bytes()
    path.write_bytes(b"")
    try:
        assert ask(films, "beside", index, "0/Stream.vtt")[0] == 404
    finally:
        path.write_bytes(whole)


def test_playlist_players_get_the_subtitles_as_a_playlist(films):  # noqa: F811
    profile = {"TranscodingProfiles": [{"Type": "Video", "Protocol": "hls", "Container": "mp4", "VideoCodec": "h264", "AudioCodec": "aac"}],
               "SubtitleProfiles": [{"Format": "vtt", "Method": "Hls"}]}
    index = number(films, "inside", "subrip")
    _, _, data = films.call("POST", f"/Items/{films.items['inside'].id}/PlaybackInfo", {"DeviceProfile": profile, "SubtitleStreamIndex": index})
    source = json.loads(data)["MediaSources"][0]
    assert next(s for s in source["MediaStreams"] if s["Index"] == index)["DeliveryMethod"] == "Hls"
    master = films.call("GET", source["TranscodingUrl"], token="")[2].decode()
    assert 'SUBTITLES="subs"' in master and master.count("#EXT-X-MEDIA:TYPE=SUBTITLES") == 2           # not the pictures
    chosen = next(line for line in master.splitlines() if "DEFAULT=YES" in line)
    base = source["TranscodingUrl"].rsplit("/", 1)[0]
    link = re.search('URI="([^"]+)"', chosen)[1]
    parts = [line for line in films.call("GET", f"{base}/{link}", token="")[2].decode().splitlines() if not line.startswith("#")]
    text = films.call("GET", f"{base}/{link.rsplit('/', 1)[0]}/{parts[0]}", token="")[2].decode()
    assert "MPEGTS:0,LOCAL" in text and "Two lines" in text         # these segments start at zero


def brightness(data):
    """{second: brightest point} of a stream's pictures."""
    told = subprocess.run(["ffmpeg", "-v", "error", "-copyts", "-i", "-", "-vf", "signalstats,metadata=print:key=lavfi.signalstats.YMAX:file=-",
                           "-an", "-f", "null", "-"], input=data, capture_output=True, check=True, timeout=30).stdout.decode()
    return {round(float(at), 2): float(value) for at, value in re.findall(r"pts_time:([\d.]+)\n.*?YMAX=([\d.]+)", told)}


@pytest.mark.parametrize("name, codec, shown", [("inside", "subrip", (8, 12.5)), ("inside", "ass", (8, 12)), ("inside", "pgssub", (8, 12)),
                                                ("text", "mov_text", (8, 12.5)), ("beside", "webvtt", None), ("beside", "subrip", (8, 12.5))])
def test_an_app_that_shows_no_subtitles_gets_them_in_the_picture(films, name, codec, shown):  # noqa: F811
    _, url = start(films, name, SubtitleStreamIndex=number(films, name, codec))
    head, links, lengths = playlist(films, url)
    init, seen = fetch(films, head), {}
    # The middle first: after a jump into it, a subtitle already on the screen must be there too.
    for at in [3, 2, 1, 4]:
        seen.update(brightness(init + fetch(films, links[at])))
    assert min(seen) == pytest.approx(sum(lengths[:1]), abs=0.05) and max(seen) > sum(lengths[:5]) - 0.1
    for when, light in seen.items():
        if shown and shown[0] + 0.05 < when < shown[1] - 0.05:
            assert light > 100, when
        elif 3.1 < when < 14.9 and (shown is None or when < shown[0] - 0.05 or when > shown[1] + 0.05):
            assert light < 40, when


def test_single_stream_apps_get_them_drawn_in_too(films):  # noqa: F811
    _, url = start(films, "inside", "ts", "http", SubtitleStreamIndex=number(films, "inside", "subrip"), StartTimeTicks=60_000_000)
    seen = brightness(films.call("GET", url, token="")[2])
    first = min(seen)
    assert seen[min(seen, key=lambda when: abs(when - first - 3))] > 100 and seen[first] < 40      # shown at 8, from 6


def test_chapters_are_kept_from_the_probe(films, tmp_path):  # noqa: F811
    words = tmp_path / "chapters.txt"
    words.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=5000\ntitle=One\n"
                     "[CHAPTER]\nTIMEBASE=1/1000\nSTART=5000\nEND=20000\ntitle=Two\n", encoding="utf-8")
    ffmpeg("-i", films.clips / "beside.mp4", "-i", words, "-map_metadata", 1, "-c", "copy", tmp_path / "marked.mkv")
    found = tv_apps_media._probe(tmp_path / "marked.mkv")["chapters"]
    assert [(float(c["start_time"]), c["tags"]["title"]) for c in found] == [(0.0, "One"), (5.0, "Two")]
