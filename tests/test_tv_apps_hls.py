"""TV apps: whole-film playlists and the segments behind them, with real FFmpeg on small clips."""
import json
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import tv_apps_convert
import tv_apps_encode
import tv_apps_http as web
import tv_apps_keyframes
import tv_apps_media
import tv_apps_playback
from tv_apps_auth import Auth
from tv_apps_library import Item, clean_id
from tv_apps_shelf import Shelf as House
from tv_apps_store import Store


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, timeout=60)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    """The same 20 seconds in the forms that break naive cutting."""
    folder = tmp_path_factory.mktemp("clips")
    picture = ["-f", "lavfi", "-i", "testsrc2=s=160x90:r=24000/1001:d=20"]
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    ffmpeg(*picture, "-f", "lavfi", "-i", "sine=d=20:r=48000", *x264, "-bf", 2, "-g", 40, "-c:a", "ac3", "-ac", 6, folder / "ac3.mkv")
    ffmpeg("-i", folder / "ac3.mkv", "-f", "lavfi", "-i", "sine=d=20:r=44100", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
           "-c:a", "libmp3lame", folder / "mp3.mov")
    ffmpeg("-i", folder / "ac3.mkv", "-c", "copy", folder / "plain.ts")
    ffmpeg(*picture, "-f", "lavfi", "-i", "sine=d=20:r=48000", *x264, "-g", 9999, "-sc_threshold", 0, "-c:a", "aac", folder / "one-key.mkv")
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=20", "-f", "lavfi", "-i", "sine=d=20:r=48000", "-vf",
           "select='if(lt(t,7),1,not(mod(n,5)))'", "-fps_mode", "vfr", *x264, "-g", 60, "-c:a", "aac", folder / "changing.mp4")
    return folder


@pytest.fixture
def films(clips, tmp_path, monkeypatch):
    """A listener over the clips and an app that reads playlists the way players do."""
    for name in ("CONFIG", "CACHE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    known = {f"{n:032x}": (Item(f"{n:032x}", "Movie", path.stem, key=path.name), path)
             for n, path in enumerate(sorted(p for p in clips.iterdir() if p.suffix not in (".idx", ".sub")), 1)}
    library = SimpleNamespace(item=lambda value: known.get(clean_id(value), (None,))[0], facts=lambda _item: {},
                              path=lambda item: known[item.id][1])
    store = Store(tmp_path / "tv.sqlite3")
    service = SimpleNamespace(store=store, library=library, auth=Auth(store, lambda *_: True, lambda: False))
    service.playback = tv_apps_playback.Playback(service)
    table = web.Router()
    tv_apps_playback.register(table)
    server = web.TvAppsServer(("127.0.0.1", 0), table, service)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    blank = web.Request("POST", "/", {}, {}, b"", "127.0.0.1")
    token, _session = service.auth.grant(blank, "Ana", {"client": "t", "device": "tv", "deviceid": "tv1", "version": "1"})
    call = SimpleNamespace(service=SimpleNamespace(port=server.server_address[1]), token=token, user="")
    items = {item.name: item for item, _path in known.values()}

    def add(path):
        item = Item(f"{len(known) + 1:032x}", "Movie", path.stem, key=path.name)
        known[item.id], items[item.name] = (item, path), item

    yield SimpleNamespace(
        add=add, call=lambda method, path, body=None, token=token: House.call(call, method, path, body, token=token),
        items=items, service=service, cache=tmp_path / "cache",
        clips=clips, origin=f"http://127.0.0.1:{server.server_address[1]}", conversions=service.playback.conversions)
    service.playback.close()
    server.shutdown()
    server.server_close()
    store.close()
    thread.join(5)


def start(films, name, container="mp4", protocol="hls", video="h264", audio="aac", **body):
    """PlaybackInfo for an app that plays nothing as it is: (answer, address to play)."""
    profile = {"TranscodingProfiles": [{"Type": "Video", "Protocol": protocol, "Container": container, "VideoCodec": video,
                                        "AudioCodec": audio}]}
    status, _, data = films.call("POST", f"/Items/{films.items[name].id}/PlaybackInfo", {"DeviceProfile": profile, **body})
    assert status == 200
    answer = json.loads(data)
    return answer, answer["MediaSources"][0]["TranscodingUrl"]


