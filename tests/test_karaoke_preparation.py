"""Preparing a song: order of work, restart, cancelling, and never claiming what was not heard."""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

import heavy_model
import karaoke_audio
import karaoke_check
import karaoke_prepare
import karaoke_profiles
import model_files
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


def test_a_line_that_was_not_heard_gets_no_time_of_its_own():
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -5, -6, -1), None, True)
    assert said["outcome"] == "partly" and (said["sure"], said["lines"]) == (3, 5)
    lines = document["lines"]
    assert [bool(line["words"]) for line in lines] == [True, True, False, True]
    # On show from the end of the line before to the start of the next.
    assert (lines[2]["text"], lines[2]["t"], lines[2]["end"]) == ("line 2 / line 3", 4.0, 9.0)
    assert lines[2]["loose"] and not any("loose" in line for line in (lines[0], lines[1], lines[3]))
    assert document["checked"] and document["source"] == "aligned"


def test_words_only_the_speech_model_heard_are_not_shown():
    document, said = karaoke_check.settle(RECORDING, _placed(-5, -4.1, -6, -3.5, -4.2, -9), None, False)
    assert document is None and said["outcome"] == "nothing"
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -6, -1, -1), None, False)
    assert said["heard"] is True
    assert document["source"] == "heard" and len(document["lines"]) == 4


def test_a_persons_own_word_times_stay_when_the_voice_agrees():
    own = {"recording": RECORDING, "source": "file-tags", "kind": "word", "checked": False,
           "lines": [{k: v for k, v in line.items() if k != "sure"} for line in _placed(0, 0, 0, start=1.05)]}
    document, _said = karaoke_check.settle(RECORDING, _placed(-1, -1, -1), own, True)
    assert document["checked"] and document["lines"] == own["lines"]
    late = {**own, "lines": [{**line, "t": line["t"] + 3} for line in own["lines"]]}
    document, said = karaoke_check.settle(RECORDING, _placed(-1, -1, -1), late, True)
    assert document["source"] == "aligned" and said["shift"] == -3.05


def _melody(*agreeing):
    """Four seconds of one note per line, of which the given share is confirmed by the second way."""
    same = [int(at < share * 200) for share in agreeing for at in range(200)]
    return {"by": "rmvpe", "hop": 0.02, "hz": [220.0] * len(same), "same": same}


def _sung(count):
    return [{"t": 0.1 + 4 * n, "text": f"line {n}"} for n in range(count)]


def test_a_line_whose_notes_are_doubtful_is_not_judged():
    fit = karaoke_check.judge_by(_melody(1, 0.4, 0.5), _sung(3))
    assert fit["hz"] == [220.0] * 200 + [-1] * 200 + [220.0] * 200
    assert fit["unsure"] == 1 and "unfit" not in fit and "same" not in fit
    loose = [{"t": 0.0, "end": 4.0, "text": "somewhere here", "loose": True}, *_sung(1)]
    assert karaoke_check.judge_by(_melody(0, 0), loose)["unsure"] == 1  # only the line with a time
    short = {**_melody(0), "hz": [220.0] * 19 + [0.0] * 181}
    assert karaoke_check.judge_by(short, _sung(1))["unsure"] == 0  # too little melody to judge anyway


def test_a_song_with_mostly_doubtful_lines_gets_no_score_at_all():
    assert karaoke_check.judge_by(_melody(0, 0, 1), _sung(3))["unfit"] is True
    assert "unfit" not in karaoke_check.judge_by(_melody(0, 1), _sung(2))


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
        yield "7\n"  # which can look like JSON

    def kill(self):
        self.killed.set()

    def wait(self):
        return -9 if self.killed.is_set() and not self.room.let.is_set() else 0


