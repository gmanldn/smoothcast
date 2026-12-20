"""#803: simultaneous consumers of one unchanged file share a single cold ffprobe."""
from __future__ import annotations

import json
import threading
import time
from unittest import mock

import pytest

import media_probe_runner
import streamer


def _completed(duration: str = "12.0"):
    body = json.dumps({
        "format": {"duration": duration},
        "streams": [{"codec_type": "video", "index": 0, "codec_name": "h264",
                     "width": 1280, "height": 720, "avg_frame_rate": "24/1",
                     "pix_fmt": "yuv420p"}],
        "chapters": [],
    })
    return mock.Mock(returncode=0, stdout=body, stderr="")


@pytest.fixture(autouse=True)
def _clear_pending_probes():
    with streamer._PROBE_LOCK:
        streamer._PROBE_PENDING.clear()
    yield
    with streamer._PROBE_LOCK:
        streamer._PROBE_PENDING.clear()


def _wait_for_joiners(identity, count: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with streamer._PROBE_LOCK:
            shared = streamer._PROBE_PENDING.get(identity)
            if shared is not None and shared._users >= count:
                return
        time.sleep(0.01)
    pytest.fail("a simultaneous consumer never joined the shared probe")


def test_simultaneous_consumers_share_one_cold_probe(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"media")
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def fake_run(args, *_a, **kwargs):
        calls.append(tuple(args))
        entered.set()
        assert release.wait(5), "the shared probe was never released"
        return _completed()

    monkeypatch.setattr(media_probe_runner, "_ffprobe_cancellable", fake_run)
    identity = streamer._probe_identity(film)
    first, second = [], []
    owner = threading.Thread(target=lambda: first.append(streamer.ffprobe(film)))
    owner.start()
    assert entered.wait(5), "the owning consumer never launched ffprobe"
    joiner = threading.Thread(target=lambda: second.append(streamer.ffprobe(film)))
    joiner.start()
    _wait_for_joiners(identity, 2)  # the joiner is registered before the owner returns
    release.set()
    owner.join(5)
    joiner.join(5)
    assert not owner.is_alive() and not joiner.is_alive()
    assert len(calls) == 1, "two consumers of one unchanged file must share one subprocess"
    assert first[0].duration == second[0].duration == 12.0


def test_a_changed_file_probes_again(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"one")
    calls = []

    def fake_run(args, *_a, **kwargs):
        calls.append(tuple(args))
        return _completed()

    monkeypatch.setattr(media_probe_runner, "_ffprobe_cancellable", fake_run)
    assert streamer.ffprobe(film).duration == 12.0
    assert len(calls) == 1
    film.write_bytes(b"a different, longer body")
    assert streamer.ffprobe(film).duration == 12.0
    assert len(calls) == 2, "a changed file must probe again"


def test_a_failed_probe_can_be_retried(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"media")
    outcomes = [mock.Mock(returncode=1, stdout="", stderr=""), _completed()]

    monkeypatch.setattr(media_probe_runner, "_ffprobe_cancellable", lambda *args, **kwargs: outcomes.pop(0))
    with pytest.raises(streamer.StreamError):
        streamer.ffprobe(film)
    assert streamer.ffprobe(film).duration == 12.0
    assert not outcomes