def playlist(films, url):
    """(init address or None, segment addresses, lengths), following links with no header as a TV does."""
    base = url.rsplit("/", 1)[0]
    status, headers, text = films.call("GET", url, token="")
    assert (status, headers["Content-Type"]) == (200, "application/vnd.apple.mpegurl")
    status, _, text = films.call("GET", f"{base}/{text.decode().splitlines()[-1]}", token="")
    assert status == 200
    lines = text.decode().splitlines()
    assert lines[-1] == "#EXT-X-ENDLIST" and "#EXT-X-PLAYLIST-TYPE:VOD" in lines
    head = next((line.split('"')[1] for line in lines if line.startswith("#EXT-X-MAP")), None)
    return head and f"{base}/{head}", [f"{base}/{line}" for line in lines if not line.startswith("#")], \
        [float(line[8:].split(",")[0]) for line in lines if line.startswith("#EXTINF:")]


def fetch(films, url):
    status, _, data = films.call("GET", url, token="")
    assert status == 200, (status, data[:200])
    return data


def packets(data):
    """{kind: [(time, is keyframe)]} in the order shown."""
    told = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=stream_index,pts_time,flags:stream=index,codec_type",
                                      "-of", "json", "-"], input=data, capture_output=True, check=True, timeout=30).stdout)
    kinds = {s["index"]: s["codec_type"] for s in told["streams"]}
    found = {kind: [] for kind in kinds.values()}
    for packet in told["packets"]:
        found[kinds[packet["stream_index"]]].append((float(packet["pts_time"]), "K" in packet["flags"]))
    return {kind: sorted(rows) for kind, rows in found.items()}


@pytest.mark.parametrize("name, copy", [("ac3", True), ("ac3", False), ("mp3", True), ("plain", True), ("plain", False),
                                        ("one-key", False), ("changing", True), ("changing", False)])
def test_every_segment_starts_where_the_playlist_says_wherever_the_app_jumps(films, name, copy):
    _, url = start(films, name, AllowVideoStreamCopy=copy)
    head, links, lengths = playlist(films, url)
    film = tv_apps_media.media(films.service, films.items[name])
    assert sum(lengths) == pytest.approx(film.duration, abs=1e-4)
    assert len(links) >= 3
    init, whole, starts = fetch(films, head), {}, [sum(lengths[:n]) for n in range(len(lengths) + 1)]
    # The end first, then the start: each is a new FFmpeg, and neither knows where the other cut.
    for number in [len(links) - 1, *range(len(links))]:
        seen = packets(init + fetch(films, links[number]))
        assert seen["video"][0] == (pytest.approx(starts[number], abs=0.001), True)
        assert seen["video"][-1][0] < starts[number + 1] + 0.001
        sound = [when for when, _key in seen["audio"]]
        assert starts[number] - 0.001 <= sound[0] < starts[number] + 0.04        # one coded frame at most
        assert max(b - a for a, b in zip(sound, sound[1:])) < 0.04
        assert whole.setdefault(number, seen) == seen
    source = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v", "-show_entries", "stream=nb_read_packets",
                             "-of", "csv=p=0", str(film.path)], capture_output=True, text=True, check=True, timeout=30).stdout
    assert sum(len(seen["video"]) for seen in whole.values()) == int(source.split()[0].strip(","))


