"""#10670: the full-length playlist, its server and the clock that goes with it."""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

import hls_timeline
import server
import streamer
from cast_receiver_port import CastReceiverPort
from headless_position import StreamClock

TOKEN = "a" * 32


@pytest.mark.parametrize(("duration", "offset", "speed", "count", "first", "last"), [
    # What FFmpeg 7.1 wrote for these, at 23.976, 25 and 50 fps.
    (61.321, 0, 1, 31, 0, 1.321), (61.321, 10, 1, 31, 5, 1.321), (61.321, 13.37, 1, 31, 6, 1.321),
    (61.321, 0, 1.5, 21, 0, 0.881), (61.321, 0, 0.75, 41, 0, 1.761),
    (60.1, 0, 1, 30, 0, 2.0),  # a sliver may never be written: waiting for it would hang the end
])
def test_the_list_covers_the_film_and_nothing_more(duration, offset, speed, count, first, last):
    timeline = hls_timeline.plan(duration, offset, speed)
    lines = timeline.playlist(TOKEN).decode().splitlines()
    lengths = [float(line[8:-1]) for line in lines if line.startswith("#EXTINF:")]
    assert (len(lengths), timeline.first) == (count, first)
    assert lengths[-1] == pytest.approx(last, abs=0.001) and set(lengths[:-1]) == {2.0}
    assert lines[-1] == "#EXT-X-ENDLIST" and "#EXT-X-PLAYLIST-TYPE:VOD" in lines


@pytest.mark.parametrize("duration", [None, True, 0, 1.5, float("nan"), float("inf"), 1e9])
def test_an_unknown_length_keeps_the_live_stream(duration):
    assert hls_timeline.plan(duration, 0.0, 1.0) is None


def test_only_a_film_with_a_known_grid_gets_it(monkeypatch, tmp_path):
    def film(**changes):
        return streamer.MediaInfo(**{"path": tmp_path / "film.mkv", "duration": 100.0,
                                     "video_stream_index": 0, "width": 640, "height": 360, **changes})
    session = streamer.Session()
    monkeypatch.setattr(streamer, "_may_still_be_arriving", lambda path: path.suffix == ".partial")
    ask = lambda media, copied=False: session._plan_timeline(media, 0.0, 1.0, copied=copied)  # noqa: E731
    assert ask(film()) is None, "only an owner that maps the clock asks for it"
    session.full_length = True
    assert ask(film()).count == 50
    assert ask(film(), copied=True) is None
    assert ask(film(path=tmp_path / "film.partial")) is None


@pytest.fixture
def served(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "SEGMENT_WAIT", 1.0)
    server.write_policy(tmp_path, server.AccessPolicy(token=TOKEN, timeline=hls_timeline.Timeline(100.0, 5)))
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def encode(*indexes):
        for index in indexes:
            (tmp_path / f"segment-{TOKEN}-{index:05d}.ts").write_bytes(b"segment %d" % index)
        (tmp_path / f"movie-{TOKEN}.m3u8").write_text(
            "#EXTM3U\n" + "".join(f"#EXTINF:2.0,\nsegment-{TOKEN}-{i:05d}.ts\n" for i in indexes))

    def get(name):
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/{name}", timeout=5) as reply:
            return reply.read()
    try:
        yield SimpleNamespace(root=tmp_path, encode=encode, get=get)
    finally:
        httpd.shutdown()
        httpd.server_close()


def segment(index):
    return f"segment-{TOKEN}-{index:05d}.ts"


def test_the_tv_reads_the_whole_length_while_only_a_window_exists(served):
    served.encode(0, 1)
    assert served.get(f"movie-{TOKEN}.m3u8").count(b"#EXTINF") == 50
    assert served.get(segment(6)) == b"segment 1"  # joined at 10 s: the film's sixth is the encoder's first


@pytest.mark.parametrize(("sound", "codecs"), [(True, "avc1.640029,mp4a.40.2"), (False, "avc1.640029")])
def test_a_tv_is_told_the_codecs_so_it_need_not_read_the_first_segment(served, sound, codecs):
    timeline = hls_timeline.Timeline(100.0, 5, sound)
    server.write_policy(served.root, server.AccessPolicy(token=TOKEN, timeline=timeline))
    assert server.load_policy(served.root).timeline == timeline
    lines = served.get(f"movie-{TOKEN}.m3u8").decode().splitlines()
    assert lines[-2].startswith("#EXT-X-STREAM-INF:BANDWIDTH=")
    assert f'CODECS="{codecs}"' in lines[-2] and "CLOSED-CAPTIONS=NONE" in lines[-2]
    assert lines[-1] == f"film-{TOKEN}.m3u8"
    assert served.get(lines[-1]) == timeline.playlist(TOKEN)


