"""Work nobody waits for runs beside a film being converted only when that film can spare the processor (#8530)."""
from __future__ import annotations

import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

import conversion_lead
import portal_media
import transcript_queue

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    path = tmp_path_factory.mktemp("lead") / "film.mkv"
    # A key frame every 0.4 s: the pieces are then shorter than a second, and counting them would lie.
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=128x72:r=10:d=60,noise=alls=40:allf=t",
                    "-f", "lavfi", "-i", "sine=d=60", "-c:v", "libx264", "-preset", "ultrafast", "-g", "4", str(path)],
                   check=True, timeout=60)
    return path


@pytest.fixture(scope="module")
def pieces(film):
    """The browser's stream as the encoder writes it, cut before the index of each piece."""
    command = portal_media.ffmpeg_command("ffmpeg", str(film), "video", 0)
    command[command.index("-c:v"):command.index("-c:v")] = ["-g", "4"]
    stream = subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
    cuts, at = [], 0
    while at < len(stream):
        if stream[at + 4:at + 8] == b"moof":
            cuts.append(at)
        at += int.from_bytes(stream[at:at + 4], "big")
    return [stream[a:b] for a, b in zip([0, *cuts], [*cuts, len(stream)])]


class Viewer:
    def __init__(self):
        self.now = 1000.0
        self.conversion = conversion_lead.Conversion(1, lambda: self.now)

    def gets(self, piece, *, made_in=0.0, taken_in=0.0):
        self.now += made_in
        for at in range(0, len(piece), 1000):  # the index may come in two halves
            self.conversion.took(piece[at:at + 1000])
        with self.conversion.handing_over():
            self.now += taken_in

    @property
    def held_back(self):
        return self.conversion.needs_processor()


def film_time(pieces):
    return 60.0 / (len(pieces) - 1)


def test_the_lead_is_read_from_the_stream_itself(pieces):
    assert len(pieces) > 100
    viewer = Viewer()
    for piece in pieces:
        viewer.gets(piece)
    assert viewer.conversion.lead() == pytest.approx(60.0, abs=1.1)
    viewer.now += 50
    assert viewer.conversion.lead() == pytest.approx(10.0, abs=1.1)


def test_an_encoder_that_only_just_keeps_up_has_the_processor_to_itself(pieces):
    viewer = Viewer()
    for piece in pieces:
        viewer.gets(piece, made_in=film_time(pieces) * 0.9)
        assert viewer.held_back


def test_a_quick_encoder_shares_once_it_is_twenty_seconds_ahead(pieces):
    viewer, first = Viewer(), None
    for piece in pieces:
        viewer.gets(piece, made_in=film_time(pieces) / 3)
        if first is None and not viewer.held_back:
            first = viewer.now - 1000
    assert first == pytest.approx(10.0, abs=1.0)  # 30 s made, 10 s gone by


def test_a_viewer_that_takes_little_at_a_time_leaves_the_encoder_waiting(pieces):
    """A detailed film fills the browser after a few seconds: the lead never reaches twenty."""
    viewer = Viewer()
    for piece in pieces[:80]:
        viewer.gets(piece, made_in=film_time(pieces) * 0.2, taken_in=film_time(pieces) * 0.8)
    assert viewer.conversion.lead() < 2 and not viewer.held_back


def test_a_paused_viewer_holds_nothing_back_and_counts_again_when_it_plays_on(pieces):
    viewer = Viewer()
    for piece in pieces[:20]:
        viewer.gets(piece, made_in=film_time(pieces) * 0.9)
    assert viewer.held_back
    with viewer.conversion.handing_over():
        viewer.now += 2
        assert viewer.held_back  # a short wait is no pause
        viewer.now += 600
        assert not viewer.held_back
    for piece in pieces[20:60]:
        viewer.gets(piece, made_in=film_time(pieces) * 0.9)
    assert viewer.held_back


def test_a_stream_that_cannot_be_read_is_treated_as_one_that_needs_everything():
    viewer = Viewer()
    viewer.gets(bytes(500))
    assert viewer.held_back


class Socket:
    def __init__(self, end):
        self.wfile = SimpleNamespace(write=end.sendall)


def test_a_viewer_that_went_away_without_closing_does_not_hold_the_reader_back(film, monkeypatch):
    monkeypatch.setattr(conversion_lead, "SETTLE", 0.1)
    monkeypatch.setattr(conversion_lead, "AHEAD", 10**6)  # only the waiting can free it
    ours, theirs = socket.socketpair()
    for end in (ours, theirs):
        end.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        end.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    looks = transcript_queue.Conversions()
    assert looks() is False
    seen = threading.Event()
    served = threading.Thread(target=portal_media.serve_transcode, args=(Socket(ours), film, "video", 0, "video/mp4"),
                              kwargs={"write_headers": lambda *_a: seen.set()}, daemon=True)
    served.start()
    try:
        assert seen.wait(30)
        until = time.monotonic() + 20
        while looks() and time.monotonic() < until:  # the encoder is alive, and stuck
            threading.Event().wait(0.02)
        assert served.is_alive() and len(conversion_lead.running()) == 1 and looks() is False
    finally:
        theirs.close()
        served.join(10)
        ours.close()
    assert not served.is_alive() and conversion_lead.running() == []


def test_a_viewer_that_takes_everything_lets_the_lead_grow(film):
    ours, theirs = socket.socketpair()
    served = threading.Thread(target=portal_media.serve_transcode, args=(Socket(ours), film, "video", 0, "video/mp4"),
                              kwargs={"write_headers": lambda *_a: None}, daemon=True)
    served.start()
    ahead = 0.0
    try:
        theirs.settimeout(20)
        while ahead < conversion_lead.AHEAD and theirs.recv(65536):
            ahead = max([ahead, *(conversion.lead() for conversion in conversion_lead.running())])
    finally:
        theirs.close()
        served.join(10)
        ours.close()
    assert ahead >= conversion_lead.AHEAD


def test_an_encoder_with_power_to_spare_is_not_counted_again_for_being_busy(monkeypatch):
    monkeypatch.setattr(transcript_queue, "LOOK", 0.1)
    looks = transcript_queue.Conversions()

    def busy():
        looks()
        threading.Event().wait(0.6)
        return looks()

    encoder = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc=s=640x360:d=9999", "-f", "null", "-"])
    try:
        assert busy() is True  # for a cast: nobody says how far ahead it is
        with conversion_lead.follow(encoder) as conversion:
            conversion._made = 1000.0
            assert busy() is False
    finally:
        encoder.kill()
        encoder.wait()


def test_a_conversion_that_needs_the_processor_makes_the_reader_wait(monkeypatch):
    looks = transcript_queue.Conversions()
    with conversion_lead.follow(SimpleNamespace(pid=1)):
        assert looks() is True
    assert looks() is False