@pytest.mark.parametrize("name, container, copy", [("ac3", "mp4", True), ("plain", "mp4", False), ("mp3", "mp4", True), ("ac3", "ts", True)])
def test_no_sound_is_lost_at_the_beginning(films, name, container, copy):
    """Players built on FFmpeg can read an edit list as sound to skip."""
    _, url = start(films, name, container, AllowVideoStreamCopy=copy)
    head, links, _lengths = playlist(films, url)
    data = (fetch(films, head) if head else b"") + fetch(films, links[0])

    def loud(args, given=None):
        sound = subprocess.run(["ffmpeg", "-v", "error", *args, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], input=given,
                               capture_output=True, check=True, timeout=30).stdout
        samples = memoryview(sound).cast("h")
        return next(at for at, value in enumerate(samples) if abs(value) > 500) / 8000, len(samples) / 8000

    begins, _length = loud(["-i", str(next(films.clips.glob(name + ".*")))])
    heard, length = loud(["-i", "-"], data)
    seen = packets(data)["audio"]
    assert heard == pytest.approx(begins, abs=0.03) and length == pytest.approx(seen[-1][0] - seen[0][0], abs=0.08)


def test_transport_stream_segments_join_into_the_whole_film(films):
    _, url = start(films, "ac3", container="ts")
    head, links, lengths = playlist(films, url)
    assert head is None
    late = packets(fetch(films, links[-1]))["video"][0]
    assert late == (pytest.approx(10 + sum(lengths[:-1]), abs=0.001), True)      # ten seconds on, as subtitles are told
    told = subprocess.run(["ffmpeg", "-v", "warning", "-i", films.origin + url, "-c", "copy", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=60)
    assert (told.returncode, told.stderr) == (0, "")


def test_what_the_app_can_decode_is_left_alone(films):
    _, url = start(films, "ac3", audio="aac,ac3")
    head, links, _lengths = playlist(films, url)
    data = fetch(films, head) + fetch(films, links[0])
    told = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", "-"], input=data,
                          capture_output=True, check=True, timeout=30).stdout.replace(b",", b"").split()
    assert sorted(set(told)) == [b"ac3", b"h264"]
    original = subprocess.run(["ffmpeg", "-v", "error", "-i", str(films.clips / "ac3.mkv"), "-t", "4", "-map", "0:v", "-f", "framemd5", "-"],
                              capture_output=True, check=True, timeout=30).stdout.splitlines()
    ours = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-t", "4", "-map", "0:v", "-f", "framemd5", "-"], input=data,
                          capture_output=True, check=True, timeout=30).stdout.splitlines()
    pictures = [[row.split(b",")[-1] for row in rows if not row.startswith(b"#")] for rows in (original, ours)]
    assert pictures[0] == pictures[1] and len(pictures[0]) > 90


@pytest.mark.parametrize("name", ["ac3.mkv", "mp3.mov", "changing.mp4", "one-key.mkv", "plain.ts"])
def test_keyframes_come_from_the_files_own_index(films, name, monkeypatch):
    stem = name.partition(".")[0]
    film = tv_apps_media.media(films.service, films.items[stem])
    read = tv_apps_keyframes._scan(film.path, film.first("Video").inside)
    begin = max(0.0, float(film.facts["start_time"]))
    monkeypatch.setattr(tv_apps_keyframes, "_kept", type(tv_apps_keyframes._kept)())
    if name != "plain.ts":                      # the only one with no index
        monkeypatch.setattr(tv_apps_keyframes, "_scan", lambda *_: pytest.fail("read the whole film"))
    assert tv_apps_keyframes.keyframes(film) == pytest.approx([when - begin for when in read], abs=0.0011)


def test_a_playlist_and_its_segments_need_a_sign_in(films):
    answer, url = start(films, "ac3")
    head, links, _lengths = playlist(films, url)
    play = f"PlaySessionId={answer['PlaySessionId']}"
    for link in (url, url.replace("master", "main"), head, links[0]):
        assert films.call("GET", f"{link.split('?')[0]}?{play}", token="")[0] == 401
        assert films.call("GET", link.replace(parse_qs(urlsplit(link).query).get("ApiKey", parse_qs(urlsplit(link).query).get("apikey"))[0],
                                              "0" * 32), token="")[0] == 401
    path = f"/Videos/{films.items['ac3'].id}/stream.mkv"
    assert films.call("GET", f"{path}?{play}", token="")[0] == 401      # a play id opens the file, not the converter
    assert films.call("GET", links[0].replace("/0.mp4", "/999.mp4"))[0] == 404
    assert films.call("GET", links[0].replace("/0.mp4", "/0.ts"))[0] == 404
    assert films.call("GET", links[0].replace("/0.mp4", "/..%2f0.mp4"))[0] == 404


