"""Local speech transcript (#8530): install on request only, cues follow playback, honest states."""
import io
import json
from types import SimpleNamespace

import pytest

import portal_transcript
import subtitle_engine
import subtitle_transcribe
from portal_errors import PortalRequestError


class Child:
    def __init__(self, rows):
        self.stdout = [json.dumps(row) + "\n" for row in rows]
        self.stdin = io.StringIO()
        self.killed = False

    def wait(self):
        return 0

    def kill(self):
        self.killed = True


def engine(tmp_path, *, present=True, ready=True, rows=(), free=10**10, ran=None):
    folder = tmp_path / "model"
    if ready:
        folder.mkdir()
        (folder / "ready").write_text("tiny")
    child = Child(rows)
    built = subtitle_engine.SpeechEngine(
        run=lambda command, **_kw: ran.append(command), popen=lambda *a, **kw: child,
        present=lambda: present, can_install=lambda: False, folder=lambda: folder, free_bytes=lambda: free)
    return built, child


def test_missing_engine_is_said_plainly_and_nothing_is_installed(tmp_path):
    ran = []
    speech, _child = engine(tmp_path, present=False, ready=False, ran=ran)
    assert speech.view(None, None)["state"] == "unavailable"
    assert speech.install() is False and ran == []
    assert "not installed" in speech.start("/x.mkv", 0, 0, "ffmpeg")


def test_cues_show_at_the_playback_position_and_stop_with_the_film(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, child = engine(tmp_path, rows=[{"cue": {"start": 10, "end": 12, "text": " hello  there "}}])
    assert speech.start(str(film), 10, 100, "ffmpeg") == ""
    for thread in __import__("threading").enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    assert speech.view(str(film), 11.0)["line"] == "hello there"
    assert speech.view(str(film), 40.0)["line"] == ""
    assert speech.view(None, None)["cues"] == 0


def test_low_memory_refuses_and_child_emits_cues_in_film_time(tmp_path, monkeypatch, capsys):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, _child = engine(tmp_path, free=1)
    assert "memory" in speech.start(str(film), 0, 0, "ffmpeg")
    chunks = iter([True, False])
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: next(chunks))
    segment = SimpleNamespace(start=1.0, end=2.0, text=" hi ", avg_logprob=-0.1)
    model = SimpleNamespace(transcribe=lambda *a, **kw: (
        [segment], SimpleNamespace(language="fr", language_probability=0.9)))
    import queue
    subtitle_transcribe.run(model, str(film), 50.0, "ffmpeg", queue.Queue())
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["cue"]["start"] == 51.0 and rows[0]["cue"]["language"] == "fr"
    assert rows[-1] == {"finished": True}
    chunks = iter([True, False])
    seek: queue.Queue = queue.Queue()
    seek.put(600.0)
    subtitle_transcribe.run(model, str(film), 50.0, "ffmpeg", seek)
    assert json.loads(capsys.readouterr().out.splitlines()[0])["cue"]["start"] == 601.0


def test_install_is_host_only_and_needs_the_background_room(tmp_path):
    assert portal_transcript.OPS["install"] == "room:host"
    with pytest.raises(PortalRequestError):
        portal_transcript.apply(SimpleNamespace(), {"op": "status"})
    errors = []
    server = SimpleNamespace(session_participant=lambda t: "p", _session_key=lambda t: "k",
                             session_key_has_capability=lambda key, cap: cap == "room:write",
                             dispatch=lambda *a: pytest.fail("a guest must not install"))
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "t",
                              _error=lambda status, message: errors.append(status))
    portal_transcript.respond(handler, {"op": "install"})
    assert errors == [403]
