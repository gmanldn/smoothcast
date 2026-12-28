"""Reproduce receiver rebuffer zero placeholders without real hardware."""
import pytest
import headless_position


def test_rebuffer_zero_samples_do_not_rewind_confirmed_source_position(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: now[0])
    clock = headless_position.StreamClock()
    clock.start(30.0, 600.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    assert clock.value() == 90.0
    for _ in range(5):
        now[0] += 1
        clock.observe({"player_state": "BUFFERING", "current_time": 0.0}, True)
        assert clock.value() == 90.0
        position, _, state = clock.display()
        assert position == pytest.approx(91.0)
        assert state == "BUFFERING"
    clock.observe({"player_state": "PLAYING", "current_time": 63.0}, True)
    assert clock.value() == 93.0
    assert clock.display()[0] == pytest.approx(93.0)


def test_explicit_seek_to_start_is_not_suppressed(monkeypatch):
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: 100.0)
    clock = headless_position.StreamClock()
    clock.start(0.0, 600.0)
    clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
    clock.transport("BUFFERING", 0.0)
    clock.observe({"player_state": "BUFFERING", "current_time": 0.0}, True)
    assert clock.value() == 0.0
    assert clock.display()[0] == 0.0


def test_owned_cast_load_uses_probe_title_not_storage_name(monkeypatch):
    from types import SimpleNamespace
    from cast_receiver_port import CastReceiverPort
    import cast_receiver_port

    calls = []
    media = SimpleNamespace(title="The Iron Giant", duration=5400.0)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda *_a, **_kw: media)
    session = SimpleNamespace(
        state=SimpleNamespace(offset=0.0, speed=1.0),
        start_transcode=lambda *_a, **kw: calls.append(kw),
    )
    port = CastReceiverPort("127.0.0.1:8009", session_factory=lambda: session)
    monkeypatch.setattr(port, "_connect", lambda: "fake")
    assert port.load("/tmp/e4a1f8c0980a4c72ad113b95d39f990f.mkv")
    assert calls[0]["title"] == "The Iron Giant"