class _Room:
    def __init__(self, tmp_path) -> None:
        self.folder, self.models = tmp_path / "karaoke", tmp_path / "models"
        self.models.mkdir()
        (self.models / "ready").write_text(karaoke_prepare.MODELS)
        self.children, self.orders, self.let = [], [], threading.Event()
        self.result = {"melody": {"by": "rmvpe", "hop": 0.02, "hz": [220.0], "same": [1]}, "placed": _placed(-1, -1, -1)}
        self.closing, self.free, self.total = threading.Event(), 8 << 30, 16 << 30
        self.songs = portal_screen_lyrics.Songs(karaoke_profiles.Profiles(lambda: self.folder))

    def start(self, **given):
        self.closing = threading.Event()
        return karaoke_prepare.Preparer(
            self.songs, folder=lambda: self.folder, models=lambda: self.models,
            popen=lambda command, **given: _Child(self, command, **given), present=lambda: True,
            can_install=lambda: True, free_bytes=lambda: self.free, total_bytes=lambda: self.total, ffmpeg=lambda: "ffmpeg", closing=self.closing, **given)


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
    assert not (room.folder / "jobs.json").exists()  # nothing to go on with at the next start


def test_what_an_older_version_installed_and_measured_is_not_relied_on(room, tmp_path):
    (room.models / "ready").write_text("1\n")  # the models of before the pitch model was one of them
    assert room.start().view()["state"] == "missing"
    song = _song(tmp_path)
    recording = room.songs.recording(song)
    document = karaoke_check.settle(recording, _placed(-1, -1, -1), None, True)[0]
    room.songs.profiles.save(recording, document=document, melody={"hop": 0.02, "hz": [220.0], "sure": [0.9]})
    shown = room.songs.lyrics(song)["document"]
    assert shown["lines"] and "reference" not in shown


def test_a_quit_during_the_download_leaves_no_song_waiting_for_ever(room, tmp_path):
    (room.models / "ready").unlink()
    owner, song, hold = room.start(), _song(tmp_path), threading.Event()
    owner._run = lambda *_command, **_given: hold.wait(10)
    assert owner.install() and owner.start([song]) == ""
    room.closing.set()
    hold.set()
    _until(lambda: not owner._installing)
    (room.models / "ready").unlink(missing_ok=True)
    again = room.start()
    assert again.view(song)["song"] == {"state": "failed", "problem": karaoke_prepare.NOT_YET}
    assert again.view()["waiting"] == 0 and not room.children


def test_the_host_is_told_once_that_a_song_is_ready_also_after_a_restart(room, tmp_path):
    owner, song, odd = room.start(), _song(tmp_path), _song(tmp_path, "odd.mp3")
    room.let.set()
    owner.start([song])
    _until(lambda: _state(owner, song) == "done")
    room.result = {**room.result, "placed": _placed(-6, -6, -6)}
    owner.start([odd])
    _until(lambda: _state(owner, odd) == "done")
    assert song in owner.sung and odd not in owner.sung
    later = room.start().sung
    assert song in later and later.waiting() == 1
    assert later.tell() == [song] and later.tell() == [] and later.waiting() == 0
    assert room.start().sung.tell() == []


def test_a_song_asked_for_with_the_download_waits_for_it_and_ends_when_it_fails(room, tmp_path):
    (room.models / "ready").unlink()
    owner, song, hold = room.start(), _song(tmp_path), threading.Event()

    def download(*_command, **_given):
        hold.wait(10)
        raise OSError("offline")

    owner._run = download
    assert owner.start([song]) != ""  # not without the download
    assert owner.install() and owner.start([song]) == ""
    assert owner.overview() == {song: {"state": "waiting", "ahead": 0}}
    hold.set()
    _until(lambda: _state(owner, song) == "failed")
    assert owner.view(song)["song"]["problem"] == karaoke_prepare.INSTALL_FAILED and not room.children


def _with_gigabytes(room, total, free):
    room.total, room.free = int(total * 2**30), int(free * 2**30)
    return room.start()


def test_a_computer_that_can_never_hold_the_models_is_told_so_beforehand(room, tmp_path):
    owner, song = _with_gigabytes(room, 1.9, 1.5), _song(tmp_path)
    assert owner.view()["state"] == "unavailable" and owner.view()["error"].startswith("This computer has 1.9 GB of memory in all.")
    assert owner.start([song]) == owner.view()["error"]
    (room.models / "ready").unlink()
    assert not owner.install()  # nor is anything downloaded in vain
    assert not room.children


