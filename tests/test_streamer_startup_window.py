from unittest import mock

import pytest

import streamer


def test_reset_progress_file_truncates_in_place_while_sampler_has_reader(tmp_path):
    path = tmp_path / "progress.log"
    path.write_text("out_time=00:00:04.000000\n", encoding="utf-8")

    with path.open("rb") as reader:
        streamer._reset_progress_file(path)
        assert reader.read() == b""

    assert path.read_bytes() == b""


@pytest.mark.parametrize(("embedded_subtitle_index", "expected_timeout"), [
    (None, 30),
    (2, 90),
])
def test_transcode_silent_startup_budget_is_extended_for_embedded_subtitles(
        tmp_path, embedded_subtitle_index, expected_timeout):
    source = tmp_path / "film.mkv"
    source.write_bytes(b"fixture")
    media = streamer.MediaInfo(
        path=source, duration=60, vcodec="h264", acodec="aac",
        pix_fmt="yuv420p", width=1280, height=720, fps=24,
    )
    if embedded_subtitle_index is not None:
        media.subtitle_tracks = [streamer.SubtitleTrack(
            index=embedded_subtitle_index, codec="subrip")]

    session = streamer.Session()
    session.used_software_fallback = True
    process = mock.MagicMock(pid=4321)
    with mock.patch.object(streamer, "ROOT", tmp_path), \
         mock.patch.object(streamer, "FFMPEG_LOG", tmp_path / "ffmpeg.log"), \
         mock.patch.object(streamer, "PROGRESS_FILE", tmp_path / "progress.log"), \
         mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"), \
         mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
         mock.patch.object(streamer, "cache_privacy") as privacy, \
         mock.patch.object(streamer, "media_tools") as media_tools, \
         mock.patch.object(streamer.video_policy, "make_plan",
                           return_value=streamer.video_policy.EMPTY_PLAN), \
         mock.patch.object(streamer, "font_attachments") as fonts, \
         mock.patch.object(streamer.process_priority, "launch_kwargs", return_value={}), \
         mock.patch.object(streamer.process_priority, "lower"), \
         mock.patch.object(streamer.subprocess, "Popen", return_value=process), \
         mock.patch.object(session, "_filter_args", return_value=[]), \
         mock.patch.object(session, "_start_server"), \
         mock.patch.object(session, "_start_sampler"), \
         mock.patch.object(session, "_begin_attempt", return_value="fixture plan"), \
         mock.patch.object(session, "_end_attempt"), \
         mock.patch.object(session, "_wait_for_segments", return_value=False) as wait, \
         mock.patch.object(streamer, "_terminate"):
        privacy.ensure_private_directory.return_value = None
        media_tools.resolve_media_tool.return_value = "ffmpeg"
        fonts.cleanup_fonts.return_value = None
        with pytest.raises(streamer.StreamError, match="ffmpeg was silent") as raised:
            session.start_transcode(
                media, 0, device="TV", quality="balanced", audio_profile="original",
                subs_file=None, burn_subs=False, title="Film",
                embedded_subtitle_index=embedded_subtitle_index)

    wait.assert_called_once_with(expected_timeout)
    assert raised.value.code == "ffmpeg.encoder_stalled"


@pytest.mark.parametrize("content_id, expected", [
    ("http://host/owned.m3u8", True),
    ("http://host/other.m3u8", False),
    (None, False),
])
def test_failed_hls_release_sends_at_most_one_owned_stop(monkeypatch, content_id, expected):
    url = "http://host/owned.m3u8"
    info = mock.Mock(return_value={"player_state": "BUFFERING", "content_id": content_id})
    stop = mock.Mock(return_value=(False, "Timed out"))
    monkeypatch.setattr(streamer.castctl, "info", info)
    monkeypatch.setattr(streamer.castctl, "command", stop)

    streamer.Session().stop_owned_hls("TV", url)

    info.assert_called_once_with("TV", timeout=2.0)
    if expected:
        stop.assert_called_once_with("TV", "stop", timeout=2.0)
    else:
        stop.assert_not_called()


