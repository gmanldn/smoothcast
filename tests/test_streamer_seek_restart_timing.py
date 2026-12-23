"""Where an encoder start spends its seconds (#5696, jump-cache slice A).

Every cast and every seek restart writes ``phases.json`` beside the existing
attempt record, so a slow start can be attributed to the encoder, the first
segments or the receiver before anything is optimised. Diagnostics only: no
playback behaviour changes, and a failing diagnostic never breaks a cast.
"""
from __future__ import annotations

import contextlib
import json
from unittest import mock

import pytest

import streamer

ORDER = ["encoder_spawned", "server_ready", "segments_ready", "receiver_load_sent", "receiver_playing"]


class Attempt:
    def __init__(self, fail_phases=False):
        self.files, self.outcome, self.fail_phases = {}, None, fail_phases

    def write(self, name, data):
        if self.fail_phases and name == "phases.json":
            raise OSError("disk full")
        self.files[name] = data

    def finish(self, outcome, reason=""):
        self.outcome = (outcome, reason)


def _start(tmp_path, attempt, *, receiver_ok=True, offset=42.0):
    source = tmp_path / "film.mkv"
    source.write_bytes(b"fixture")
    media = streamer.MediaInfo(path=source, duration=600, vcodec="h264", acodec="aac",
                               pix_fmt="yuv420p", width=1280, height=720, fps=24)
    session = streamer.Session()
    session.used_software_fallback = True
    receiver = mock.Mock(side_effect=None if receiver_ok else streamer.StreamError("receiver refused"))
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(streamer, "ROOT", tmp_path))
        stack.enter_context(mock.patch.object(streamer, "FFMPEG_LOG", tmp_path / "ffmpeg.log"))
        stack.enter_context(mock.patch.object(streamer, "PROGRESS_FILE", tmp_path / "progress.log"))
        stack.enter_context(mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"))
        stack.enter_context(mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)))
        stack.enter_context(mock.patch.object(streamer, "cache_privacy"))
        media_tools = stack.enter_context(mock.patch.object(streamer, "media_tools"))
        stack.enter_context(mock.patch.object(streamer.video_policy, "make_plan", return_value=streamer.video_policy.EMPTY_PLAN))
        stack.enter_context(mock.patch.object(streamer, "font_attachments"))
        stack.enter_context(mock.patch.object(streamer.process_priority, "launch_kwargs", return_value={}))
        stack.enter_context(mock.patch.object(streamer.process_priority, "lower"))
        stack.enter_context(mock.patch.object(streamer.subprocess, "Popen", return_value=mock.MagicMock(pid=4321)))
        stack.enter_context(mock.patch.object(streamer.castctl, "reset_status_route"))
        stack.enter_context(mock.patch.object(streamer.castctl, "catt_command", side_effect=lambda args: ["catt", *args]))
        stack.enter_context(mock.patch.object(streamer, "_save_session"))
        stack.enter_context(mock.patch.object(streamer, "_terminate"))
        stack.enter_context(mock.patch.object(streamer, "_record_transcode_event"))
        stack.enter_context(mock.patch.object(streamer, "_ffmpeg_log_tail", return_value=b""))
        stack.enter_context(mock.patch("attempt_log.begin", return_value=attempt))
        stack.enter_context(mock.patch.object(session, "_filter_args", return_value=[]))
        stack.enter_context(mock.patch.object(session, "_start_server"))
        stack.enter_context(mock.patch.object(session, "_start_sampler"))
        stack.enter_context(mock.patch.object(session, "_wait_for_segments", return_value=True))
        stack.enter_context(mock.patch.object(session, "stop_owned_hls"))
        stack.enter_context(mock.patch.object(session, "_await_receiver", receiver))
        media_tools.resolve_media_tool.return_value = "ffmpeg"
        session.start_transcode(media, offset, device="TV", quality="balanced",
                                audio_profile="original", subs_file=None, burn_subs=False,
                                title="Film")
    return session


def test_a_seek_restart_records_each_phase_in_order(tmp_path):
    attempt = Attempt()
    session = _start(tmp_path, attempt, offset=42.0)
    assert attempt.outcome[0] == "started"
    phases = json.loads(attempt.files["phases.json"])
    assert list(phases) == ORDER
    assert all(isinstance(value, float) and value >= 0 for value in phases.values())
    assert [phases[name] for name in ORDER] == sorted(phases[name] for name in ORDER)
    assert session._attempt_phases is None  # nothing leaks into the next attempt


def test_a_refused_load_keeps_the_phases_it_reached(tmp_path):
    attempt = Attempt()
    with pytest.raises(streamer.StreamError):
        _start(tmp_path, attempt, receiver_ok=False)
    assert attempt.outcome[0] == "failed"
    assert list(json.loads(attempt.files["phases.json"])) == ORDER[:-1]


def test_a_failing_phase_write_never_breaks_the_cast(tmp_path):
    attempt = Attempt(fail_phases=True)
    _start(tmp_path, attempt)
    assert attempt.outcome[0] == "started" and "phases.json" not in attempt.files


def test_phase_outside_an_attempt_is_a_harmless_no_op():
    session = streamer.Session()
    session._phase("segments_ready")
    assert session._attempt_phases is None
