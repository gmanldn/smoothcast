"""Preparing a song: order of work, restart, cancelling, and never claiming what was not heard."""
from __future__ import annotations

import io
import json
from pathlib import Path
import threading
import time

import pytest

import karaoke_check
import karaoke_prepare
import karaoke_profiles
import portal_screen_lyrics

RECORDING = "sha256:" + "a" * 64


def _placed(*sure, start=1.0):
    return [{"t": start + 2 * i, "end": start + 2 * i + 1, "text": f"line {i}", "sure": s,
             "words": [{"t": start + 2 * i, "end": start + 2 * i + 0.4, "text": "line "},
                       {"t": start + 2 * i + 0.5, "end": start + 2 * i + 1, "text": str(i)}]}
            for i, s in enumerate(sure)]


def test_another_songs_words_change_nothing_and_say_so():
    document, said = karaoke_check.settle(RECORDING, _placed(-4.6, -5.0, -5.5), None, True)
    assert document is None and said["outcome"] == "unsure"


def test_a_line_that_was_not_heard_keeps_line_timing_only():
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -5, -1), None, True)
    assert said["outcome"] == "partly"
    assert [bool(line["words"]) for line in document["lines"]] == [True, True, False, True]
    assert document["checked"] and document["source"] == "aligned"


def test_words_only_the_speech_model_heard_are_not_shown():
    document, said = karaoke_check.settle(RECORDING, _placed(-5, -4, -6, -3.5, -4, -9), None, False)
    assert document is None and said["outcome"] == "nothing"
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -6, -1, -1), None, False)
    assert document["source"] == "heard" and len(document["lines"]) == 4


def test_a_persons_own_word_times_stay_when_the_voice_agrees():
    own = {"recording": RECORDING, "source": "file-tags", "kind": "word", "checked": False,
           "lines": [{k: v for k, v in line.items() if k != "sure"} for line in _placed(0, 0, 0, start=1.05)]}
    document, _said = karaoke_check.settle(RECORDING, _placed(-1, -1, -1), own, True)
    assert document["checked"] and document["lines"] == own["lines"]
    late = {**own, "lines": [{**line, "t": line["t"] + 3} for line in own["lines"]]}
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -1), late, True)
    assert document["source"] == "aligned" and said["shift"] == -3.05


class _Child:
    """Stands in for the model process: does its work only when the test lets it."""

    def __init__(self, room, command, **_given) -> None:
        self.room, self.stdin, self.returncode = room, io.StringIO(), None
        self.killed = threading.Event()
        room.children.append(self)
        self.stdout = self._speak()

    def _speak(self):
        yield json.dumps({"step": "voice", "seconds": 5, "length": 10}) + "\n"
        while not self.room.let.wait(0.01):
            if self.killed.is_set():
                return
        order = json.loads(self.stdin.getvalue().splitlines()[0])
        self.room.orders.append(order)
        (Path(order["work"]) / "music.m4a").write_bytes(b"music")
        (Path(order["work"]) / "result.json").write_text(json.dumps(self.room.result), encoding="utf-8")
        yield "a library's stray print\n"

    def kill(self):
        self.killed.set()

    def wait(self):
        return -9 if self.killed.is_set() and not self.room.let.is_set() else 0


class _Room:
    def __init__(self, tmp_path) -> None:
        self.folder, self.models = tmp_path / "karaoke", tmp_path / "models"
        self.models.mkdir()
        (self.models / "ready").write_text("1")
        self.children, self.orders, self.let = [], [], threading.Event()
        self.result = {"melody": {"hop": 0.02, "hz": [220.0], "sure": [0.9]}, "placed": _placed(-1, -1, -1)}
        self.closing, self.free = threading.Event(), 8 << 30
        self.songs = portal_screen_lyrics.Songs(karaoke_profiles.Profiles(lambda: self.folder))

    def start(self):
        self.closing = threading.Event()
        return karaoke_prepare.Preparer(
            self.songs, folder=lambda: self.folder, models=lambda: self.models,
            popen=lambda command, **given: _Child(self, command, **given), present=lambda: True,
            can_install=lambda: True, free_bytes=lambda: self.free, ffmpeg=lambda: "ffmpeg", closing=self.closing)