@pytest.mark.parametrize("statuses, expected", [
    ([None, {"player_state": "BUFFERING", "content_id": "http://host/owned.m3u8"}], True),
    ([None, {"player_state": "PLAYING", "content_id": "http://host/foreign.m3u8"}], False),
    ([None], False),
])
def test_cancelled_load_waits_for_exact_owned_status_only(monkeypatch, statuses, expected):
    session = streamer.Session()
    now = [0.0]
    replies = iter(statuses)
    info = mock.Mock(side_effect=lambda *args, **kwargs: next(replies, None))
    stop = mock.Mock(return_value=(True, ""))
    monkeypatch.setattr(streamer.castctl, "info", info)
    monkeypatch.setattr(streamer.castctl, "command", stop)
    monkeypatch.setattr(streamer.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(streamer.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))

    assert session.stop_owned_hls("TV", "http://host/owned.m3u8", settle=True) is expected
    assert now[0] <= streamer.CANCELLED_LOAD_SETTLE
    if expected:
        stop.assert_called_once_with("TV", "stop", timeout=2.0)
    else:
        stop.assert_not_called()
    assert info.call_count >= 2


def test_cancelled_load_still_stops_when_the_receiver_status_is_slow(monkeypatch):
    """A loaded host delays the receiver's media status past two seconds (#6200)."""
    session = streamer.Session()
    now = [0.0]
    owned = {"player_state": "BUFFERING", "content_id": "http://host/owned.m3u8"}
    info = mock.Mock(side_effect=lambda *a, **k: owned if now[0] >= 2.5 else None)
    stop = mock.Mock(return_value=(True, ""))
    monkeypatch.setattr(streamer.castctl, "info", info)
    monkeypatch.setattr(streamer.castctl, "command", stop)
    monkeypatch.setattr(streamer.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(streamer.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))

    assert session.stop_owned_hls("TV", "http://host/owned.m3u8", settle=True) is True
    stop.assert_called_once_with("TV", "stop", timeout=2.0)
    assert streamer.CANCELLED_LOAD_SETTLE < 5.0  # inside the daemon's exit budget


def test_stale_status_does_not_repeat_route_reset(monkeypatch):
    clock = mock.Mock()
    time = 0.0

    def sleep(delay):
        nonlocal time
        time += delay

    clock.monotonic.side_effect = lambda: time
    clock.sleep.side_effect = sleep
    reset = mock.Mock()
    monkeypatch.setattr(streamer, "time", clock)
    monkeypatch.setattr(streamer.castctl, "supports_push_status", lambda: False)
    monkeypatch.setattr(streamer.castctl, "info", lambda *a, **kw: {"app_id": "stale"})
    monkeypatch.setattr(streamer.castctl, "reset_status_route", reset)

    with pytest.raises(streamer.StreamPreparationError) as raised:
        streamer.Session()._await_receiver("TV", lambda status: False, timeout=20)

    assert raised.value.code == "cast.status_unavailable"
    reset.assert_not_called()


def test_ffmpeg_compatibility_cache_tracks_replaced_binary_and_retries_failure(
        tmp_path, monkeypatch):
    import os
    import ffmpeg_compat as compat

    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"old")
    monkeypatch.setattr(compat, "_verified", {})
    monkeypatch.setattr(compat.media_tools, "resolve_media_tool", lambda _: str(binary))
    probe = mock.Mock(side_effect=[
        mock.Mock(returncode=0, stdout="ffmpeg version 7.0"),
        mock.Mock(returncode=1, stdout=""),
        mock.Mock(returncode=0, stdout="ffmpeg version 6.1"),
    ])
    monkeypatch.setattr(compat.subprocess, "run", probe)

    assert streamer.require_compatible_ffmpeg() == (7, 0)
    assert streamer.require_compatible_ffmpeg() == (7, 0)
    assert probe.call_count == 1

    previous = binary.stat()
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"new")
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(binary)
    with pytest.raises(streamer.StreamError):
        streamer.require_compatible_ffmpeg()
    assert streamer.require_compatible_ffmpeg() == (6, 1)
    assert streamer.require_compatible_ffmpeg() == (6, 1)
    assert probe.call_count == 3


