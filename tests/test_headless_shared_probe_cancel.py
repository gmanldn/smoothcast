"""A cancelled shared metadata consumer must not delay headless shutdown."""
from __future__ import annotations

import threading

import pytest

import streamer


def test_cancelled_joiner_leaves_the_existing_probe_running(tmp_path, monkeypatch):
    path = tmp_path / "media.wav"
    path.write_bytes(b"test")
    identity = streamer._probe_identity(path)
    shared = streamer._SharedProbe()
    cancel = threading.Event()
    waits = []

    class HeldEvent:
        def is_set(self):
            return False

        def wait(self, timeout):
            waits.append(timeout)
            cancel.set()
            return False

    shared.event = HeldEvent()
    monkeypatch.setattr(streamer, "_PROBE_PENDING", {identity: shared})
    monkeypatch.setattr(streamer, "_run_ffprobe_json",
                        lambda *a, **k: pytest.fail("joiner started another probe"))
    with pytest.raises(streamer.StreamError, match="cancelled"):
        streamer.ffprobe(path, cancel=cancel)
    assert waits == [0.05]
    assert streamer._PROBE_PENDING[identity] is shared
    assert shared._users == 1


def test_failed_generation_replaced_without_old_consumer_removing_new_slot(tmp_path, monkeypatch):
    path = tmp_path / "media.wav"
    path.write_bytes(b"test")
    identity = streamer._probe_identity(path)
    old = streamer._SharedProbe()
    old.event.set()
    monkeypatch.setattr(streamer, "_PROBE_PENDING", {identity: old})
    seen = []

    def retry(*args, **kwargs):
        new = streamer._PROBE_PENDING[identity]
        assert new is not old
        streamer._leave_probe(identity, old)
        assert streamer._PROBE_PENDING[identity] is new
        seen.append(new)
        return {}

    monkeypatch.setattr(streamer, "_run_ffprobe_json", retry)
    monkeypatch.setattr(streamer, "_read_probe_into", lambda *a: None)
    assert streamer.ffprobe(path).path == path
    assert len(seen) == 1 and not streamer._PROBE_PENDING