def _until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.01)


@pytest.fixture
def room(tmp_path):
    room = _Room(tmp_path)
    yield room
    room.closing.set()
    room.let.set()


def _song(folder, name="one.mp3", words="line 0\nline 1\nline 2"):
    song = folder / name
    song.write_bytes(name.encode())
    song.with_suffix(".txt").write_text(words, encoding="utf-8")
    return str(song)


def _state(owner, song):
    return owner.view(song).get("song", {}).get("state")


def test_a_prepared_song_is_used_at_once_and_after_a_restart(room, tmp_path):
    song = _song(tmp_path)
    owner = room.start()
    assert owner.start([song]) == ""
    _until(lambda: _state(owner, song) == "running" and owner.view(song)["song"]["step"] == "voice")
    assert 0 < owner.view(song)["song"]["part"] < 0.1
    room.let.set()
    _until(lambda: _state(owner, song) == "done")
    assert room.orders[0]["rows"] == ["line 0", "line 1", "line 2"]
    for _again in range(2):
        shown = room.songs.lyrics(song)
        assert shown["document"]["source"] == "aligned" and shown["document"]["checked"]
        assert shown["document"]["reference"]["hz"] == [220.0]
        assert shown["music"] and room.songs.music(song).read_bytes() == b"music"
        room.songs = portal_screen_lyrics.Songs(karaoke_profiles.Profiles(lambda: room.folder))
    assert not list((room.folder / "work").iterdir())


def test_an_interrupted_song_goes_on_after_a_restart_and_a_cancelled_one_does_not(room, tmp_path):
    first, second = _song(tmp_path), _song(tmp_path, "two.mp3")
    owner = room.start()
    assert owner.start([first, second]) == ""
    _until(lambda: room.children)
    assert owner.view(second)["song"] == {"state": "waiting", "ahead": 1}
    owner.cancel(second)
    room.closing.set()
    _until(lambda: room.children[0].killed.is_set())
    again = room.start()
    _until(lambda: len(room.children) == 2)
    assert _state(again, second) is None
    room.let.set()
    _until(lambda: _state(again, first) == "done")


def test_cancelling_the_running_song_stops_it_and_starts_the_next(room, tmp_path):
    first, second = _song(tmp_path), _song(tmp_path, "two.mp3")
    owner = room.start()
    owner.start([first, second])
    _until(lambda: room.children)
    owner.cancel(first)
    _until(lambda: len(room.children) == 2)
    assert room.children[0].killed.is_set() and _state(owner, first) is None
    assert room.songs.lyrics(first)["state"] == "untimed"


def test_without_enough_memory_the_song_waits_and_says_why(room, tmp_path):
    room.free = 0
    song = _song(tmp_path)
    owner = room.start()
    owner.start([song])
    _until(lambda: owner.view(song)["song"].get("step") == "memory")
    assert not room.children
    owner.cancel(song)


def test_nothing_starts_before_the_host_installed_it(room, tmp_path):
    (room.models / "ready").unlink()
    owner = room.start()
    assert "not installed" in owner.start([_song(tmp_path)])
    view = owner.view()
    assert view["state"] == "missing" and view["download_mb"] and "MIT" in view["licences"]
    assert not room.children


def test_a_song_whose_file_is_gone_or_result_is_missing_says_so(room, tmp_path):
    song = _song(tmp_path)
    owner = room.start()
    owner.start([str(tmp_path / "gone.mp3")])
    _until(lambda: _state(owner, str(tmp_path / "gone.mp3")) == "failed")
    owner.start([song])
    _until(lambda: room.children)
    room.children[0].kill()
    _until(lambda: _state(owner, song) == "failed")
    assert owner.view(song)["song"]["problem"] == karaoke_prepare.STOPPED
