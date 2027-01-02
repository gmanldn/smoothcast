"""TV apps: media descriptions, the play decision and direct play, against recorded reference answers."""
import http.client
import json
import re
import subprocess
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

import tv_apps_decide
import tv_apps_http as web
import tv_apps_media
import tv_apps_playback
from tv_apps_auth import Auth
from tv_apps_library import Item, clean_id
from tv_apps_store import Store

REF = json.loads((Path(__file__).parent / "data" / "tv_apps_reference.json").read_text(encoding="utf-8"))
SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n"


class Shelf:
    """The library's four calls over files on disk."""

    def __init__(self, facts=None):
        self.films, self._facts = {}, facts or {}

    def add(self, path, number):
        item = Item(f"{number:032x}", "Movie", path.stem, key=f"key-{number}")
        self.films[item.id] = (item, path)
        return item

    def item(self, value):
        found = self.films.get(clean_id(value))
        return found[0] if found else None

    def path(self, item):
        path = self.films[item.id][1]
        return path if path.is_file() else None

    def facts(self, item):
        return self._facts.get(item.id, {})


def frozen(name):
    """A film described by the reference server, as this server would hold it."""
    source = REF["films"][name]["source"]
    tracks = tuple(tv_apps_media.Track(s["Index"], s["Type"], s["Codec"], s,
                                       beside=Path(s["Path"]) if s["IsExternal"] else None)
                   for s in source["MediaStreams"])
    return tv_apps_media.Media(Path(source["Path"]), source, tracks)


@pytest.mark.parametrize("name", sorted(REF["films"]))
def test_a_film_is_described_as_the_reference_server_does(name, tmp_path):
    film = REF["films"][name]
    path = tmp_path / film["source"]["Path"]
    path.write_bytes(b"")
    for stream in film["source"]["MediaStreams"]:
        if stream["IsExternal"]:
            (tmp_path / stream["Path"]).write_text(SRT, encoding="utf-8")
    shelf = Shelf()
    item = shelf.add(path, 1)
    shelf._facts[item.id] = film["probe"]
    ours = tv_apps_media.media_source(SimpleNamespace(library=shelf), item)
    close = {k: pytest.approx(v, abs=1e-5) if isinstance(v, float) else v for k, v in film["source"].items()}
    streams = [{k: pytest.approx(v, abs=1e-5) if isinstance(v, float) else v for k, v in s.items()}
               for s in close.pop("MediaStreams")]
    assert ours.pop("MediaStreams") == streams
    assert {k: v for k, v in ours.items() if k not in ("Id", "ETag")} == close


@pytest.mark.parametrize("case", REF["cases"], ids=lambda c: f"{c['name']}-{c['film']}")
def test_the_decision_is_the_reference_servers(case):
    body = dict(case["body"])
    if case["profile"] is not None:
        body["DeviceProfile"] = REF["profiles"][case["profile"]]
    choice = tv_apps_decide.decide(frozen(case["film"]), body, body.get("AudioStreamIndex"), case["subtitle"])
    assert choice.direct == case["direct"]
    assert (choice.target or {}).get("Container") == case["container"]
    assert sorted(choice.reasons) == case["reasons"]
    if case["profile"] is not None:
        assert sorted({way for way, _format in choice.delivery.values()}) == case["delivery"]


@pytest.mark.parametrize("name, direct", [("Kodi", True), ("Another app", False)])
def test_kodi_draws_the_subtitles_of_a_broadcast_itself(name, direct):
    """Its profile does not say so, and converted for them the film showed none at all."""
    source = {"Container": "ts", "DefaultAudioStreamIndex": 1}
    tracks = tuple(tv_apps_media.Track(at, kind, codec, {}) for at, (kind, codec) in enumerate([
        ("Video", "h264"), ("Audio", "ac3"), ("Subtitle", "DVBSUB")]))
    profile = {"Name": name, "DirectPlayProfiles": [{"Type": "Video", "VideoCodec": "h264"}],
               "SubtitleProfiles": [{"Format": "pgssub", "Method": "Embed"}, {"Format": "dvdsub", "Method": "Embed"}]}
    choice = tv_apps_decide.decide(tv_apps_media.Media(Path("film.ts"), source, tracks), {"DeviceProfile": profile}, 1, 2)
    assert choice.direct is direct and choice.delivery[2][0] == ("Embed" if direct else "Encode")


