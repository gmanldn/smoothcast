"""A viewer whose connection broke asks again at once; the conversion it left behind must make room."""
from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import media_activity
import portal_media
import pytest

SLOW = "import sys, time; sys.stdout.buffer.write(b'film'); sys.stdout.flush(); time.sleep(120)"   # then nothing more comes


def until(ready, seconds=20.0):
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(0.02)
    return ready()


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(portal_media, "run_in", lambda *_a: 0.0)
    monkeypatch.setattr(portal_media, "_transcodes", threading.BoundedSemaphore(1))
    monkeypatch.setattr(media_activity, "GONE_EVERY", 0.02)
    film = tmp_path / "Film.mkv"
    film.write_bytes(b"x")
    programs, browsers, answers = [], [], []

    def popen(_command, **options):
        programs.append(subprocess.Popen([sys.executable, "-c", SLOW], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0))
        return programs[-1]

    def watch():
        """One browser asks for the film: its end of the connection, and how the room's end came out."""
        browser, served = socket.socketpair()
        browsers.append(browser)
        said = []

        def answer():
            try:
                with served, served.makefile("wb", buffering=0) as wfile:
                    answers.append(portal_media.serve_transcode(
                        SimpleNamespace(connection=served, wfile=wfile), film, "video", 0.0, "video/mp4",
                        write_headers=lambda status, _headers: said.append(status), popen=popen))
            except portal_media.MediaError as refused:
                said.append(refused.status)
        threading.Thread(target=answer, daemon=True).start()
        return browser, said

    yield SimpleNamespace(watch=watch, programs=programs, answers=answers)
    for browser in browsers:
        browser.close()
    assert until(lambda: all(program.poll() is not None for program in programs))


def test_the_same_viewer_gets_the_film_again_while_the_old_conversion_has_nothing_to_send(room):
    browser, _said = room.watch()
    assert browser.recv(4) == b"film"
    browser.close()
    again, said = room.watch()
    again.settimeout(20)
    assert again.recv(4) == b"film" and said == [200]
    assert room.programs[0].poll() is not None and room.programs[1].poll() is None


def test_a_viewer_who_only_waits_keeps_the_conversion_and_the_next_one_is_refused(room, monkeypatch):
    monkeypatch.setattr(portal_media, "_HANDOVER", 0.3)
    browser, _said = room.watch()
    assert browser.recv(4) == b"film"
    _other, said = room.watch()
    assert until(lambda: said == [503])
    assert len(room.programs) == 1 and room.programs[0].poll() is None


@pytest.mark.parametrize(("program", "broke_off"), [("", False), ("raise SystemExit(1)", True)])
def test_a_conversion_that_broke_off_is_told_from_one_that_is_done(room, monkeypatch, program, broke_off):
    monkeypatch.setitem(globals(), "SLOW", "import sys; sys.stdout.buffer.write(b'film'); sys.stdout.flush(); " + program)
    browser, _said = room.watch()
    browser.settimeout(20)
    assert browser.recv(4) == b"film" and browser.recv(4) == b""
    assert until(lambda: [bool(rest) for rest in room.answers] == [broke_off])


def test_a_viewer_who_left_is_not_a_conversion_that_broke_off(room):
    browser, _said = room.watch()
    assert browser.recv(4) == b"film"
    browser.close()
    assert until(lambda: room.answers == [0])