@pytest.mark.parametrize("end", ["stop", "close"])
def test_stopping_ends_ffmpeg_and_removes_the_pieces(films, end):
    answer, url = start(films, "ac3", AllowVideoStreamCopy=False)
    _head, links, _lengths = playlist(films, url)
    fetch(films, links[0])
    job, = films.conversions._jobs.values()
    run = job.run
    assert list(films.cache.rglob("*.mp4"))
    if end == "stop":
        assert films.call("DELETE", f"/Videos/ActiveEncodings?deviceId=tv1&playSessionId={answer['PlaySessionId']}")[0] == 204
        assert not list(films.cache.rglob("*.mp4"))
    films.service.playback.close()
    assert run.proc.poll() is not None
    assert not list(films.cache.rglob("run-*"))


def test_two_far_apart_requests_of_one_play_are_both_answered(films, monkeypatch):
    monkeypatch.setattr(tv_apps_convert, "AHEAD_SECONDS", 0.0)
    monkeypatch.setattr(tv_apps_convert, "NEAR_ENCODE", 1.0)
    monkeypatch.setattr(tv_apps_convert, "PAUSE_SECONDS", 0.3)
    _, url = start(films, "ac3", AllowVideoStreamCopy=False)
    _head, links, _lengths = playlist(films, url)
    held, real = threading.Event(), films.conversions._launch
    monkeypatch.setattr(films.conversions, "_launch", lambda *args: (held.wait(10), real(*args))[1])
    order = []

    def ask(number):
        fetch(films, links[number])             # asserts a 200
        order.append(number)

    askers = []
    for count, number in enumerate((0, 5, 3), 1):
        askers.append(threading.Thread(target=ask, args=(number,)))
        askers[-1].start()
        wait_until(lambda: len(films.conversions._waiting) == count)     # noqa: B023 - read before the next turn
    held.set()
    for asker in askers:
        asker.join(20)
    assert order[0] == 3 and sorted(order) == [0, 3, 5]                  # the viewer's newest place first