def test_a_small_computer_prepares_songs_whose_words_are_known(room, tmp_path):
    owner = _with_gigabytes(room, 3, 1.5)
    known, unknown = _song(tmp_path), _song(tmp_path, "two.mp3", words="")
    room.let.set()
    assert owner.start([unknown, known]) == ""
    _until(lambda: _state(owner, known) == "done")
    said = owner.view(unknown)["song"]
    assert said["state"] == "failed" and said["problem"].endswith(karaoke_prepare.BY_EAR) and len(room.children) == 1


def test_memory_that_does_not_come_ends_the_wait_with_a_reason(room, tmp_path, monkeypatch):
    monkeypatch.setattr(karaoke_prepare, "WAIT_FOR_TURN", 0.01)
    monkeypatch.setattr(karaoke_prepare, "WAIT_FOR_MEMORY", 0.1)
    owner, song = _with_gigabytes(room, 3.8, 1.2), _song(tmp_path)  # 4 GB, and a browser is open
    owner.start([song])
    _until(lambda: _state(owner, song) == "failed")
    assert "needs 1.4 GB of free memory and this computer has 1.2 GB free. Close other programs" in owner.view(song)["song"]["problem"]
    assert not room.children and not karaoke_prepare.heavy_model.holder()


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


def test_a_song_taken_out_while_it_waits_leaves_nothing_of_an_earlier_start(room, tmp_path):
    song = _song(tmp_path)
    left = room.folder / "work" / room.songs.recording(song).split(":", 1)[1]
    left.mkdir(parents=True)
    (left / "voice.wav").write_bytes(b"the voice, from before SmoothCast was closed")
    room.free = 0
    owner = room.start()
    owner.start([song])
    _until(lambda: owner.view(song)["song"].get("step") == "memory")
    owner.cancel(song)
    _until(lambda: not left.exists())
    assert not room.children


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


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg unavailable")
def test_a_song_that_is_really_a_list_of_other_files_is_not_read(tmp_path):
    other, song = tmp_path / "private.wav", tmp_path / "song.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=1", str(other)], check=True, timeout=60)

    def heard(source):
        return subprocess.run(karaoke_audio.reader("ffmpeg", str(source)), capture_output=True, timeout=60).stdout

    assert len(heard(other)) > 300_000
    for text in ("ffconcat version 1.0\nfile private.wav\n", f"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:1,\n{other}\n#EXT-X-ENDLIST\n"):
        song.write_text(text, encoding="utf-8")
        assert heard(song) == b""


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


def _install(room, run, disk=50 << 30):
    (room.models / "ready").unlink(missing_ok=True)
    owner = room.start()
    owner._run, owner._free_disk = run, lambda: disk
    started = owner.install()
    _until(lambda: owner.view()["state"] != "installing")
    return started, owner


def test_a_download_that_breaks_off_or_fills_the_disk_says_so_and_can_be_tried_again(room):
    def fail(said):
        def run(command, **_given):
            raise subprocess.CalledProcessError(1, command, b"", said)
        return run

    started, owner = _install(room, fail(b"ConnectionError"))
    assert started and owner.view()["state"] == "missing"
    assert "internet connection" in owner.view()["error"] and not owner.ready()
    _started, owner = _install(room, fail(model_files.DISK_FULL.encode()))
    assert "not enough free disk space" in owner.view()["error"]
    ran = []
    started, owner = _install(room, lambda command, **_given: ran.append(command), disk=100 << 20)
    assert not started and not ran and "not enough free disk space" in owner.view()["error"]
    started, owner = _install(room, lambda command, **_given: ran.append(command))
    assert started and owner.view()["state"] == "ready" and owner.view()["error"] == ""


@pytest.mark.parametrize("problem,full", [
    (OSError(errno.ENOSPC, "No space left on device"), True),
    (RuntimeError("Task error: IO Error: No space left on device (os error 28)"), True),
    (RuntimeError("connection reset"), False)])
