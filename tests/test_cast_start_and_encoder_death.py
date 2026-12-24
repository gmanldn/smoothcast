"""A short PLAYING is not missed, and an encoder that dies mid-play is reported (#8904)."""
import threading

import pytest

import castctl
import streamer
from test_encode_pace import MEDIA, make_owner

URL = "http://192.0.2.1:8000/stream.m3u8"


def playing(info):
    return bool(info) and info.get("content_id") == URL and info.get("player_state") == "PLAYING"


def test_playing_followed_at_once_by_finished_still_confirms(monkeypatch):
    def subscribe(_device, listen):
        listen({"player_state": "PLAYING", "content_id": URL})
        listen({"player_state": "IDLE", "content_id": URL, "idle_reason": "FINISHED"})
        return lambda: None

    monkeypatch.setattr(castctl, "supports_push_status", lambda: True)
    monkeypatch.setattr(castctl, "subscribe", subscribe)
    monkeypatch.setattr(castctl, "info", lambda *a, **kw: None)
    session = streamer.Session.__new__(streamer.Session)
    session.caster = None
    assert session._await_receiver("TV", playing, timeout=1.0, interval=0.01)["player_state"] == "PLAYING"


class Encoder:
    pid = 123
    returncode = None

    def poll(self):
        return self.returncode


def start(tmp_path, monkeypatch):
    for name, value in (("ROOT", tmp_path), ("SESSION_FILE", tmp_path / "session.json"),
                        ("PROGRESS_FILE", tmp_path / "progress.log"),
                        ("FFMPEG_LOG", tmp_path / "ffmpeg.log"),
                        ("require_compatible_ffmpeg", lambda: None),
                        ("host_ip", lambda _ip: "192.0.2.1")):
        monkeypatch.setattr(streamer, name, value)
    monkeypatch.setattr(streamer.cache_privacy, "ensure_private_directory", lambda _path: None)
    monkeypatch.setattr(streamer.process_priority, "launch_kwargs", lambda _low: {})
    monkeypatch.setattr(streamer.process_priority, "lower", lambda *_args: None)
    monkeypatch.setattr(streamer.process_identity, "start_time", lambda _pid: 1.0)
    monkeypatch.setattr(streamer.castctl, "reset_status_route", lambda _device: None)
    monkeypatch.setattr(streamer.castctl, "catt_command", lambda args: args)
    encoder = Encoder()
    monkeypatch.setattr(streamer.subprocess, "Popen",
                        lambda args, **_kw: encoder if "-af" in args or "-i" in args else Encoder())
    session = streamer.Session(port=48123)
    session.used_software_fallback = True
    for name in ("_start_server", "_await_receiver"):
        monkeypatch.setattr(session, name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session, "_wait_for_segments", lambda _timeout: True)
    died = threading.Event()
    session.on_encoder_death = died.set
    media = streamer.MediaInfo(path=tmp_path / "film.mp4", duration=60, width=1280, height=720)
    session.start_transcode(media, 0, device="TV", quality="balanced", audio_profile="original",
                            subs_file=None, burn_subs=False, title="Film")
    return session, encoder, died


def test_a_confirmed_encoder_killed_mid_play_is_reported_once(tmp_path, monkeypatch):
    session, encoder, died = start(tmp_path, monkeypatch)
    try:
        assert not died.wait(0.7), "a running encoder is not a death"
        encoder.returncode = -9
        assert died.wait(3.0)
        died.clear()
        assert not died.wait(0.7), "reported twice"
    finally:
        session._stop_sampler()


@pytest.mark.parametrize("ending", ["finished", "complete_playlist", "stopped"])
def test_an_ordinary_encoder_exit_is_not_a_death(tmp_path, monkeypatch, ending):
    session, encoder, died = start(tmp_path, monkeypatch)
    try:
        if ending == "stopped":
            session._stop_sampler()
        if ending == "complete_playlist":
            monkeypatch.setattr(session, "_playlist_is_complete", lambda _path: True)
        encoder.returncode = 0 if ending == "finished" else 1
        assert not died.wait(0.8)
    finally:
        session._stop_sampler()


def test_the_daemon_reports_the_death_releases_and_offers_no_silent_playing(monkeypatch):
    owner, port, log = make_owner(monkeypatch)
    port._session.on_encoder_death()
    assert owner.last_error == "The media converter stopped unexpectedly."
    assert owner.room.snapshot()["playback"]["status"] == "idle"
    assert ("stop", False) in log, "the dead stream was not retired"


def test_an_older_streams_death_never_ends_a_newer_play(monkeypatch):
    owner, port, _log = make_owner(monkeypatch)
    stale = port._session.on_encoder_death
    assert owner.handle("play", {"media": MEDIA})["accepted"]
    stale()
    assert owner.last_error == ""
    assert owner.room.snapshot()["playback"]["status"] == "playing"
