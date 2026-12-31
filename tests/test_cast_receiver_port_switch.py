"""Switching media retires the previous stream before the next starts (#3369).

``streamer.Session.stop`` clears shared HLS state (server, segments, playlist, session
record), so the desktop (cast_session) stops the old session first. Stopping it after
the new start reset the new stream: measured as ConnectionResetError on the fake's
fetch of the second item.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402


class Session:
    def __init__(self, log, name, fail=False):
        self.log, self.name, self.fail = log, name, fail

    def start_transcode(self, *args, **kwargs):
        self.log.append(("start", self.name))
        if self.fail:
            raise RuntimeError("encoder refused")

    def stop(self, device, *, send_stop=True):
        self.log.append(("stop", self.name, send_stop))


def port_with(monkeypatch, plan):
    log, names = [], iter(plan)
    port = cast_receiver_port.CastReceiverPort(
        "127.0.0.1:1", session_factory=lambda: Session(log, *next(names)))
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: object())
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
    return port, log


def test_the_previous_stream_stops_before_the_next_starts(monkeypatch):
    port, log = port_with(monkeypatch, [("one",), ("two",)])
    assert port.load("a.wav") and port.load("b.wav")
    assert log == [("start", "one"), ("stop", "one", False), ("start", "two")]
    assert port._session.name == "two"


def test_unreadable_media_keeps_the_current_stream(monkeypatch):
    port, log = port_with(monkeypatch, [("one",)])
    assert port.load("a.wav")

    def refuse(path):
        raise OSError("not media")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", refuse)
    assert port.load("bad.txt") is False
    assert log == [("start", "one")] and port._session.name == "one"


def test_a_failed_start_leaves_no_stale_session(monkeypatch):
    port, log = port_with(monkeypatch, [("one",), ("two", True)])
    assert port.load("a.wav")
    assert port.load("b.wav") is False
    assert log == [("start", "one"), ("stop", "one", False), ("start", "two"),
                   ("stop", "two", False)]
    assert port._session is None
    assert port.wait_loaded(0)


def test_failed_initial_start_retires_candidate_without_remote_stop(monkeypatch):
    port, log = port_with(monkeypatch, [("one", True)])
    assert port.load("a.wav") is False
    assert log == [("start", "one"), ("stop", "one", False)]
    assert port._session is None and port.wait_loaded(0)


def test_session_factory_failure_does_not_clean_up_a_nonexistent_candidate(monkeypatch):
    port, log = port_with(monkeypatch, [])

    def fail():
        raise OSError("cannot allocate session")

    port._session_factory = fail
    assert port.load("a.wav") is False
    assert log == [] and port._session is None and port.wait_loaded(0)


def test_cancelled_probe_preserves_previous_session_for_ordered_stop(monkeypatch):
    port, log = port_with(monkeypatch, [("one",)])
    assert port.load("a.wav")
    port.begin_load()
    def probe(path, *, cancel):
        assert cancel is port._load_cancel
        port.cancel_load()
        return object()

    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", probe)
    assert not port.load("b.wav")
    assert port._session.name == "one" and port.wait_loaded(0)
    assert log == [("start", "one")]


def test_cancel_before_load_never_connects_or_probes(monkeypatch):
    port, log = port_with(monkeypatch, [])
    monkeypatch.setattr(port, "_connect", lambda: log.append("connect"))
    port.begin_load()
    port.cancel_load()
    assert not port.load("a.wav")
    assert log == [] and port.wait_loaded(0)


def test_cancel_passed_to_encoder_and_uncertain_stop_never_sends_blind_command(monkeypatch):
    port, log = port_with(monkeypatch, [])
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, **kw: object())
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a, **_kw: (sent.append(a) or True, ""))

    class Cancelled(Session):
        def start_transcode(self, *args, **kwargs):
            assert kwargs["cancel"] is port._load_cancel
            port.cancel_load()
            raise RuntimeError("cancelled during preparation")

    port._session_factory = lambda: Cancelled(log, "candidate")
    port._device = "dev"
    port.begin_load()
    assert not port.load("a.wav")
    assert log == [("stop", "candidate", False)]
    assert port.wait_loaded(0) and port._session is None
    assert not port.stop() and not sent


def test_failed_initial_probe_never_connects_or_launches(monkeypatch):
    port, log = port_with(monkeypatch, [])
    def refuse(path):
        raise OSError("invalid media")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", refuse)
    monkeypatch.setattr(port, "_connect", lambda: log.append("connect"))
    assert not port.load("invalid.txt")
    assert log == []


def test_cancelled_initial_probe_never_connects(monkeypatch):
    port, log = port_with(monkeypatch, [])
    def probe(path, *, cancel):
        port.cancel_load()
        return object()
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", probe)
    monkeypatch.setattr(port, "_connect", lambda: log.append("connect"))
    port.begin_load()
    assert not port.load("a.wav")
    assert log == []


def test_cancelled_load_reports_only_acknowledged_owned_stop(monkeypatch):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda *a, **kw: object())
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda *a, **kw: sent.append(a) or (True, ""))

    class Cancelled:
        cancelled_load_stopped = True

        def start_transcode(self, *args, **kwargs):
            port.cancel_load()
            raise RuntimeError("cancelled after owned STOP")

        def stop(self, device, *, send_stop):
            assert not send_stop
            return False

    port._session_factory = Cancelled
    port.begin_load()
    assert not port.load("movie.mkv")
    assert port.stop() is True
    assert port.stop() is False  # receipt is consumed, no second wire STOP
    assert not sent
    port.begin_load()
    port.cancel_load()
    assert not port.load("another.mkv")
    assert port.stop() is False  # previous generation cannot supply a receipt


def test_live_room_audio_settings_reach_each_new_headless_encoder(monkeypatch):
    port, log = port_with(monkeypatch, [("one",), ("two",)])
    from headless_owner import _load

    captured = []
    original = port._session_factory

    def create():
        session = original()
        start = session.start_transcode

        def record(*args, **kwargs):
            captured.append(kwargs)
            start(*args, **kwargs)

        session.start_transcode = record
        return session

    port._session_factory = create
    config = {"audio": "dialogue", "audio_gain": 3, "audio_loudness": "off",
              "compressor_preset": "broadcast", "strip_mode": "manual", "strip_bass": 4}
    assert _load(port, "a.wav", 0, lambda: config)
    assert captured[0]["audio_gain_db"] == 3
    assert captured[0]["master_strip"].compressor_preset == "broadcast"
    assert captured[0]["master_strip"].strip_bass == 4
    config.update(audio_gain=8, compressor_preset="warm", strip_bass=-2)
    # The same port and its bound provider are used on an encoder restart.
    assert port.load("a.wav", start=15)
    assert captured[1]["audio_gain_db"] == 8
    assert captured[1]["master_strip"].compressor_preset == "warm"
    assert captured[1]["master_strip"].strip_bass == -2
    assert captured[0]["master_strip"].strip_bass == 4
    assert log == [("start", "one"), ("stop", "one", False), ("start", "two")]


def test_live_preset_reaches_the_decoded_headless_filter_chain(monkeypatch):
    """#6326: the room's preset, read per LOAD, selects the real compressor; legacy keeps multiband."""
    import streamer
    from headless_owner import _load

    captured = []
    chains = {}
    for preset in ("legacy", "broadcast", "warm", "bogus"):
        port, _log = port_with(monkeypatch, [("one",)])
        original = port._session_factory

        def create(original=original):
            session = original()
            start = session.start_transcode

            def record(*args, **kwargs):
                captured.append(kwargs)
                start(*args, **kwargs)

            session.start_transcode = record
            return session

        port._session_factory = create
        assert _load(port, "a.wav", 0, lambda p=preset: {"audio": "dialogue", "compressor_preset": p})
        kw = captured[-1]
        chain = streamer.audio_filters(
            "dialogue", kw["audio_gain_db"], compressor=streamer.dialogue_preset(kw["master_strip"]))
        # The default 6 dB make-up gain is prepended by design; the preset's chain follows it.
        chains[preset] = chain[1:] if chain[0].startswith("volume=") else chain
    assert chains["legacy"][0].startswith("mcompand")
    assert chains["bogus"] == streamer.dialogue_compressor.filter_args(
        streamer.dialogue_compressor.settings_for(streamer.dialogue_compressor.DEFAULT_PRESET))
    for name in ("broadcast", "warm"):
        assert chains[name][0].startswith("acompressor=") and chains[name][-1] == streamer.audio_chain.LIMITER
    assert chains["broadcast"] != chains["warm"]