def test_hostile_profiles_never_break_the_decision():
    film = frozen("Sintel")
    for profile in ({"DirectPlayProfiles": "x", "CodecProfiles": [None, 3, {"Conditions": 4}]},
                    {"CodecProfiles": [{"Type": "Video", "Conditions": [{"Condition": "LessThanEqual", "Value": "high",
                                                                         "Property": "VideoLevel"}]}]},
                    {"TranscodingProfiles": [{"Type": "Video", "Container": "../x", "Protocol": "hls"}]},
                    {"MaxStreamingBitrate": "1e999"}, {"SubtitleProfiles": [{"Format": None, "Method": []}]}):
        assert tv_apps_decide.decide(film, {"DeviceProfile": profile}, 1, 3).direct is False


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    """Two seconds of picture and sound, a subtitle track inside and three files beside it."""
    folder = tmp_path_factory.mktemp("films")
    (folder / "in.srt").write_text(SRT, encoding="utf-8")
    film = folder / "Bird & \"Bee\" é (2020).mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2", "-f", "lavfi", "-i",
                    "sine=d=2", "-i", str(folder / "in.srt"), "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt",
                    "-metadata:s:a:0", "language=ger", str(film)], check=True, timeout=60)
    (folder / "in.srt").unlink()
    for tag in ("en.forced", "de", "en.sdh"):
        (folder / f"{film.stem}.{tag}.srt").write_text(SRT, encoding="utf-8")
    (folder / "Another film.fr.srt").write_text(SRT, encoding="utf-8")
    return film


