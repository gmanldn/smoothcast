"""The installed daemon meters what it casts (#9441): the room status carries measured levels.

The web meters read ``status["levels"]``. Only the retired window hosts ever set it, so the
headless daemon showed "Metering unavailable" for every cast.
"""
from __future__ import annotations

import array
import math
import shutil
import time
import wave
from types import SimpleNamespace

import pytest

import test_headless_e2e_fakecast as daemon  # also puts scripts/ and setup/ on sys.path

import session_meter


class _Levels:
    """Stands in for the ffmpeg pass: records what was asked of it."""

    made: list = []

    def __init__(self):
        self.started, self.stopped = None, False
        self.made.append(self)

    def start(self, path, chain, **kw):
        self.started = (path, chain, kw)
        return True

    def stop(self):
        self.stopped = True

    def payload(self, position):
        return {"position": position}

    def resting(self):
        return {"resting": True}


def _session(chain):
    return SimpleNamespace(audio_chain=chain, state=SimpleNamespace(offset=30.0, audio_track_index=1))


def test_a_meter_answers_only_for_its_session_and_stops_with_it():
    _Levels.made = []
    meter, first, second = session_meter.SessionMeter(_Levels), _session(["volume=3dB"]), _session([])
    meter.start("/m/a.mkv", first)
    assert _Levels.made[0].started[:2] == ("/m/a.mkv", ["volume=3dB"])
    assert _Levels.made[0].started[2]["offset"] == 30.0 and _Levels.made[0].started[2]["audio_track_index"] == 1
    assert meter.view(first, 31.0, paused=False) == {"position": 31.0}
    assert meter.view(first, 31.0, paused=True) == {"resting": True}
    assert meter.view(second, 31.0, paused=False) is None and meter.view(None, 31.0, paused=False) is None
    meter.stop(second)
    assert not _Levels.made[0].stopped
    meter.start("/m/b.mkv", second)  # a replaced meter never keeps decoding
    assert _Levels.made[0].stopped and meter.view(first, 1.0, paused=False) is None
    meter.stop(second)
    assert _Levels.made[1].stopped and meter.view(second, 1.0, paused=False) is None


def _loud_and_quiet_wav(path, seconds: float, rate: int = 48000):
    """A tone that switches between loud and quiet, so a live meter has something to follow."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for block in range(int(seconds / 0.7)):
            gain = (0.9, 0.02, 0.2)[block % 3]
            out.writeframes(array.array("h", (
                int(32767 * gain * math.sin(2 * math.pi * 440 * i / rate))
                for i in range(int(rate * 0.7)))).tobytes())
    return path


@pytest.mark.integration
@pytest.mark.xdist_group("headless_fakecast_journey")
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_daemon_levels_and_compressor_move_while_a_cast_plays():
    service = daemon.Service()
    try:
        media = _loud_and_quiet_wav(service.sandbox.media / "long.wav", 40.0)
        service.spawn()
        assert service.ready(), service.failure()
        daemon.confirmed_target(_logged_in(service))
        assert service.play(media), service.failure()

        def levels():
            reply = service.client.request("GET", "/api/status")[1]
            return (reply.get("state") or {}).get("levels")

        assert daemon.until(levels, daemon.LOAD_WAIT, step=0.5), service.failure()
        samples = []
        for _ in range(12):
            samples.append(levels())
            time.sleep(0.45)
        seen = [sample for sample in samples if sample]
        assert len({sample["l"] for sample in seen}) > 2, samples and [s and s["l"] for s in samples]
        assert any(sample["frames"] for sample in seen), service.failure()
        reduction = [sample.get("dynamics", {}).get("gain_reduction_db") for sample in seen]
        assert len({value for value in reduction if value is not None}) > 1, reduction
    finally:
        service.close()


def _logged_in(service):
    service.client.login()
    return service.client
