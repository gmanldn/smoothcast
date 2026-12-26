"""Speech-recognised captions on the TV (#8530): opt-in, few restarts, stands down when changed."""
import io
import json
import queue
import threading
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
from headless_portal_subtitles import HeadlessSubtitlesMixin
import portal_transcript
import subtitle_engine
import subtitle_transcribe
import transcript_tv
from portal_errors import PortalRequestError


class Port(subs.CastReceiverSubtitlesMixin):
    def preview_media(self, media):
        return object()


class Child:
    def __init__(self):
        self.rows = queue.Queue()
        self.stdout = iter(self.rows.get, None)
        self.stdin = io.StringIO()

    def say(self, **row):
        self.rows.put(json.dumps(row))

    def wait(self):
        return 0

    def kill(self):
        self.rows.put(None)


def settle(check):
    for _ in range(200):
        if check():
            return
        threading.Event().wait(0.01)
    raise AssertionError("the transcript reader did not catch up")


class Room:
    """A film on a fake TV whose subtitle restart goes through the real port mixin."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr(transcript_tv, "folder", lambda: tmp_path / "captions")
        film = tmp_path / "a.mkv"
        film.write_bytes(b"x")
        self.media, self.position, self.status, self.loading = str(film), 100.0, "playing", False
        self.info = SimpleNamespace(path=film, subtitle_tracks=[], is_audio_only=False, browser_source=None)
        self.port, self.restarts, self.live = Port(), [], "PLAYING"
        self.port.live_state = lambda media: self.live
        self.args = self.port._subtitle_args(self.media, self.info, {"subs": "auto"})
        model = tmp_path / "model"
        model.mkdir()
        (model / "ready").write_text("tiny")
        self.child = Child()
        self.speech = subtitle_engine.SpeechEngine(
            popen=lambda *a, **kw: self.child, present=lambda: True, folder=lambda: model,
            free_bytes=lambda: 10**10)
        self.speech_ffmpeg = lambda: "ffmpeg"
        self.owner = SimpleNamespace(
            room=SimpleNamespace(snapshot=self.snapshot), loading=lambda: self.loading,
            playback_display=lambda item: None if self.loading else (self.position, 7200.0),
            playback_duration=lambda item: 7200.0, subtitle_view=self.port.subtitle_view,
            offer_generated_subtitles=self.port.offer_generated, handle=self.handle,
            cast_session=0, _port=self.port, bound_port=lambda: self.port)

    def snapshot(self):
        idle = self.status == "idle"
        return {"playback": {"owner": "core", "status": self.status, "item": None if idle else self.media}}

    def handle(self, command, args, **_kw):
        assert command == "subtitles"
        if not self.port.choose_subtitle(self.media, **args):
            return {"accepted": False}
        self.args = self.port._subtitle_args(self.media, self.info, {"subs": "auto"})
        self.restarts.append(self.position)
        return {"accepted": True}

    def _publish_portal_status(self):
        pass

    def ask(self, op="status", who="host", host=True):
        return portal_transcript.apply(self, {"op": op, "_portal_auth_key": who, "_portal_host": host})

    def new_cast(self):
        from headless_owner import HeadlessOwner

        HeadlessOwner._new_cast_session(self.owner)
        self.args = self.port._subtitle_args(self.media, self.info, {"subs": "auto"})

    def publish(self):
        portal_transcript.watch(SimpleNamespace(_speech=self.speech, owner=self.owner))

    def heard(self, start, done, text="hello"):
        self.child.say(cue={"start": start, "end": start + 2, "text": text})
        self.child.say(done=done)
        settle(lambda: self.speech.transcript()[1] >= done)

    def finish(self):
        self.child.say(finished=True)
        settle(lambda: self.speech.transcript()[2])


@pytest.fixture
def room(tmp_path, monkeypatch):
    built = Room(tmp_path, monkeypatch)
    built.ask("start")
    yield built
    built.speech.stop()


def test_nothing_reaches_the_tv_without_asking(room):
    room.heard(110, 2000)
    room.finish()
    assert room.ask()["tv_wanted"] is False and room.restarts == []
    assert "all" not in room.child.stdin.getvalue()


def test_one_restart_when_far_ahead_and_another_only_when_they_run_out(room):
    room.ask("tv_on")
    assert "all\n" in room.child.stdin.getvalue()
    room.heard(110, 400, "one <i>two</i> {\\an8}")
    assert room.ask()["follow"] is True and room.restarts == []
    room.heard(500, 720)
    assert "Restarting" in room.ask()["tv_note"] and room.restarts == [100.0]
    path = room.args["subs_file"]
    assert room.args["burn_subs"] is True and "00:01:50,000 --> 00:01:52,000\none itwo/i an8" in path.read_text()
    room.heard(900, 2000)
    assert "reach 00:12:00" in room.ask()["tv_note"] and room.restarts == [100.0]
    room.position = 710.0
    room.ask()
    assert room.restarts == [100.0, 710.0] and "00:15:00,000" in path.read_text()
    room.finish()
    assert room.ask()["tv_wanted"] is False  # nothing further to add
    assert len(room.restarts) == 2


def test_a_complete_short_transcript_restarts_once_and_not_while_paused(room):
    room.ask("tv_on")
    room.heard(110, 130)
    room.finish()
    room.status = "paused"
    room.ask()
    assert room.restarts == []
    room.status = "playing"
    room.ask()
    assert "complete" in room.ask()["tv_note"] and room.restarts == [100.0]


def test_the_viewer_changing_subtitles_stands_it_down(room):
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    room.handle("subtitles", {"index": subs.OFF})
    room.position = 790.0
    room.heard(900, 2000)
    result = room.ask()
    assert result["tv_wanted"] is False and result["tv_note"] == transcript_tv.CHANGED
    assert len(room.restarts) == 2


def test_a_subtitle_choice_made_before_the_first_restart_is_kept(room):
    room.info.path.with_suffix(".srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n")
    room.args = room.port._subtitle_args(room.media, room.info, {"subs": "auto"})
    assert room.port.subtitle_view(room.media)["selected"] != subs.OFF
    room.ask("tv_on")
    room.handle("subtitles", {"index": subs.OFF})
    room.heard(110, 800)
    result = room.ask()
    assert result["tv_wanted"] is False and result["tv_note"] == transcript_tv.RECHOSEN
    assert len(room.restarts) == 1


def test_the_restart_releasing_the_room_keeps_the_transcript(room):
    room.heard(110, 130)
    room.status, room.loading = "idle", True
    assert room.ask()["cues"] == 1


def test_another_film_discards_the_file_and_it_is_never_burned_in_again(room):
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    path = room.args["subs_file"]
    room.status = "idle"
    room.ask()
    assert not path.exists()
    assert room.port._subtitle_args(room.media, room.info, {"subs": "auto"})["burn_subs"] is False


def test_no_picture_or_no_transcript_is_refused_plainly(room):
    room.info.is_audio_only = True
    room.port._subtitle_args(room.media, room.info, {})
    with pytest.raises(PortalRequestError, match="burned"):
        room.ask("tv_on")
    room.info.is_audio_only = False
    room.port._subtitle_args(room.media, room.info, {})
    room.ask("stop")
    with pytest.raises(PortalRequestError, match="Start the transcript"):
        room.ask("tv_on")
    assert room.restarts == []


def test_the_subtitle_picker_names_the_generated_row(room):
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    picker = HeadlessSubtitlesMixin()
    picker.owner = SimpleNamespace(subtitle_view=room.port.subtitle_view, _load_generation=1, loading=lambda: False)
    status = picker._subtitle_status(room.media)
    labels = {row["label"]: row["id"] for row in status["subtitle_tracks"]}
    assert status["selected_subtitle_track"] == labels[subs.GENERATED_LABEL]


def test_the_child_reads_the_whole_film_only_when_told(monkeypatch, capsys):
    starts = []
    monkeypatch.setattr(subtitle_transcribe, "extract",
                        lambda _f, _s, start, _t, _n: starts.append(start) or False)
    monkeypatch.setattr(subtitle_transcribe.sys, "stdin", io.StringIO("all\npos nan\npos 5\n"))
    heard: queue.Queue = queue.Queue()
    subtitle_transcribe._read_positions(heard)
    assert [heard.get() for _ in range(3)] == [float("inf"), 5.0, None]
    lines: queue.Queue = queue.Queue()
    lines.put(float("inf"))
    subtitle_transcribe.run(None, "film", 500.0, "ffmpeg", lines)
    assert starts == [500.0, 0.0]  # to the end, then the part before the start


def test_whole_film_reading_still_ends_when_the_page_has_gone(monkeypatch, capsys):
    clock = iter([0.0, subtitle_transcribe.WHOLE_IDLE_EXIT + 1])
    monkeypatch.setattr(subtitle_transcribe.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: pytest.fail("nobody is watching"))
    lines: queue.Queue = queue.Queue()
    lines.put(float("inf"))
    subtitle_transcribe.run(None, "film", 0.0, "ffmpeg", lines)


def test_the_owner_offers_the_file_only_while_it_holds_the_tv():
    from headless_owner import HeadlessOwner

    offered = []
    owner = HeadlessOwner.__new__(HeadlessOwner)
    owner._port = SimpleNamespace(offer_generated=lambda media, path: offered.append(media) or True)
    owner.own_playback = lambda: False
    assert owner.offer_generated_subtitles("/a.mkv", None) is False and offered == []
    owner.own_playback = lambda: True
    assert owner.offer_generated_subtitles("/a.mkv", None) is True and offered == ["/a.mkv"]


def test_a_stop_and_recast_between_polls_is_never_restarted(room):
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    assert room.args["burn_subs"] is True
    room.new_cast()  # the same film again, with no page asking in between
    assert room.args["burn_subs"] is False
    room.position = 900.0
    room.heard(900, 2000)
    result = room.ask()
    assert result["tv_wanted"] is False and result["tv_note"] == transcript_tv.NEW_CAST
    assert room.restarts == [100.0]


def test_stop_and_a_new_cast_end_whole_film_work_with_no_page_open(room):
    room.ask("tv_on")
    room.new_cast()
    room.publish()
    assert room.speech.tv.wanted is False and room.child.stdin.getvalue().endswith("limit\n")
    room.status = "idle"
    room.publish()
    assert room.speech.item == ""


def test_tv_off_puts_the_look_ahead_limit_back(room, monkeypatch):
    room.ask("tv_on")
    room.ask("tv_off")
    assert room.child.stdin.getvalue().count("limit\n") == 1
    monkeypatch.setattr(subtitle_transcribe, "IDLE_EXIT", 0.01)
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: pytest.fail("the limit was not restored"))
    lines: queue.Queue = queue.Queue()
    for line in (float("inf"), float("-inf"), 0.0):  # playback far behind the transcript
        lines.put(line)
    subtitle_transcribe.run(None, "film", 500.0, "ffmpeg", lines)


def test_guests_read_the_text_but_control_nothing(room):
    for op in ("start", "stop", "tv_on", "tv_off", "install"):
        with pytest.raises(PortalRequestError) as refused:
            room.ask(op, who="guest", host=False)
        assert refused.value.status == 403
    assert room.speech.item == room.media
    room.ask("tv_on")
    room.heard(110, 800)
    seen = room.ask(who="guest", host=False)
    assert seen["can_control"] is False and seen["cues"] == 1 and room.restarts == []
    room.ask()
    assert room.restarts == [100.0]


@pytest.mark.parametrize("live", ["PAUSED", None, ""])
def test_captions_never_reload_a_tv_that_is_not_playing_our_stream(room, live):
    room.live = live  # the cached status still says playing
    room.ask("tv_on")
    room.heard(110, 800)
    view = room.ask()
    assert room.restarts == [] and view["tv_wanted"] is (live != "")
    room.live = "PLAYING"
    room.ask()
    assert room.restarts == []  # backed off, or stood down: no read on every poll


def test_a_held_restart_happens_once_the_tv_plays_again(room, monkeypatch):
    monkeypatch.setattr(transcript_tv, "REREAD", 0.0)
    room.live = "PAUSED"
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    room.live = "PLAYING"
    room.ask()
    assert room.restarts == [100.0]


def test_captions_that_will_not_burn_in_are_reported_truthfully(room):
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    assert room.port._drop_failed_subtitles(room.media, None) is True
    room.port._subtitle_args(room.media, room.info, {"subs": "auto"})
    view = room.ask()
    assert view["tv_wanted"] is False and view["tv_note"] == transcript_tv.BURN_FAILED


def test_low_memory_stops_the_transcript(room):
    room.speech._free = lambda: 1
    room.child.say(done=110)
    settle(lambda: not room.speech.transcript()[3])
    assert room.ask()["error"] == subtitle_engine.LOW_MEMORY


def test_the_films_saved_subtitle_delay_is_kept(room):
    room.args = room.port._subtitle_args(room.media, room.info, {"subtitle_delay_by_file": {room.media: 700}})
    room.ask("tv_on")
    room.heard(110, 800)
    room.ask()
    assert room.args["subtitle_delay_ms"] == 0
    assert room.port.subtitle_view(room.media)["delay_ms"] == 700
    assert room.port.choose_subtitle(room.media, delay_ms=800) is False


def test_the_host_flag_comes_from_the_session_never_the_request():
    sent, refused = [], []
    for capabilities in ({"room:read"}, {"room:read", "room:host"}):
        server = SimpleNamespace(session_participant=lambda t: "p", _session_key=lambda t: "k",
                                 session_key_has_capability=lambda key, cap, held=capabilities: cap in held,
                                 dispatch=lambda _op, payload: sent.append(payload) or {})
        handler = SimpleNamespace(server=server, _cookie_token=lambda: "t", _send=lambda *a: None,
                                  _error=lambda *a: refused.append(a))
        for op in ("tv_on", "status"):
            portal_transcript.respond(handler, {"op": op, "_portal_host": True, "_portal_auth_key": "x"})
    assert refused == [(403, portal_transcript.HOST_ONLY)]
    assert [(p["op"], p["_portal_auth_key"], p["_portal_host"]) for p in sent] == [
        ("status", "k", False), ("tv_on", "k", True), ("status", "k", True)]


def test_caption_files_left_by_a_killed_run_are_swept(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript_tv, "folder", lambda: tmp_path)
    for name in ("a.srt", ".a.srt-x.tmp", "keep.txt"):
        (tmp_path / name).write_text("x")
    transcript_tv.sweep()
    assert [path.name for path in tmp_path.iterdir()] == ["keep.txt"]