@pytest.fixture
def room(tmp_path, clip, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    store = Store(tmp_path / "state" / "tv.sqlite3")
    shelf = Shelf()
    film, other = shelf.add(clip, 0xA1), shelf.add(clip, 0xB2)
    service = SimpleNamespace(store=store, library=shelf, auth=Auth(store, lambda *_: True, lambda: False))
    service.playback = tv_apps_playback.Playback(service)
    table = web.Router()
    tv_apps_playback.register(table)
    server = web.TvAppsServer(("127.0.0.1", 0), table, service)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    blank = web.Request("POST", "/", {}, {}, b"", "127.0.0.1")
    token, session = service.auth.grant(blank, "Ana", {"client": "t", "device": "tv", "deviceid": "tv1", "version": "1"})

    def call(method, path, *, sign=token, headers=None, body=None):
        link = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        send = {**({"Authorization": f'MediaBrowser Token="{sign}"'} if sign else {}), **(headers or {})}
        try:
            link.request(method, path, None if body is None else json.dumps(body), send)
            answer = link.getresponse()
            return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
        finally:
            link.close()

    def ask(item=film, **body):
        status, _, data = call("POST", f"/Items/{item.id}/PlaybackInfo", body=body)
        assert status == 200
        return json.loads(data)

    yield SimpleNamespace(call=call, ask=ask, film=film, other=other, path=clip, token=token, service=service,
                          user=session.user, bytes=clip.read_bytes())
    server.shutdown()
    server.server_close()
    service.playback.close()
    store.close()
    thread.join(5)


DIRECT = {"DirectPlayProfiles": [{"Type": "Video", "Container": "mkv", "VideoCodec": "h264", "AudioCodec": "aac"}],
          "SubtitleProfiles": [{"Format": "srt", "Method": "Embed"}]}


def test_playback_info_describes_the_film_and_numbers_streams_alike_for_lists(room):
    source = room.ask(DeviceProfile=DIRECT)["MediaSources"][0]
    assert source["SupportsDirectPlay"] and source["Container"] == "mkv"
    assert source["RunTimeTicks"] == pytest.approx(20_000_000, abs=1_000_000)
    named = [(s["Index"], s["Type"], s.get("Language"), s["IsForced"], s["IsHearingImpaired"], s["IsExternal"])
             for s in source["MediaStreams"]]
    assert named == [(0, "Subtitle", "deu", False, False, True), (1, "Subtitle", "eng", True, False, True),
                     (2, "Subtitle", "eng", False, True, True), (3, "Video", None, False, False, False),
                     (4, "Audio", "deu", False, False, False), (5, "Subtitle", None, False, False, False)]
    assert str(room.path.parent) not in json.dumps(source)
    quick = tv_apps_media.media_source(room.service, room.film)
    assert [s["Index"] for s in quick["MediaStreams"]] == [s["Index"] for s in source["MediaStreams"]]


def test_the_asked_track_wins_then_the_one_this_person_last_used(room):
    files = {**DIRECT, "SubtitleProfiles": [{"Format": "srt", "Method": "External"}]}
    assert room.ask(DeviceProfile=files)["MediaSources"][0]["DefaultSubtitleStreamIndex"] == 1      # the forced one
    unasked = room.ask(DeviceProfile=DIRECT)["MediaSources"][0]     # this app cannot show it: the film still plays
    assert unasked["SupportsDirectPlay"] and unasked["DefaultSubtitleStreamIndex"] == -1
    room.service.store.update_play(room.user.id, room.film.saved_as, subtitle=5)
    assert room.ask(DeviceProfile=DIRECT)["MediaSources"][0]["DefaultSubtitleStreamIndex"] == 5
    asked = room.ask(DeviceProfile=DIRECT, SubtitleStreamIndex=-1)["MediaSources"][0]
    assert asked["DefaultSubtitleStreamIndex"] == -1 and asked["DefaultAudioStreamIndex"] == 4


CHOICES = json.loads((Path(__file__).parent / "data" / "tv_apps_track_choice.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CHOICES["cases"], ids=lambda c: "-".join(str(v) for v in list(c.values())[:4]))
def test_tracks_nobody_chose_are_the_reference_servers(case):
    config = {"SubtitleMode": case["mode"], "SubtitleLanguagePreference": case["subtitles"],
              "AudioLanguagePreference": case["audio"], "PlayDefaultAudioTrack": case["play_default"]}
    found = {}
    for name in case["chosen"]:
        tracks = [tv_apps_media.Track(index, kind, "x", {"Language": language, "IsDefault": default, "IsForced": forced})
                  for index, kind, language, default, forced in CHOICES["films"][name]]
        audio = tv_apps_decide.usual_audio([t for t in tracks if t.kind == "Audio"], config)
        subtitle = tv_apps_decide.usual_subtitle([t for t in tracks if t.kind == "Subtitle"], audio, config)
        found[name] = [audio and audio.index, subtitle and subtitle.index]
    assert found == case["chosen"]


def test_what_a_person_set_in_the_app_wins_over_the_files_own_flags(room):
    files = {**DIRECT, "SubtitleProfiles": [{"Format": "srt", "Method": "External"}, {"Format": "srt", "Method": "Embed"}]}

    def shown(**settings):
        room.service.store.set_pref(room.user.id, "configuration", settings)
        return room.ask(DeviceProfile=files)["MediaSources"][0].get("DefaultSubtitleStreamIndex")

    assert shown() == 1
    assert shown(SubtitleMode="None") is None
    assert shown(SubtitleMode="Always", SubtitleLanguagePreference="ger") == 0
    room.service.store.update_play(room.user.id, room.film.saved_as, subtitle=2)
    assert shown(SubtitleMode="None") == 2                                  # chosen for this very film
    assert shown(SubtitleMode="None", RememberSubtitleSelections=False) is None
    found = tv_apps_media.media(room.service, room.film)
    assert tv_apps_playback.chosen(room.service, room.user.id, room.film, found) == {"DefaultAudioStreamIndex": 4}


def test_an_app_that_cannot_play_it_is_told_so(room):
    answer = room.ask(DeviceProfile={"DirectPlayProfiles": [{"Type": "Video", "Container": "webm"}]})
    source = answer["MediaSources"][0]
    assert answer["ErrorCode"] == "NoCompatibleStream"
    assert not source["SupportsDirectPlay"] and not source["SupportsTranscoding"] and "TranscodingUrl" not in source
    assert room.ask(MediaSourceId="f" * 32)["ErrorCode"] == "NoCompatibleStream"


def test_the_file_comes_whole_and_in_ranges(room):
    url = f"/videos/{room.film.id}/stream.mkv?Static=true&ApiKey={room.token}"
    status, headers, body = room.call("GET", url, sign="")
    assert (status, headers["content-type"], body) == (200, "video/x-matroska", room.bytes)
    status, headers, body = room.call("GET", url, sign="", headers={"Range": "bytes=100-199"})
    assert (status, body) == (206, room.bytes[100:200])
    assert headers["content-range"] == f"bytes 100-199/{len(room.bytes)}"
    status, headers, body = room.call("HEAD", url, sign="")
    assert (status, body, headers["content-length"]) == (200, b"", str(len(room.bytes)))


def test_without_a_sign_in_only_the_play_id_of_that_film_opens_it(room):
    play = room.ask(DeviceProfile=DIRECT)["PlaySessionId"]
    here = f"/Videos/{room.film.id}/stream?static=true"
    assert room.call("GET", here, sign="")[0] == 401
    assert room.call("GET", here + "&playSessionId=" + "0" * 32, sign="")[0] == 401
    assert room.call("GET", f"/Videos/{room.other.id}/stream?static=true&playSessionId={play}", sign="")[0] == 401
    assert room.call("GET", f"/Videos/{'e' * 32}/stream?static=true", sign="")[0] == 401     # says nothing of what exists
    assert room.call("GET", here + f"&playSessionId={play}", sign="")[2] == room.bytes
    for path in (f"/Items/{room.film.id}/Download", f"/Items/{room.film.id}/File", f"/Audio/{room.film.id}/universal",
                 f"/Items/{room.film.id}/PlaybackInfo"):
        assert room.call("GET", f"{path}?playSessionId={play}", sign="")[0] == 401


def test_android_tv_shows_only_the_tag_it_was_told_when_it_was_signed_in(room):
    """Its request, as recorded: no sign-in, no play id, only the tag from the answer about playing."""
    def fetch(tag, item=room.film):
        return room.call("GET", f"/Videos/{item.id}/stream?container=mkv&static=true&tag={tag}&mediaSourceId={item.id}"
                                "&streamOptions=%7B%7D&enableAudioVbrEncoding=true", sign="", headers={"Range": "bytes=0-99"})
    tag = room.ask(DeviceProfile=DIRECT)["MediaSources"][0]["ETag"]
    assert fetch(tag)[::2] == (206, room.bytes[:100])
    listed = tv_apps_media.media_source(room.service, room.film)["ETag"]        # what a list of films says
    assert [fetch(listed)[0], fetch("")[0], fetch(tag, room.other)[0]] == [401, 401, 401]
    room.service.auth.revoke_all()
    assert fetch(tag)[0] == 401


@pytest.mark.parametrize("end", ["sign out", "stop"])
def test_a_play_id_dies_with_its_sign_in_and_with_the_play(room, end):
    play = room.ask(DeviceProfile=DIRECT)["PlaySessionId"]
    url = f"/Videos/{room.film.id}/stream?static=true&playSessionId={play}"
    assert room.call("GET", url, sign="")[0] == 200
    if end == "sign out":
        room.service.auth.revoke_all()
    else:
        assert room.call("DELETE", f"/Videos/ActiveEncodings?deviceId=tv1&playSessionId={play}")[0] == 204
    assert room.call("GET", url, sign="")[0] == 401


def test_a_play_id_lapses_and_the_table_stays_small(room):
    now = [0.0]
    plays = tv_apps_playback.Playback(room.service, clock=lambda: now[0])
    ask = web.Request("GET", "/", {"playsessionid": [plays.begin(room.film.id, room.token)]}, {}, b"", "127.0.0.1")
    now[0] = tv_apps_playback.PLAY_SECONDS - 1
    assert plays.allowed(ask, room.film.id)
    now[0] += tv_apps_playback.PLAY_SECONDS + 1
    assert not plays.allowed(ask, room.film.id)
    for _ in range(tv_apps_playback.MAX_PLAYS + 5):
        plays.begin(room.film.id, room.token)
    assert len(plays._plays) == tv_apps_playback.MAX_PLAYS


def test_a_download_keeps_its_name(room):
    status, headers, body = room.call("GET", f"/Items/{room.film.id}/Download")
    assert (status, body) == (200, room.bytes)
    named = headers["content-disposition"]
    assert urllib.parse.unquote(named.split("filename*=UTF-8''")[1]) == room.path.name
    assert re.fullmatch(r'attachment; filename="Bird _ _Bee_ _ \(2020\)\.mkv"; filename\*=UTF-8\'\'[\w%.-]+', named)


@pytest.mark.parametrize("offer", ["mkv", "mp3,mkv|aac"])
def test_music_plays_as_it_is_when_the_app_can(room, offer):
    status, _, body = room.call("GET", f"/Audio/{room.film.id}/universal?container={urllib.parse.quote(offer)}")
    assert (status, body) == (200, room.bytes)


@pytest.mark.parametrize("offer", ["mkv|mp3", "mp4"])
def test_music_is_converted_when_the_app_cannot_play_it(room, offer):
    status, headers, body = room.call("GET", f"/Audio/{room.film.id}/universal?container={urllib.parse.quote(offer)}")
    assert (status, headers["content-type"]) == (200, "audio/mpeg") and body and body != room.bytes


def test_a_film_that_is_gone_is_a_404(room, tmp_path):
    gone = room.service.library.add(tmp_path / "gone.mkv", 0xC3)
    for path in (f"/Videos/{gone.id}/stream?static=true", f"/Items/{gone.id}/Download", f"/Videos/{'0' * 31}/stream"):
        assert room.call("GET", path)[0] == 404
