"""Only verified encoder progress may admit a retained-window seek (#9645)."""
from types import SimpleNamespace
import threading

import pytest

import cast_receiver_port as receiver


@pytest.mark.parametrize(("encoded", "target", "done"), [
    (0, 0, True),
    (True, 0, True),
    (20, False, True),
    (20, 19, "False"),
    (20, 19, 1),
    (float("inf"), float("inf"), True),
    (float("nan"), 0, False),
    (20, float("nan"), True),
    (20, float("inf"), True),
    (-1, 0, True),
    (20, -1, False),
    (10**400, 10**400, True),
    ("20", 10, False),
], ids=["empty-finished", "boolean-progress", "boolean-target", "text-completion",
        "integer-completion", "infinite-both", "nan-progress", "nan-target",
        "infinite-target", "negative-progress", "negative-target", "oversized",
        "text-progress"])
def test_malformed_window_evidence_is_not_seekable(encoded, target, done):
    assert receiver.hls_window_contains(encoded, target, finished=done) is False


@pytest.mark.parametrize(("encoded", "target", "done", "expected"), [
    (20, 0, False, True),
    (20, 20, False, False),
    (20, 20, True, True),
    (600, 600, True, True),
    (600, 0, True, False),
])
def test_valid_window_policy_unchanged(encoded, target, done, expected):
    assert receiver.hls_window_contains(encoded, target, finished=done) is expected


@pytest.mark.parametrize(("encoded", "done", "target", "reload"), [
    (0, True, 0, True),
    (20, "False", 19, True),
    (True, True, 0, True),
    ("20", False, 10, True),
    (20, False, 10, False),
    (20, True, 20, False),
])
def test_reload_routes_using_uncoerced_progress(encoded, done, target, reload):
    port = SimpleNamespace(
        _youtube_item=None, _lock=threading.Lock(),
        clock=SimpleNamespace(stream_time=lambda position: position),
        _session=SimpleNamespace(
            state=SimpleNamespace(mode="transcode"),
            progress=lambda: SimpleNamespace(out_time=encoded, done=done)),
    )
    assert receiver.CastReceiverPort.reload_at_seek(port, target) is reload
