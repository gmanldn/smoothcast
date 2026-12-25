"""A headless seek outside the retained HLS window restarts the transcode there (#5545).

A transcoded cast is a sliding live playlist (the newest ``HLS_PLAYLIST_SEGMENTS``
segments; older ones are deleted) that ends where FFmpeg has encoded to. A guest who
scrubbed ahead of the encoder or back past the window asked the receiver for media that
is not in the playlist, so the scrub failed and playback did not resume.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402
import headless_owner  # noqa: E402
import progress_model  # noqa: E402
import streamer  # noqa: E402

WINDOW = streamer.HLS_SEGMENT_SECONDS * streamer.HLS_PLAYLIST_SEGMENTS
MARGIN = cast_receiver_port.SEEK_WINDOW_MARGIN


def _port(monkeypatch, *, mode="transcode", encoded=0.0, offset=0.0, speed=1.0, progress=None,
          finished=False):
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    port._device = "dev"
    # The real persisted state type, so a renamed field or mode literal fails here.
    port._session = SimpleNamespace(
        state=streamer.SessionState(file="/m/film.mkv", mode=mode, offset=offset,
                                    duration=7200.0, device="tv", title="Film", speed=speed),
        progress=progress or (lambda: progress_model.Progress(
            out_time=encoded, progress="end" if finished else "continue")))
    port.clock.start(offset, 7200.0, speed)
    sent = []
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda _device, *args, **_kw: (sent.append(args) or True, ""))
    return port, sent


def test_window_bounds_keep_a_margin_from_both_edges():
    contains = cast_receiver_port.hls_window_contains
    assert contains(20.0, 0.0) and contains(20.0, 20.0 - MARGIN)  # nothing deleted yet
    assert not contains(20.0, 20.0 - MARGIN + 0.1) and not contains(20.0, 600.0)
    encoded = 600.0
    assert contains(encoded, encoded - WINDOW + MARGIN)
    assert not contains(encoded, encoded - WINDOW + MARGIN - 0.1)
    assert not contains(encoded, 0.0)
    assert not contains(0.0, 0.0)  # nothing encoded: nothing to seek inside


def test_a_finished_encode_keeps_its_whole_tail_seekable(monkeypatch):
    port, _sent = _port(monkeypatch, encoded=10.0, finished=True)     # a short clip, fully kept
    assert port.reload_at_seek(0.1) is False and port.reload_at_seek(10.0) is False
    port, _sent = _port(monkeypatch, encoded=3600.0, finished=True)   # a film: only the tail is kept
    assert port.reload_at_seek(3599.0) is False
    assert port.reload_at_seek(3600.0 - WINDOW) is False
    assert port.reload_at_seek(600.0) is True


def test_scrub_ahead_of_the_encoder_restarts_the_transcode(monkeypatch):
    port, sent = _port(monkeypatch, encoded=60.0)
    assert port.reload_at_seek(1800.0) is True
    assert sent == []  # deciding never talks to the receiver


def test_scrub_back_past_the_deleted_segments_restarts_the_transcode(monkeypatch):
    port, _sent = _port(monkeypatch, encoded=900.0)
    assert port.reload_at_seek(30.0) is True
    assert port.reload_at_seek(900.0 - WINDOW) is True  # the oldest segment may be deleted mid-fetch


def test_scrub_inside_the_window_seeks_the_receiver_at_once(monkeypatch):
    port, sent = _port(monkeypatch, encoded=900.0)
    target = 900.0 - WINDOW / 2
    assert port.reload_at_seek(target) is False
    assert port.seek(target) is True
    assert sent == [("seek", str(target))]


def test_window_is_measured_in_stream_time_from_the_restart_offset(monkeypatch):
    # Restarted at source 1000 s; 100 stream seconds encoded since.
    port, _sent = _port(monkeypatch, encoded=100.0, offset=1000.0)
    assert port.reload_at_seek(1080.0) is False
    assert port.reload_at_seek(999.0) is True    # before this stream began
    assert port.reload_at_seek(1099.0) is True   # at the encoder's edge
    assert port.reload_at_seek(1500.0) is True


def test_playback_speed_scales_source_time_into_the_window(monkeypatch):
    port, _sent = _port(monkeypatch, encoded=100.0, speed=2.0)
    assert port.reload_at_seek(160.0) is False   # stream second 80
    assert port.reload_at_seek(196.0) is True    # stream second 98: too near the edge


def test_direct_cast_still_seeks_in_place_anywhere(monkeypatch):
    port, sent = _port(monkeypatch, mode="direct")
    assert port.reload_at_seek(3600.0) is False
    assert port.seek(3600.0) is True and sent == [("seek", "3600.0")]


def test_unknown_or_unreadable_progress_restarts_rather_than_guessing(monkeypatch):
    def broken():
        raise OSError("progress unreadable")

    port, _sent = _port(monkeypatch, progress=broken)
    assert port.reload_at_seek(10.0) is True
    port, _sent = _port(monkeypatch, encoded=0.0)
    assert port.reload_at_seek(10.0) is True


class _OwnerPort:
    """A port double with the real window rule, as the owner sees it."""

    name = "tv"

    def __init__(self, encoded):
        self.encoded, self.calls = encoded, []

    def reload_at_seek(self, position):
        return not cast_receiver_port.hls_window_contains(self.encoded, position)

    def seek(self, position):
        self.calls.append(("seek", position))
        return True


@pytest.mark.parametrize("target, expected", [
    (1800.0, "reload"),   # far ahead of the encoder
    (5.0, "reload"),      # behind the deleted segments
    (880.0, "seek"),      # inside the retained window
])
def test_owner_routes_a_guest_scrub_by_the_window(target, expected):
    port = _OwnerPort(encoded=900.0)
    played = []
    owner = SimpleNamespace(
        room=SimpleNamespace(snapshot=lambda: {"playback": {
            "owner": headless_owner.OWNER_ID, "status": "playing", "item": "/m/film.mkv"}}),
        external=SimpleNamespace(active=lambda _name: False),
        _play=lambda port_, item, start=0.0: (played.append((item, start))
                                              or {"accepted": True, "command": "play"}))
    owner._keep_paused = lambda port_, playback: headless_owner.HeadlessOwner._keep_paused(owner, port_, playback)
    owner._restart_play = lambda port_, media, start: headless_owner.HeadlessOwner._restart_play(
        owner, port_, media, start)
    reply = headless_owner.HeadlessOwner._receiver_command(owner, port, "seek", {"position": target})
    assert reply == {"accepted": True, "command": "seek"}
    if expected == "reload":
        assert played == [("/m/film.mkv", target)] and port.calls == []
        assert owner._stay_paused is False  # a playing film restarts playing
    else:
        assert played == [] and port.calls == [("seek", target)]


def test_a_seek_before_the_streams_offset_sends_nothing(monkeypatch):
    """The stream's clock began at its offset: an earlier target is not seekable, so the
    receiver is never sent a seek (the desktop restarts the transcode there instead)."""
    port, sent = _port(monkeypatch, encoded=600.0, offset=100.0)
    assert port.seek(50.0) is False
    assert sent == []
    assert port.reload_at_seek(50.0) is True
