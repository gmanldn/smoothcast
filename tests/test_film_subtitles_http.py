"""``/api/media/<item>?subtitles=…``: who may read a film's subtitles, and what a request may ask."""
import base64
import json
import threading

import film_subtitles
import subtitle_asr
import transcript_track
from test_portal_screens_http import Rig, rig  # noqa: F401 - the fixture

def said(start, end, text):
    return subtitle_asr.Cue(start, end, text, language="en")


def heard(film, *lines, sound=0, label=""):
    """A transcript of the film that is still growing; more lines go into ``session.cues``."""
    session = subtitle_asr.CueSession(str(film))
    session.cues += [said(start, start + 2, text) for start, text in lines]
    return transcript_track.add(transcript_track.Text(str(film), sound, session, 7, label=label))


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
                "subtitles=list&preview=1", "subtitles=in1&start=3", "subtitles=in1&as=pdf", "subtitles=in1&as=pictures&at=-1",
                "subtitles=in1&as=pictures&at=nan", "subtitles=in1&as=pictures&at=1e9"):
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


def test_a_guest_may_have_a_loaded_file_read_and_nothing_is_kept(rig: Rig):  # noqa: F811
    cookie, csrf = rig.login("Guest")
    own = {"cookie": cookie, "csrf": csrf}
    url, before = "/api/subtitles/text", sorted(rig.tmp.rglob("*"))

    def ask(raw, kind="srt", **more):
        status, body, _headers = rig.request("POST", url, {"kind": kind, "data": base64.b64encode(raw).decode(), **more}, **own)
        return status, json.loads(body)

    hebrew = SRT.replace("Hello", "שלום עולם, אני לא יודע מה לומר").encode("cp1255")
    status, answer = ask(hebrew)
    assert status == 200 and answer["text"] == ("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nשלום עולם, אני לא יודע מה לומר\n")
    assert "שלום" not in ask(hebrew, encoding="cp1251")[1]["text"]
    ass = "[Events]\nFormat: Start, End, Style, Text\nDialogue: 0:00:01.00,0:00:02.00,Sign,{\\b1}2 < 3\n"
    assert ask(ass.encode(), "ass")[1]["text"].endswith("00:00:01.000 --> 00:00:02.000\n2 &lt; 3\n")
    assert " line:0\n" in ask(SRT.replace("Hello", "{\\an8}Hello").encode())[1]["text"]
    status, answer = ask(b"no subtitles here")
    assert status == 422 and answer["code"] == "subtitle.unreadable"
    for bad in ({"encoding": "rot13"}, {"encoding": ["cp1255"]}, {"kind": "exe"}, {"data": "***"}, {"path": "/etc/passwd"}):
        assert ask(hebrew, **bad)[0] == 400, bad
    assert rig.request("POST", url, {"kind": "srt", "data": ""}, headers={"Content-Length": "9000000"}, **own)[0] == 413
    assert sorted(rig.tmp.rglob("*")) == before
    asked = {"kind": "srt", "data": ""}
    assert rig.request("POST", url, asked)[0] == 401 and rig.request("POST", url, asked, cookie=cookie)[0] in (401, 403)


def test_a_transcript_is_one_more_track_that_never_comes_on_by_itself(rig: Rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(film_subtitles.tv_apps_media, "_probe", lambda _path: {"streams": []})
    item, url = rig.add("Film.mp4", b"film"), "/api/media/{}?subtitles={}"
    cookie, csrf = rig.login("Guest")

    def ask(query):
        return rig.json("GET", url.format(item, query), cookie=cookie, csrf=csrf)

    assert ask("list")[1]["tracks"] == [] and ask("made")[0] == 404
    text = heard(rig.tmp / "Film.mp4", (1, "Hello there"), label="ENG · AAC")
    try:
        listed = ask("list")[1]
        assert [(row["id"], row["label"], row["kind"]) for row in listed["tracks"]] == [("made", "Made by speech recognition", "words")]
        assert listed["first"] == ""
        assert ask("list&sound=1")[1]["tracks"][0]["label"] == "Made by speech recognition, from ENG · AAC"
        first = ask("made")[1]
        assert first["cues"] == [[1, 3, "Hello there", 0]] and first["growing"] is True
        assert "cues" not in ask("made&known=" + first["revision"])[1]
        text.session.cues.append(said(5, 6, "More"))
        text.finished = True
        later = ask("made&known=" + first["revision"])[1]
        assert len(later["cues"]) == 2 and later["growing"] is False
        for bad in ("made&sound=x", "made&known=-1", "made&sound=1&sound=2"):
            assert ask(bad)[0] == 400, bad
    finally:
        transcript_track.drop(text)
