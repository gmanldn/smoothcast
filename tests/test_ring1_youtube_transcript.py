"""Live transcript from YouTube's own caption text (#9753). No network: fetchers are fakes."""
import json
from types import SimpleNamespace

import pytest

import portal_transcript
import subtitle_engine
import youtube_captions
import youtube_transcript as yt
from portal_errors import PortalRequestError

VIDEO, ITEM = "abcdefghijk", "sc-youtube:abcdefghijk"


def address(**extra):
    query = "&".join(f"{k}={v}" for k, v in {"v": VIDEO, "fmt": "json3", **extra}.items())
    return "https://www.youtube.com/api/timedtext?" + query


def track(url=None):
    return [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?fmt=vtt"},
            {"ext": "json3", "url": url or address()}]


INFO = {"id": VIDEO, "language": "en", "subtitles": {},
        "automatic_captions": {"en-orig": track(), "de": track(address(tlang="de"))}}
JSON3 = json.dumps({"events": [
    {"tStartMs": 1000, "dDurationMs": 5000, "segs": [{"utf8": "hello "}, {"utf8": "there"}]},
    {"tStartMs": 1500, "dDurationMs": 100, "aAppend": 1, "segs": [{"utf8": "\n"}]},
    {"tStartMs": 3000, "dDurationMs": 60000, "segs": [{"utf8": "again"}]},
    {"tStartMs": "junk", "segs": [{"utf8": "bad"}]}, {"tStartMs": 40000}]}).encode()


@pytest.fixture(autouse=True)
def fresh_tracks(monkeypatch):
    monkeypatch.setattr(youtube_captions, "_tracks", {})


class Fetcher:
    def __init__(self, info=INFO, raw=JSON3):
        self.info, self.raw, self.asked = info, raw, []

    def lookup(self, video, cancelled):
        self.asked.append(video)
        return self.info

    def download(self, url, cancelled):
        self.asked.append(url)
        return self.raw


def room(fetcher, *, lookup=True, state="PLAYING"):
    jobs = []
    engine = subtitle_engine.SpeechEngine(present=lambda: False, can_install=lambda: False)
    engine._spawn = lambda _name, _thread, work: jobs.append(work)
    playback = {"owner": "core", "item": ITEM, "status": "playing"}
    owner = SimpleNamespace(
        room=SimpleNamespace(snapshot=lambda: {"playback": playback}), loading=lambda: False,
        playback_display=lambda _item: (2.0, 1.0, w.state), cast_session=None)
    w = SimpleNamespace(owner=owner, speech=engine, _speech=engine, caption_fetcher=fetcher, state=state,
                        cfg={"external_duration_lookup": lookup})
    return w, engine, jobs, playback


def ask(w, op):
    return portal_transcript.apply(w, {"op": op, "_portal_host": True})


def test_start_fetches_labels_and_shows_the_line_until_stop():
    w, _engine, jobs, _ = room(Fetcher())
    view = ask(w, "start")
    assert view["state"] == "fetching" and view["follow"] and view["youtube"]
    jobs.pop()()
    view = ask(w, "status")
    assert (view["state"], view["label"], view["line"]) == ("finished", "YouTube captions (auto)", "hello there")
    assert w.caption_fetcher.asked == [VIDEO, address()]
    w.state = "BUFFERING"  # an advert or a stall
    assert ask(w, "status")["line"] == ""
    assert ask(w, "stop")["state"] == "ready"


def test_captions_never_go_to_the_tv():
    w, engine, jobs, _ = room(Fetcher())
    ask(w, "start")
    jobs.pop()()
    with pytest.raises(PortalRequestError, match="this page only"):
        ask(w, "tv_on")
    assert not engine.tv.wanted


@pytest.mark.parametrize("change", ["stop", "item"])
def test_a_late_result_is_discarded(change):
    w, engine, jobs, playback = room(Fetcher())
    ask(w, "start")
    if change == "stop":
        ask(w, "stop")
    else:
        playback["item"] = "sc-youtube:zzzzzzzzzzz"
        portal_transcript.watch(w)
    jobs.pop()()
    assert engine.transcript()[0] == [] and not engine.item


def test_the_online_lookup_setting_gates_it():
    w, _engine, jobs, _ = room(Fetcher(), lookup=False)
    with pytest.raises(PortalRequestError, match="Look up external video duration"):
        ask(w, "start")
    assert not jobs and not w.caption_fetcher.asked


def test_without_an_injected_fetcher_tests_never_reach_the_network():
    w, engine, jobs, _ = room(None)
    assert yt.start(w, engine, ITEM) == yt.FAILED and not jobs


@pytest.mark.parametrize("info,raw,message", [
    ({**INFO, "automatic_captions": {}}, JSON3, yt.NONE),
    (INFO, b"x" * (yt.MAX_BYTES + 1), yt.FAILED),
    (INFO, b"<html>sorry</html>", yt.FAILED),
    (None, JSON3, yt.FAILED)])
def test_a_failure_is_said_once_and_can_be_retried(info, raw, message):
    w, _engine, jobs, _ = room(Fetcher(info, raw))
    ask(w, "start")
    jobs.pop()()
    view = ask(w, "status")
    assert (view["state"], view["error"]) == ("ready", message)
    assert ask(w, "start")["state"] == "fetching"


def test_the_creator_track_wins_and_only_youtube_addresses_are_accepted():
    info = {**INFO, "subtitles": {"en-abcdefghijk": track()}}
    assert yt.pick(info, VIDEO, ["en"]) == (address(), "creator")
    for url in (address(tlang="fr"), address().replace("www.youtube.com", "evil.example"),
                address().replace("https:", "http:"), address().replace("/api/timedtext", "/watch"),
                address().replace(VIDEO, "zzzzzzzzzzz"), address().replace("//www.", "//u@www.")):
        assert yt.pick({**INFO, "automatic_captions": {"en-orig": track(url)}}, VIDEO, []) is None


def test_cues_end_at_the_next_start_and_are_clamped():
    cues = yt.cues(JSON3)
    assert [(c.start, c.end, c.text) for c in cues] == [(1.0, 3.0, "hello there"), (3.0, 18.0, "again")]