def test_long_playlist_startup_checks_only_required_files(tmp_path, monkeypatch):
    session = streamer.Session()
    session._playlist_name = streamer.HLS_NAME
    playlist = tmp_path / streamer.HLS_NAME
    names = [f"segment-{index}.ts" for index in range(5_000)]
    playlist.write_text("#EXTM3U\n" + "\n".join(names) + "\n#EXT-X-ENDLIST\n",
                        encoding="utf-8")
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    check = mock.Mock(wraps=session._nonempty_hls_file)
    monkeypatch.setattr(session, "_nonempty_hls_file", check)
    (tmp_path / names[0]).write_bytes(b"segment")

    assert not session._first_segments_ready(playlist)
    (tmp_path / names[1]).touch()
    assert not session._first_segments_ready(playlist)
    (tmp_path / names[1]).write_bytes(b"segment")
    check.reset_mock()

    assert session._first_segments_ready(playlist)
    assert check.call_args_list == [mock.call(name) for name in names[:2]]
    assert not session._playlist_is_complete(playlist)
    assert check.call_args_list[-1] == mock.call(names[2])


@pytest.mark.parametrize("last_entry", ["../segment-1.ts", "segment-other-1.ts"])
def test_startup_rejects_invalid_segment_after_the_readiness_prefix(
        tmp_path, monkeypatch, last_entry):
    session = streamer.Session()
    session._playlist_name = streamer.HLS_NAME
    playlist = tmp_path / streamer.HLS_NAME
    entries = [f"segment-{index}.ts" for index in range(5_000)]
    playlist.write_text("#EXTM3U\n" + "\n".join([*entries, last_entry]) + "\n",
                        encoding="utf-8")
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    for name in entries[:2]:
        (tmp_path / name).write_bytes(b"segment")
    assert not session._first_segments_ready(playlist)


def _fake_clock():
    sleeps = []
    now = [0.0]
    clock = mock.Mock()
    clock.monotonic.side_effect = lambda: now[0]

    def sleep(delay):
        sleeps.append(delay)
        now[0] += delay

    clock.sleep.side_effect = sleep
    return clock, sleeps


def _waiting_session(monkeypatch, ready):
    session = streamer.Session()
    session.ffmpeg = None
    clock, sleeps = _fake_clock()
    monkeypatch.setattr(streamer, "time", clock)
    monkeypatch.setattr(session, "_read_progress",
                        lambda: mock.Mock(out_time=0.0, frame=None))
    monkeypatch.setattr(session, "_first_segments_ready", ready)
    return session, sleeps


def test_already_ready_prefix_incurs_zero_sleeps(monkeypatch):
    ready = mock.Mock(return_value=True)
    session, sleeps = _waiting_session(monkeypatch, ready)

    assert session._wait_for_segments(30) is True
    assert ready.call_count == 1 and sleeps == []


def test_wait_for_segments_accepts_at_the_first_eligible_check(monkeypatch):
    ready = mock.Mock(side_effect=[False, False, True])
    session, sleeps = _waiting_session(monkeypatch, ready)

    assert session._wait_for_segments(30) is True
    assert ready.call_count == 3  # checked on entry and at each wake
    assert sleeps == [0.05, 0.05]  # independent 50 ms startup target (#5953)


def test_wait_for_segments_never_accepts_below_the_minimum(monkeypatch):
    ready = mock.Mock(return_value=False)
    session, sleeps = _waiting_session(monkeypatch, ready)
    session.ffmpeg = mock.Mock(poll=lambda: None)  # still encoding, no segments yet

    assert session._wait_for_segments(1.0) is False
    assert ready.call_count == 20  # t=0 through 0.95, at 50 ms intervals
    assert sleeps == [0.05] * 20
    assert sum(sleeps) == pytest.approx(1.0)
