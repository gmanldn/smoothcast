"""Transcripts of films waiting in the queue: one at a time, after a cast, kept with the film they belong to (#8530)."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import heavy_model
import native_youtube
import portal_media
import portal_transcript
import portal_transcript_view
import queue_metadata
import streamer
import subtitle_engine
import transcript_auto
import transcript_queue
import transcript_track
from portal_errors import PortalRequestError
from test_ring1_transcript_tv import Child, Room, settle
from test_transcript_sound import _PAGE


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """Three films in the queue, one of them with two soundtracks, and a reader whose child is ours."""
    monkeypatch.setattr(transcript_queue, "LOOK", 0.005)
    monkeypatch.setattr(transcript_track, "_texts", [])
    built = SimpleNamespace(first="", converting=False, children=[], sounds=[], free=10**10)
    built.films = []
    for name in ("a", "b", "c"):
        film = tmp_path / f"{name}.mkv"
        film.write_bytes(name.encode())
        built.films.append(str(film))
    model = tmp_path / "queue-model"
    model.mkdir()
    (model / "ready").write_text("tiny")

    def popen(command, **_kw):
        child = Child()
        child.command = command
        built.children.append(child)
        return child

    def probe(film):
        count = 2 if film.name == "b.mkv" else 0 if film.name == "silent.mkv" else 1
        names = ("fra", "eng")
        return SimpleNamespace(path=film, duration=60.0, audio_streams=[
            streamer.AudioTrack(n, "aac", 2, names[n], default=n == 1) for n in range(count)])

    engine = subtitle_engine.SpeechEngine(popen=popen, present=lambda: True, folder=lambda: model,
                                          free_bytes=lambda: built.free, keep=True)
    built.reader = transcript_queue.Reader(lambda: built.first, lambda: "ffmpeg", engine=engine, probe=probe,
                                           converting=lambda: built.converting)
    yield built
    built.reader.close()
    heavy_model.release(transcript_queue.WHO)
    heavy_model.release("karaoke")


def say(child, start, text):
    child.say(cue={"start": start, "end": start + 2, "text": text, "language": "en"}, done=start + 2)


def end(child, **more):
    child.say(finished=True, **more)
    child.rows.put(None)


def state(desk, film):
    return desk.reader.view(film)["state"]


def test_one_film_is_read_at_a_time_and_the_next_waits_with_its_place(desk):
    a, b, c = desk.films
    assert [desk.reader.start(film) for film in (a, b, c)] == ["", "", ""]
    settle(lambda: desk.children)
    assert [desk.reader.view(film)["place"] for film in (a, b, c)] == [0, 1, 2]
    assert state(desk, c) == "waiting" and len(desk.children) == 1
    desk.reader.cancel(b)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: len(desk.children) == 2)
    assert desk.children[1].command[4] == c  # the film taken out was never read
    assert state(desk, a) == "finished" and desk.reader.view(a)["cues"][0]["text"] == "hello"
    assert state(desk, b) == "ready"


def test_a_finished_film_is_offered_again_without_a_second_reading(desk):
    film = desk.films[0]
    desk.reader.start(film)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    assert desk.reader.start(film) == "" and state(desk, film) == "finished" and len(desk.children) == 1
    Path(film).write_bytes(b"another film under the same name")
    assert state(desk, film) == "ready" and transcript_track.rows(Path(film)) is None


def test_the_same_recording_under_another_name_is_not_read_twice(desk, tmp_path):
    film, copy = desk.films[0], tmp_path / "copy.mkv"
    copy.write_bytes(Path(film).read_bytes())
    desk.reader.start(film)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    desk.reader.start(str(copy))
    settle(lambda: state(desk, str(copy)) == "finished")
    desk.reader.start(desk.films[2])  # as long, but another film
    settle(lambda: len(desk.children) == 2)
    assert desk.children[1].command[4] == desk.films[2]


def test_the_text_of_a_twin_file_is_never_offered_for_its_other_soundtrack(desk, tmp_path):
    film, twin = desk.films[1], tmp_path / "twin" / "b.mkv"
    twin.parent.mkdir()
    twin.write_bytes(Path(film).read_bytes())
    desk.reader.start(film, 1)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    desk.reader.start(str(twin), 0)  # the French one: another reading, not the English words
    settle(lambda: len(desk.children) == 2)
    assert desk.children[1].command[4:8] == [str(twin), "0.000", "ffmpeg", "0"]
    end(desk.children[1])
    settle(lambda: state(desk, str(twin)) == "finished")
    assert desk.reader.view(str(twin))["total"] == 0
    desk.reader.start(str(twin), 1)
    settle(lambda: transcript_track.find(str(twin), 1))
    assert len(desk.children) == 2 and transcript_track.rows(twin, 1)["cues"] == [[1, 3, "hello", 0]]


def test_a_cast_goes_first_and_no_line_is_lost(desk):
    film = desk.films[0]
    desk.reader.start(film)
    settle(lambda: desk.children)
    child = desk.children[0]
    say(child, 1, "before")
    settle(lambda: desk.reader.view(film)["total"] == 1)
    desk.first = transcript_queue.CASTING
    settle(lambda: desk.reader.view(film)["why"] == transcript_queue.CASTING)
    settle(lambda: f"limit\npos {subtitle_engine.HELD_AT}" in child.stdin.getvalue())
    assert heavy_model.holder() == ""  # a song may be prepared meanwhile
    held = len(child.stdin.getvalue())
    desk.first = ""
    settle(lambda: "all\n" in child.stdin.getvalue()[held:])
    say(child, 5, "after")
    end(child)
    settle(lambda: state(desk, film) == "finished")
    assert [cue["text"] for cue in desk.reader.view(film)["cues"]] == ["before", "after"] and len(desk.children) == 1


@pytest.mark.parametrize("busy", ["conversion", "song", "memory"])
def test_nothing_is_started_while_the_computer_is_needed_elsewhere(desk, busy):
    reasons = {"conversion": transcript_queue.CONVERSION, "song": transcript_queue.TURN, "memory": transcript_queue.MEMORY}
    desk.converting, desk.free = busy == "conversion", 1 if busy == "memory" else 10**10
    if busy == "song":
        heavy_model.take("karaoke")
    film = desk.films[0]
    desk.reader.start(film)
    settle(lambda: desk.reader.view(film)["why"] == reasons[busy])
    assert desk.children == []
    desk.converting, desk.free = False, 10**10
    heavy_model.release("karaoke")
    settle(lambda: desk.children)


def test_a_child_that_ends_early_is_a_failure_and_the_next_film_goes_on(desk):
    a, _b, c = desk.films
    desk.reader.start(a)
    desk.reader.start(c)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "half")
    desk.children[0].rows.put(None)
    settle(lambda: len(desk.children) == 2)
    view = desk.reader.view(a)
    assert (view["state"], view["error"], view["total"]) == ("ready", transcript_queue.STOPPED, 0)
    assert transcript_track.rows(Path(a)) is None


def test_the_text_goes_when_the_film_leaves_the_room(desk):
    a, _b, c = desk.films
    desk.reader.start(a)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, a) == "finished")
    desk.reader.start(c)
    settle(lambda: len(desk.children) == 2)
    desk.reader.keep([a])
    settle(lambda: not desk.reader._working)
    assert transcript_track.rows(Path(a)) and transcript_track.find(c) is None
    desk.reader.keep([])
    assert transcript_track.rows(Path(a)) is None and transcript_track._texts == []


def test_refusals_are_one_plain_sentence_each(desk, tmp_path):
    silent = tmp_path / "silent.mkv"
    silent.write_bytes(b"x")
    assert desk.reader.start("server:film:7") == transcript_queue.NO_FILE
    assert desk.reader.start(str(silent)) == subtitle_engine.FAILURES["no_audio"]
    assert "no such soundtrack" in desk.reader.start(desk.films[0], 4)
    assert desk.children == []


def test_a_player_is_told_when_the_words_are_of_another_soundtrack(desk):
    film = desk.films[1]
    desk.reader.start(film)  # the English one, as a TV would play it
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    settle(lambda: desk.reader.view(film)["total"] == 1)
    first, second = transcript_track.rows(Path(film), 0), transcript_track.rows(Path(film), 1)
    assert first["soundtrack"].startswith("ENG") and second["soundtrack"] == ""
    assert (second["language"], second["growing"], second["cues"]) == ("en", True, [[1, 3, "hello", 0]])
    say(desk.children[0], 5, "again")
    settle(lambda: desk.reader.view(film)["total"] == 2)
    assert transcript_track.rows(Path(film))["revision"] != first["revision"]


@pytest.mark.parametrize("words", ["", "Short.", "one two three four five six seven eight nine ten eleven twelve",
                                   "このあいだ友だちと一緒に新しい映画館へ行って長い映画を見ました"])
def test_long_lines_are_folded_and_no_word_is_lost(words):
    folded = transcript_track.lines(words)
    wide = not words.isascii()
    assert folded.replace("\n", "" if wide else " ") == words
    assert all(len(line) <= (transcript_track.WIDE_LINE if wide else transcript_track.LINE) for line in folded.split("\n"))


@pytest.fixture
def house(desk, tmp_path, monkeypatch):
    """The room itself: the queue above and a TV."""
    room = Room(tmp_path, monkeypatch)
    room.queue, room.transcripts, room._transcripts = desk.films, desk.reader, desk.reader
    room.port.preview_media = lambda media: SimpleNamespace(path=media, audio_streams=[streamer.AudioTrack(0, "aac", 2, "eng")])
    room.casts = []

    def popen(command, **_kw):
        room.casts.append(command)
        return room.child

    room.speech._popen = popen
    yield room
    room.speech.stop()


def ask(house, op, film, host=True, **more):
    result = portal_transcript.apply(house, {"op": op, "film": film, "_portal_host": host, **more})
    return result["_answer"]()


def test_guests_read_and_only_the_host_starts(house, desk):
    film = queue_metadata.portal_queue_id(desk.films[0])
    for op in ("start_full", "stop"):
        with pytest.raises(PortalRequestError) as refused:
            ask(house, op, film, host=False)
        assert refused.value.status == 403
    assert ask(house, "cues", film, host=False)["can_control"] is False
    assert ask(house, "start_full", film)["state"] in ("running", "waiting")
    settle(lambda: desk.children)
    assert ask(house, "cues", film, host=False)["state"] == "running"
    ask(house, "stop", film)
    settle(lambda: ask(house, "cues", film)["state"] == "ready")


def test_a_queue_item_that_is_gone_or_from_youtube_is_refused(house, desk, monkeypatch):
    with pytest.raises(PortalRequestError) as gone:
        ask(house, "cues", "feedfacefeed")
    assert gone.value.status == 404
    monkeypatch.setattr(native_youtube, "video_id", lambda item: "x" * 11)
    with pytest.raises(PortalRequestError, match="its own captions"):
        ask(house, "start_full", queue_metadata.portal_queue_id(desk.films[0]))


def test_casting_a_film_that_was_read_in_the_queue_shows_its_text_at_once(house, desk):
    film = desk.films[0]
    desk.reader.start(film)
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    house.media = film
    view = portal_transcript.apply(house, {"op": "start_full", "_portal_host": True, "cast_session": 0})
    assert view["state"] == "finished" and house.casts == []
    assert portal_transcript.apply(house, {"op": "cues", "_portal_host": True})["cues"][0]["text"] == "hello"
    house.speech.stop(discard=True)  # the cast ends; the film is still in the queue
    assert state(desk, film) == "finished"


def test_the_text_of_a_cast_alone_still_goes_with_the_cast(house, monkeypatch):
    portal_transcript.apply(house, {"op": "start", "_portal_host": True})
    say(house.child, 100, "hello")
    settle(lambda: transcript_track.rows(Path(house.media)) and transcript_track.rows(Path(house.media))["cues"])
    house.child.say(finished=True)
    settle(lambda: not transcript_track.rows(Path(house.media))["growing"])
    house.speech.stop(discard=True)
    assert transcript_track.rows(Path(house.media)) is None


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_view_opened_for_a_queued_film_asks_and_starts_for_that_film():
    page = _PAGE.replace('state:"finished",ending:"This soundtrack is silent."', 'state:"waiting",place:2').replace(
        "cast_session:7", "cast_session:null").replace("shortcutState={active:true}", "shortcutState={active:false};global.window=global")
    page = page.split("  eval(SCRIPT)")[0] + """
  eval(SCRIPT);await window.scTranscript("abc","Film B");
  const seen={status:get("transcriptViewStatus").textContent,title:get("transcriptTitle").textContent,
    start:!get("transcriptViewStart").hidden,stop:get("transcriptViewStop").textContent};
  reply.state="ready";await get("transcriptViewStop").handlers.click();
  seen.again=!get("transcriptViewStart").hidden&&!get("transcriptViewStart").disabled;
  await get("transcriptViewStart").handlers.click();
  reply.can_control=false;await get("transcriptViewStop").handlers.click();seen.guest=get("transcriptViewStatus").textContent;
  seen.films=[...new Set(posts.map(p=>p.film))];seen.sent=posts.filter(p=>p.op==="start_full");console.log(JSON.stringify(seen))})();"""
    source = f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{page}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr[-800:]
    assert json.loads(done.stdout) == {
        "status": "Waiting: 2 films are read before this one.", "title": "Film B", "start": False, "stop": "Cancel",
        "again": True, "guest": "No transcript yet. The host can start this.", "films": ["abc"],
        "sent": [{"op": "start_full", "film": "abc"}]}


@pytest.fixture
def encoder():
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("requires FFmpeg")
    made = subprocess.Popen([ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc=s=640x360:d=9999", "-f", "null", "-"])
    yield made
    made.kill()
    made.wait()


def _seen_at_work(encoder):
    looks = transcript_queue.Conversions()
    looks()
    until = time.monotonic() + 3
    while time.monotonic() < until:
        threading.Event().wait(0.3)
        if looks():
            return True
    return False


def test_the_encoder_of_a_cast_makes_the_reader_stand_still(monkeypatch, encoder):
    monkeypatch.setattr(transcript_queue, "LOOK", 0.1)
    assert _seen_at_work(encoder) is True


def test_the_encoder_of_a_browser_does_not(monkeypatch, encoder):
    monkeypatch.setattr(transcript_queue, "LOOK", 0.1)
    monkeypatch.setattr(portal_media, "converting", {encoder.pid})
    assert _seen_at_work(encoder) is False


def test_a_browser_conversion_is_known_while_it_lasts(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "ffmpeg")
    seen, chunks = [], [b"abc", b""]
    pipe = SimpleNamespace(read=lambda _n: chunks.pop(0), close=lambda: None)
    process = SimpleNamespace(pid=2**30, stdout=pipe, poll=lambda: 0, kill=lambda: None, wait=lambda **_kw: 0)
    handler = SimpleNamespace(wfile=SimpleNamespace(write=lambda _data: seen.append(set(portal_media.converting))))
    portal_media.serve_transcode(handler, film, "video", 0, "video/mp4", write_headers=lambda *_a: None, popen=lambda *_a, **_kw: process)
    assert seen == [{2**30}] and portal_media.converting == set()


def test_a_page_is_told_when_a_conversion_leaves_nothing_to_read_with(desk, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(transcript_queue, "time", SimpleNamespace(monotonic=lambda: now[0]))
    why = lambda: desk.reader.view(desk.films[0])["why"]  # noqa: E731
    desk.reader.start(desk.films[0])
    settle(lambda: desk.children)
    now[0] += 61
    threading.Event().wait(0.05)
    assert why() == ""  # a slow computer, but nothing is being converted
    monkeypatch.setattr(portal_media, "converting", {1})
    settle(lambda: why() == transcript_queue.BUSY)
    assert desk.reader.view(desk.films[0])["slow"] is True
    say(desk.children[0], 1.0, "on it goes")
    settle(lambda: why() == "")
    assert "pos -1000" not in desk.children[0].stdin.getvalue()  # it was never told to stand still


def test_films_are_read_without_a_press_only_when_the_host_wants_that(desk, monkeypatch):
    a, b, c = desk.films
    wanted = []
    desk.reader._unasked = lambda: bool(wanted)
    desk.reader.keep([a, b])
    assert desk.reader._jobs == [] and not desk.children
    wanted.append(True)
    video = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    desk.reader.keep([a, video, b])
    settle(lambda: [job.film for job in desk.reader._jobs] == [a, b] and desk.children)
    desk.reader.cancel(a)
    settle(lambda: len(desk.children) == 2)  # b
    desk.reader.keep([a, b, c])
    settle(lambda: [job.film for job in desk.reader._jobs] == [b, c])  # what was cancelled stays so
    desk.reader.keep([b])
    desk.reader.keep([b, a])  # a left the room and is new again
    settle(lambda: [job.film for job in desk.reader._jobs] == [b, a])


def test_films_beyond_the_limit_are_read_when_there_is_room_again(desk, monkeypatch):
    monkeypatch.setattr(transcript_queue, "MAX_JOBS", 2)
    desk.reader._unasked = lambda: True
    desk.reader.keep(desk.films)
    settle(lambda: desk.children and desk.films[2] not in desk.reader._offered)
    assert len(desk.reader._jobs) == 2
    end(desk.children[0])
    settle(lambda: desk.reader.keep(desk.films) or [job.film for job in desk.reader._jobs] == desk.films[1:])


def test_nothing_is_read_by_itself_without_the_engine(desk):
    desk.reader._unasked = lambda: True
    desk.reader._engine.ready = lambda: False
    desk.reader.keep(desk.films)
    assert desk.reader._offered == set() and desk.reader._jobs == []
    desk.reader._engine.ready = lambda: True  # installed since
    desk.reader.keep(desk.films)
    settle(lambda: desk.reader._jobs)


@pytest.fixture
def both(house, desk):
    """Both settings on: films of Up Next are read ahead, and a film that plays is transcribed by itself."""
    house.cfg, house._speech, house._auto_tried = {"auto_transcript": True}, house.speech, None
    house.held_items = lambda: desk.films
    desk.reader._unasked = lambda: True
    house.publish = lambda: (portal_transcript.watch(house), transcript_auto.watch(house))
    return house


def test_a_film_read_ahead_is_not_read_again_when_it_plays(both, desk):
    desk.films[:] = film, = desk.films[:1]
    both.status = "idle"
    both.publish()
    settle(lambda: desk.children)
    say(desk.children[0], 1, "hello")
    end(desk.children[0])
    settle(lambda: state(desk, film) == "finished")
    both.media, both.status = film, "playing"
    both.publish()
    assert both.casts == [] and both.ask()["state"] == "finished"


def test_a_film_transcribed_by_itself_is_read_in_the_language_the_tv_plays(both, desk):
    both.media, desk.films[:] = desk.films[1], []
    both.port.preview_media = lambda media: SimpleNamespace(path=media, audio_streams=[
        streamer.AudioTrack(n, "aac", 2, ("fra", "eng")[n], default=n == 1) for n in range(2)])
    both.publish()
    assert [command[4:] for command in both.casts] == [[both.media, "100.000", "ffmpeg", "1"]]