def test_a_full_disk_is_told_apart_and_the_unfinished_part_is_removed(tmp_path, monkeypatch, capsys, problem, full):
    whole, part = tmp_path / "vocals.onnx", tmp_path / ".cache" / "x.incomplete"
    part.parent.mkdir()
    part.write_bytes(b"part")
    whole.write_bytes(b"whole")
    asked = []

    def one(file, _place):
        assert not part.exists()  # left behind by the try before this one
        part.write_bytes(b"part")
        asked.append(file.name)
        raise problem

    monkeypatch.setattr(model_files, "_one", one)
    files = [model_files.Pinned("a/b", "1", "vocals.onnx", hashlib.sha256(b"whole").hexdigest()),
             model_files.Pinned("a/b", "1", "model.bin", "0" * 64)]
    with pytest.raises(type(problem)):
        model_files.fetch(tmp_path, files)
    assert asked == ["model.bin"]  # what arrived whole is not fetched again
    assert (model_files.DISK_FULL in capsys.readouterr().err) is full
    assert part.exists() is not full and whole.exists()


def test_a_file_that_is_not_the_pinned_one_is_not_kept(tmp_path, monkeypatch):
    def one(file, place):
        (place / file.name).write_bytes(b"something else")
        return place / file.name

    monkeypatch.setattr(model_files, "_one", one)
    with pytest.raises(ValueError, match="pinned"):
        model_files.fetch(tmp_path, [model_files.Pinned("a/b", "1", "model.bin", "0" * 64)])
    assert not (tmp_path / "model.bin").exists()


def test_a_song_waits_while_another_long_model_job_runs(room, tmp_path, monkeypatch):
    monkeypatch.setattr(karaoke_prepare, "WAIT_FOR_TURN", 0.02)
    song = _song(tmp_path)
    assert heavy_model.take("speech") and not heavy_model.take("karaoke")
    owner = room.start()
    owner.start([song])
    _until(lambda: owner.view(song)["song"].get("step") == "turn")
    assert not room.children
    heavy_model.release("speech")
    room.let.set()
    _until(lambda: _state(owner, song) == "done")
    assert heavy_model.holder() == ""


# A model download that never ends: it says who it is and waits. Runs the child's real start.
ENDLESS = """import os, pathlib, sys, threading, karaoke_child as child
def download(folder):
    (folder / "pid.part").write_text(str(os.getpid()))
    os.replace(folder / "pid.part", folder / "pid")
    threading.Event().wait(60)
child.download = download
sys.exit(child.main(sys.argv[1:]))
"""


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    stat = Path(f"/proc/{pid}/stat")  # a zombie that nobody waits for has ended as well
    return not stat.is_file() or stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"


def test_the_download_is_killed_when_the_room_closes(tmp_path, monkeypatch):
    child, models = tmp_path / "child.py", tmp_path / "models"
    child.write_text(ENDLESS)
    models.mkdir()
    monkeypatch.setattr(karaoke_prepare, "CHILD", str(child))
    monkeypatch.setenv("PYTHONPATH", str(Path(karaoke_prepare.__file__).parent))
    closing = threading.Event()
    owner = karaoke_prepare.Preparer(None, folder=lambda: tmp_path / "karaoke", models=lambda: models,
                                     present=lambda: True, closing=closing)
    owner._free_disk = lambda: 50 << 30
    assert owner.install()
    _until((models / "pid").is_file)
    pid = int((models / "pid").read_text())
    assert _alive(pid)
    closing.set()
    _until(lambda: not _alive(pid))
    _until(lambda: owner.view()["state"] == "missing")
    assert owner.view()["error"] == "" and not (models / "ready").exists()


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="Windows has no SIGKILL")
def test_the_download_ends_when_smoothcast_is_killed(tmp_path):
    child, models = tmp_path / "child.py", tmp_path / "models"
    child.write_text(ENDLESS)
    models.mkdir()
    owner = """import pathlib, sys, threading, karaoke_prepare as k
k.CHILD, models = sys.argv[1], pathlib.Path(sys.argv[2])
owner = k.Preparer(None, folder=lambda: models / "karaoke", models=lambda: models, present=lambda: True)
owner._free_disk = lambda: 50 << 30
owner.install()
threading.Event().wait(60)
"""
    room = subprocess.Popen([sys.executable, "-c", owner, str(child), str(models)],
                            env={**os.environ, "PYTHONPATH": str(Path(karaoke_prepare.__file__).parent)})
    try:
        _until((models / "pid").is_file)
        pid = int((models / "pid").read_text())
        assert _alive(pid)
        room.kill()
        room.wait()
        _until(lambda: not _alive(pid))
    finally:
        room.kill()
        room.wait()