@pytest.mark.parametrize("record", [[100.0, 5], [100.0, 5, None], [100.0, 5, 1], [100.0, 5, "yes"]])
def test_sound_that_is_not_known_is_not_promised(served, record):
    timeline = hls_timeline.parse(record)
    assert (timeline.total, timeline.first, timeline.sound) == (100.0, 5, None)
    server.write_policy(served.root, server.AccessPolicy(token=TOKEN, timeline=timeline))
    assert served.get(f"movie-{TOKEN}.m3u8") == timeline.playlist(TOKEN)


@pytest.mark.parametrize("record", [None, [], [100.0], [100.0, 5, True, 0], [True, 5, True], [100.0, 50, True]])
def test_a_damaged_record_is_no_timeline(record):
    assert hls_timeline.parse(record) is None


def test_the_full_list_is_served_for_the_current_cast_only():
    assert server.public_resource(f"/film-{TOKEN}.m3u8", TOKEN)
    for path in (f"/film-{'b' * 32}.m3u8", "/film.m3u8", f"/film-{TOKEN}.m3u8/..", f"/film-{TOKEN}.ts"):
        assert not server.public_resource(path, TOKEN), path
    assert not server.public_resource(f"/film-{TOKEN}.m3u8")


@pytest.mark.parametrize("quality", sorted(streamer.QUALITY_QP))
@pytest.mark.parametrize("software", [True, False])
def test_the_named_video_codec_is_the_one_every_encoder_is_asked_for(quality, software):
    args = streamer.Session()._codec_args(quality, software)
    asked = dict(zip(args, args[1:]))
    assert (asked["-profile:v"], asked["-level:v"]) == ("high", "4.1")
    assert hls_timeline.VIDEO_CODEC == f"avc1.64{0:02x}{41:02x}"


def test_a_segment_still_being_written_is_waited_for_not_refused(served):
    served.encode(0)
    (served.root / segment(1)).write_bytes(b"half")  # on disk, not finished: not listed yet
    threading.Timer(0.4, lambda: served.encode(0, 1)).start()
    started = time.monotonic()
    assert served.get(segment(6)) == b"segment 1"
    assert time.monotonic() - started >= 0.3


@pytest.mark.parametrize("index", [2, 40, 50])  # before the join, far ahead, past the end
def test_a_segment_that_never_comes_is_refused_after_the_wait(served, index):
    served.encode(0)
    with pytest.raises(urllib.error.HTTPError) as refused:
        served.get(segment(index))
    assert refused.value.code == 404


def test_the_clock_reads_film_time_from_a_full_length_stream():
    clock = StreamClock()
    clock.start(40.0, 200.0, 2.0, origin=0.0)
    clock.observe({"player_state": "PLAYING", "current_time": 30.0}, True)
    assert clock.value() == 60.0
    assert clock.stream_time(80.0) == 40.0 and clock.encoder_time(80.0) == 20.0
    clock.start(40.0, 200.0, 2.0)  # a live stream still counts from where it was joined
    clock.observe({"player_state": "PLAYING", "current_time": 10.0}, True)
    assert clock.value() == 60.0 and clock.stream_time(80.0) == 20.0


@pytest.fixture
def playing(monkeypatch):
    port = CastReceiverPort("127.0.0.1:1", session_factory=lambda: None)
    now = [100.0]
    monkeypatch.setattr("cast_receiver_port.time.monotonic", lambda: now[0])
    progress = SimpleNamespace(out_time=100.0, done=False)
    port._session = SimpleNamespace(timeline=hls_timeline.Timeline(600.0), progress=lambda: progress,
                                    state=SimpleNamespace(file="/f.mkv", mode="transcode"))
    port._loaded.set()
    port.clock.start(0.0, 600.0, origin=0.0)
    calls = []
    port.on_tv_seek = lambda media, second: calls.append(second)
    port.on_media_end = lambda media: calls.append("over")

    def says(state, second, wait=2.0):
        now[0] += wait
        port.follow_tv({"player_state": state, "current_time": second})
        return calls
    return SimpleNamespace(says=says, progress=progress)


def test_a_drag_of_the_tvs_bar_restarts_there_once(playing):
    assert playing.says("PLAYING", 90.0) == []
    assert playing.says("BUFFERING", 400.0) == []
    assert playing.says("BUFFERING", 400.0) == [400.0]
    assert playing.says("BUFFERING", 400.0) == [400.0]


def test_waking_after_a_long_pause_restarts_at_the_same_place(playing):
    assert playing.says("PAUSED", 30.0) == [] and playing.says("PAUSED", 30.0) == []
    playing.says("PLAYING", 30.0)
    assert playing.says("PLAYING", 32.0) == [32.0]


def test_a_momentary_clock_reset_is_not_a_drag(playing):
    playing.says("BUFFERING", 0.0)
    playing.says("PLAYING", 91.0)
    assert playing.says("BUFFERING", 0.0) == []


def test_a_film_shorter_than_stated_ends_instead_of_waiting(playing):
    playing.progress.done = True
    playing.says("BUFFERING", 100.0)
    assert playing.says("BUFFERING", 100.0) == ["over"]