def wait_until(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


def test_ffmpeg_waits_when_far_ahead_and_ends_when_nobody_asks(films, monkeypatch):
    now = [0.0]
    films.conversions._clock = lambda: now[0]
    monkeypatch.setattr(tv_apps_convert, "AHEAD_SECONDS", 7.0)
    _, url = start(films, "ac3", AllowVideoStreamCopy=False)
    _head, links, _lengths = playlist(films, url)
    fetch(films, links[0])
    job, = films.conversions._jobs.values()
    wait_until(lambda: 2 in job.ready)
    run = job.run
    fetch(films, links[1])
    assert job.run is run and run.proc.poll() is None and len(job.ready) < len(links)
    now[0] = tv_apps_convert.IDLE_SECONDS + 1
    with films.conversions._change:
        films.conversions._change.notify_all()
    wait_until(lambda: run.ended)
    assert run.proc.poll() is not None
    fetch(films, links[-1])                     # and the app can simply go on
    assert job.run is not run


def test_only_so_many_films_are_encoded_at_once(films, monkeypatch):
    monkeypatch.setattr(tv_apps_convert, "AHEAD_SECONDS", 0.0)
    monkeypatch.setattr(tv_apps_convert, "MAX_ENCODES", 1)
    now = [0.0]
    films.conversions._clock = lambda: now[0]
    first, second = (playlist(films, start(films, name, AllowVideoStreamCopy=False)[1])[1] for name in ("ac3", "mp3"))
    fetch(films, first[0])
    run = next(iter(films.conversions._jobs.values())).run
    assert films.call("GET", second[0])[0] == 503 and not run.stopped
    now[0] = tv_apps_convert.SPARE_SECONDS + 1  # the first app has not asked for a while: its place is free
    fetch(films, second[0])
    assert run.stopped


def test_pieces_longest_unused_go_when_the_disk_allowance_is_used_up(films, monkeypatch):
    _, url = start(films, "ac3")
    _head, links, _lengths = playlist(films, url)
    fetch(films, links[0])
    job, = films.conversions._jobs.values()
    wait_until(lambda: job.run.ended)
    size = max(job.ready.values())
    monkeypatch.setattr(tv_apps_convert, "DISK_BYTES", 3 * size)
    other = playlist(films, start(films, "mp3")[1])[1]
    fetch(films, other[0])
    assert 0 not in job.ready and not job.file(0).exists()
    assert fetch(films, links[0])               # gone, so made again


def test_a_nearly_full_disk_stops_the_reading_ahead_and_then_refuses(films, monkeypatch):
    real, free = shutil.disk_usage, [tv_apps_convert.FREE_BYTES + 10_000_000]
    monkeypatch.setattr(shutil, "disk_usage", lambda path: real(path)._replace(free=free[0]))
    _, url = start(films, "ac3", AllowVideoStreamCopy=False)
    _head, links, _lengths = playlist(films, url)
    fetch(films, links[0])
    job, = films.conversions._jobs.values()
    wait_until(lambda: job.run.ended)
    free[0] = tv_apps_convert.FREE_BYTES - sum(job.ready.values())     # room only if everything else goes
    other = playlist(films, start(films, "mp3", AllowVideoStreamCopy=False)[1])[1]
    status, _, words = films.call("GET", other[0], token="")
    assert (status, words) == (503, b"The disk of this computer is full")
    assert not list(films.cache.rglob("*.mp4"))                         # and what could be given back was
    free[0] = tv_apps_convert.FREE_BYTES + 10_000_000
    assert fetch(films, other[0])


def test_a_slow_disk_under_one_play_does_not_hold_up_another(films, monkeypatch):
    first = playlist(films, start(films, "ac3")[1])[1]
    fetch(films, first[0])
    job, = films.conversions._jobs.values()
    wait_until(lambda: job.run.ended)
    second = playlist(films, start(films, "mp3")[1])[1]
    stuck, go_on, real = threading.Event(), threading.Event(), tv_apps_convert.store.replace_bytes

    def slow(*args, **more):
        stuck.set()
        go_on.wait(20)
        return real(*args, **more)

    monkeypatch.setattr(tv_apps_convert.store, "replace_bytes", slow)
    asked = threading.Thread(target=fetch, args=(films, second[0]))
    asked.start()
    try:
        assert stuck.wait(10)
        begun = time.monotonic()
        for link in first:
            fetch(films, link)
        assert time.monotonic() - begun < 5
    finally:
        go_on.set()
        asked.join(20)


def test_one_person_cannot_stop_what_another_plays(films):
    answer, url = start(films, "ac3", AllowVideoStreamCopy=False)
    _head, links, _lengths = playlist(films, url)
    fetch(films, links[0])
    blank = web.Request("POST", "/", {}, {}, b"", "127.0.0.1")
    other, _session = films.service.auth.grant(blank, "Ben", {"client": "t", "device": "tv", "deviceid": "tv1", "version": "1"})
    stop = f"/Videos/ActiveEncodings?deviceId=tv1&playSessionId={answer['PlaySessionId']}"
    job, = films.conversions._jobs.values()
    assert films.call("DELETE", stop, token=other)[0] == 204 and not job.gone
    # The same address with Ben's sign-in is Ben's own play, and stopping that leaves Ana's alone too.
    mine = parse_qs(urlsplit(links[0]).query)["apikey"][0]
    assert films.call("GET", links[0].replace(mine, other), token="")[0] == 200
    assert films.call("DELETE", stop, token=other)[0] == 204 and not job.gone
    assert films.call("DELETE", stop)[0] == 204 and job.gone


def test_a_scan_that_was_too_slow_is_tried_again_later(films, monkeypatch):
    film = tv_apps_media.media(films.service, films.items["plain"])
    now, answers = [0.0], [None, [0.0, 5.0]]
    monkeypatch.setattr(tv_apps_keyframes, "_kept", type(tv_apps_keyframes._kept)())
    monkeypatch.setattr(tv_apps_keyframes.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(tv_apps_keyframes, "_scan", lambda *_: answers.pop(0))
    assert tv_apps_keyframes.keyframes(film) is None and tv_apps_keyframes.keyframes(film) is None
    now[0] = tv_apps_keyframes.RETRY_SECONDS + 1
    assert tv_apps_keyframes.keyframes(film) == pytest.approx([5.0 - float(film.facts["start_time"])])


def test_a_play_that_began_encoding_is_not_cut_anew_when_the_scan_succeeds_later(films, monkeypatch):
    with monkeypatch.context() as busy:
        busy.setattr(tv_apps_keyframes, "_kept", type(tv_apps_keyframes._kept)())
        busy.setattr(tv_apps_keyframes, "_scan", lambda *_: None)
        _, url = start(films, "plain")
        head, links, lengths = playlist(films, url)
    seen = packets(fetch(films, head) + fetch(films, links[1]))
    assert seen["video"][0] == (pytest.approx(lengths[0], abs=0.001), True)


def test_a_conversion_that_cannot_start_is_refused_with_a_status(films, monkeypatch):
    _, url = start(films, "ac3", "mkv", "http", AllowVideoStreamCopy=False)
    monkeypatch.setattr(tv_apps_convert, "MAX_ENCODES", 0)
    assert films.call("GET", url, token="")[0] == 503
    monkeypatch.undo()

    def broken(*_args, **_more):
        raise web.HttpError(404, "no such subtitle")

    monkeypatch.setattr(films.conversions, "_drawn", broken)
    assert films.call("GET", url, token="")[0] == 404
    assert not films.conversions._pipes and not list(films.cache.rglob("run-*/*/"))


def test_what_a_crash_left_is_removed_but_not_what_is_in_use(tmp_path):
    root = tmp_path / "tv"
    dead, live, after = (tv_apps_convert.Conversions(lambda *_: "", root=root) for _ in range(3))
    left = dead._home()
    (left / "0.mp4").write_bytes(b"x")
    dead._lease.close()                         # what the system does when a process dies
    used = live._home()
    after._home()
    assert not left.exists() and used.exists()
    live.close()
    after.close()
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("container, kind", [("mkv", "video/x-matroska"), ("ts", "video/mp2t"), ("mp4", "video/mp4")])
def test_an_app_without_playlists_gets_one_stream_from_where_it_starts(films, container, kind):
    _, url = start(films, "ac3", container, "http", AllowVideoStreamCopy=False, StartTimeTicks=120_000_000)
    status, headers, data = films.call("GET", url, token="")
    assert (status, headers["Content-Type"]) == (200, kind)
    sent = packets(data)
    for kind in ("video", "audio"):
        assert sent[kind][-1][0] - sent[kind][0][0] == pytest.approx(8, abs=0.1)
    assert sent["video"][0][0] == pytest.approx(sent["audio"][0][0], abs=0.05)
    wait_until(lambda: not films.conversions._pipes)
    assert films.call("HEAD", url)[0] == 200 and not films.conversions._pipes


def test_the_plan_respects_what_the_app_asked_for(films):
    film = tv_apps_media.media(films.service, films.items["ac3"])

    def plan(**asked):
        asked = {"SegmentContainer": "mp4", "VideoCodec": "h264", "AudioCodec": "aac", **asked}
        return tv_apps_encode.make_plan(film, lambda name: asked.get(name, ""), keyframes=tv_apps_keyframes.keyframes)

    assert plan().video_codec == "" and plan().audio_codec == "aac"
    assert plan(AudioCodec="ac3").audio_codec == "" and plan(AudioCodec="ac3", TranscodingMaxAudioChannels="2").audio_codec == "ac3"
    small = plan(MaxWidth="100")
    assert (small.video_codec, small.width, small.height) == ("h264", 100, 56)
    assert plan(VideoCodec="hevc").video_codec == "h264"
    assert plan(MaxFramerate="12", AllowVideoStreamCopy="false").fps == pytest.approx(24000 / 1001 / 2, abs=0.01)
    assert plan(VideoBitrate="nonsense", MaxWidth="1e999").video_codec == ""
