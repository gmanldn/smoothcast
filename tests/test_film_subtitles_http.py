"""``/api/media/<item>?subtitles=…``: who may read a film's subtitles, and what a request may ask."""
import json
import threading

import film_subtitles
from test_portal_screens_http import Rig, rig  # noqa: F401 - the fixture

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n"


def test_a_guest_who_may_play_the_film_reads_its_subtitles(rig: Rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(film_subtitles.tv_apps_media, "_probe", lambda _path: {"streams": [{"index": 0, "codec_type": "video"}]})
    item = rig.add("Film.mp4", b"film")
    (rig.tmp / "Film.en.srt").write_text(SRT, encoding="utf-8")
    cookie, csrf = rig.login("Guest")
    status, listed = rig.json("GET", f"/api/media/{item}?subtitles=list", cookie=cookie, csrf=csrf)
    assert status == 200 and [row["label"] for row in listed["tracks"]] == ["English · file beside the film"]
    assert listed["first"] == listed["tracks"][0]["id"] and listed["encodings"]["cp1255"] == "Hebrew"
    status, words = rig.json("GET", f"/api/media/{item}?subtitles={listed['first']}", cookie=cookie, csrf=csrf)
    assert status == 200 and words["cues"] == [[1.0, 2.0, "Hello", 0]]


def test_only_this_rooms_own_pages_may_start_the_work(rig: Rig):  # noqa: F811
    item, sound = rig.add("Film.mp4", b"film"), rig.add("Song.mp3", b"song")
    cookie, csrf = rig.login("Guest")

    def ask(name, query, **who):
        return rig.request("GET", f"/api/media/{name}?{query}", **who)[0]

    own = {"cookie": cookie, "csrf": csrf}
    assert ask(item, "subtitles=list") == 401
    assert ask(item, "subtitles=list", cookie=cookie) == 403
    assert ask(sound, "subtitles=list", **own) == 415
    assert ask("nothing", "subtitles=list", **own) == 404
    for bad in ("subtitles=../../etc/passwd", "subtitles=list&subtitles=in1", "subtitles=in1&encoding=rot13",
                "subtitles=list&preview=1", "subtitles=in1&start=3"):
        assert ask(item, bad, **own) == 400, bad


def test_slow_work_is_answered_with_wait_and_then_the_words(rig: Rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(film_subtitles, "PROMPT_SECONDS", 0.05)
    go = threading.Event()

    def slow(_path):
        go.wait(10)
        return {"streams": []}

    monkeypatch.setattr(film_subtitles.tv_apps_media, "_probe", slow)
    item = rig.add("Slow.mp4", b"slow film")
    cookie, csrf = rig.login()
    url = f"/api/media/{item}?subtitles=list"
    status, body, _headers = rig.request("GET", url, cookie=cookie, csrf=csrf)
    assert (status, json.loads(body)) == (202, {"ok": True, "state": "working"})
    go.set()
    for _ in range(100):
        status, answer = rig.json("GET", url, cookie=cookie, csrf=csrf)
        if status == 200:
            break
    assert status == 200 and answer["tracks"] == [] and answer["first"] == ""
