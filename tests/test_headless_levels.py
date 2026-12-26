"""The installed daemon meters what it casts (#9441): the room status carries measured levels.

The web meters read ``status["levels"]``. Only the retired window hosts ever set it, so the
headless daemon showed "Metering unavailable" for every cast.
"""
from __future__ import annotations

import array
import math
import shutil
import subprocess
import time
import wave
from types import SimpleNamespace

import pytest

import test_headless_e2e_fakecast as daemon  # also puts scripts/ and setup/ on sys.path

import cast_receiver_port
import config_defaults
import growing_http
import session_meter


class _Levels:
    """Stands in for the ffmpeg pass: records what was asked of it."""

    made: list = []

    def __init__(self, **_kw):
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


class _CastSession:
    used_software_fallback = False
    audio_chain: list = []
    state = None

    def start_transcode(self, info, start, **_kw):
        self.state = SimpleNamespace(file=str(info.path), mode="transcode", offset=start,
                                     audio_track_index=0, stream_url="", device="dev")

    def stop(self, device, *, send_stop=True):
        return True


def _loaded_port(monkeypatch, info, tmp_path):
    _Levels.made = []
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1", cfg=dict(config_defaults.DEFAULTS), session_factory=_CastSession)
    port._meter = session_meter.SessionMeter(_Levels)
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **_kw: info)
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    assert port.load(str(info.path))
    return port


def _info(path, **extra):
    return SimpleNamespace(path=path, fps=30.0, is_audio_only=True, **extra)


def test_an_arriving_upload_is_metered_through_its_loopback_url(monkeypatch, tmp_path):
    media = tmp_path / "arriving.mkv"
    media.write_bytes(b"x")
    assert growing_http.register(media, growing_http.PartialFile(media, 10, lambda: (1, time.time())))
    try:
        port = _loaded_port(monkeypatch, _info(media), tmp_path)
        started = _Levels.made[0].started[0]
        assert started.startswith("http://127.0.0.1:") and started == growing_http.input_for(media)
        assert port.levels_note(str(media)) is None
    finally:
        growing_http.shutdown()


def test_unmeasurable_sources_say_why_instead_of_metering(monkeypatch, tmp_path):
    media = tmp_path / "shared.mkv"
    port = _loaded_port(monkeypatch, _info(media, browser_source=object()), tmp_path)
    assert not _Levels.made and port.levels_note(str(media)) == session_meter.RELAY_NOTE
    assert port.levels_note(str(tmp_path / "other.mkv")) is None
    port._youtube_item = "https://youtu.be/dQw4w9WgXcQ"
    assert port.levels_note(port._youtube_item) == session_meter.YOUTUBE_NOTE
    port._loaded.clear()
    assert port.levels_note(port._youtube_item) is None


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_ffmpeg_meters_a_file_that_is_still_arriving(tmp_path):
    data = _loud_and_quiet_wav(tmp_path / "whole.wav", 14.0).read_bytes()
    media = tmp_path / "arriving.wav"
    media.write_bytes(data[:len(data) // 4])
    source = growing_http.PartialFile(media, len(data), lambda: (media.stat().st_size, time.time()))
    assert growing_http.register(media, source)
    meter, session = session_meter.SessionMeter(), _session([])
    session.state.offset, session.state.audio_track_index = 0.0, 0
    try:
        meter.start(growing_http.input_for(media), session)
        with media.open("ab") as out:
            out.write(data[len(data) // 4:])
        # 11 s is far past the quarter that had arrived when the meter started.
        assert daemon.until(lambda: meter.view(session, 11.0, paused=False), 20.0, step=0.1)
    finally:
        meter.stop(session)
        growing_http.shutdown()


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


def _hls_session(monkeypatch, tmp_path, *, offset=0.0):
    name = "movie-" + "a" * 32 + ".m3u8"
    monkeypatch.setattr(session_meter.streamer, "ROOT", tmp_path)
    session = _session(["volume=2"])
    session.state.mode, session.state.offset, session.state.audio_track_index = "transcode", offset, 0
    session.state.stream_url = "http://127.0.0.1:1/" + name
    return session, tmp_path / name


def test_a_stream_whose_first_segment_is_gone_is_not_metered(monkeypatch, tmp_path):
    session, playlist = _hls_session(monkeypatch, tmp_path)
    playlist.write_text("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:7\n")
    meter = session_meter.SessionMeter()
    meter.start_output(session)
    assert not meter.metering(session)


def test_another_apps_cast_says_why_it_has_no_meter():
    assert "Spotify is playing this on the TV" in session_meter.external_note("Spotify")
    assert "another app" in session_meter.external_note(None)


def test_a_relayed_load_is_metered_from_the_playlist_on_disk(monkeypatch, tmp_path):
    name = "movie-" + "b" * 32 + ".m3u8"
    (tmp_path / name).write_text("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n")
    monkeypatch.setattr(session_meter.streamer, "ROOT", tmp_path)
    plain = _CastSession.start_transcode

    def start_transcode(self, info, start, **kw):
        plain(self, info, start, **kw)
        self.state.stream_url = "http://127.0.0.1:1/" + name

    monkeypatch.setattr(_CastSession, "start_transcode", start_transcode)
    media = tmp_path / "shared.mkv"
    port = _loaded_port(monkeypatch, _info(media, browser_source=object()), tmp_path)
    path, chain, _kw = _Levels.made[0].started
    assert path == tmp_path / name and chain == [] and port.levels_note(str(media)) is None


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_ffmpeg_meters_the_segments_sent_to_the_tv(monkeypatch, tmp_path):
    session, playlist = _hls_session(monkeypatch, tmp_path, offset=100.0)
    source = _loud_and_quiet_wav(tmp_path / "whole.wav", 14.0)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(source), "-c:a", "aac", "-f", "hls",
                    "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_filename",
                    str(tmp_path / "segment-%05d.ts"), str(playlist)], check=True, timeout=30)
    meter = session_meter.SessionMeter()
    try:
        meter.start_output(session)
        assert meter.metering(session)
        assert daemon.until(lambda: meter.view(session, 111.0, paused=False), 20.0, step=0.1)
        payload = meter.view(session, 111.0, paused=False)
        assert payload["provenance"] == "output_sent" and "dynamics" not in payload
        assert payload["frames"] and all(row[5:9] == [None] * 4 for row in payload["frames"])
        assert meter.view(session, 50.0, paused=False) is None  # before the stream began
    finally:
        meter.stop(session)
