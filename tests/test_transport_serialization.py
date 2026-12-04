"""P0 SC-009: executable transport-command serialization regressions.

GTK-free: extract real UI method bodies and run with fake receivers/Async
callbacks. These tests never spawn GTK, FFmpeg or real network commands.
"""
from __future__ import annotations

import pathlib
import textwrap
from types import SimpleNamespace
from unittest import mock

import pytest
from gui_source import handler_globals, main_window_methods, requires_gui_modules
import audio_delay
import hls_pause_recovery
import subtitle_delay
import subtitle_restart
import subtitle_style
import playback_state


def fixture(mode="direct", *, paused=False, real_deferred_seek=False, real_restart=False):
    methods = main_window_methods()
    source = "class Transport:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(methods[name]), "    ")
        for name in ("toggle_play", "seek_to", "stop_stream", "_defer_seek",
                     "_retry_deferred_seek", "_detect_external", "_restart_at")
    )
    jobs = []
    timers = []
    cast = mock.Mock()
    cast.is_seekable.return_value = True
    cast.play.return_value = (True, "")
    cast.pause.return_value = (True, "")
    cast.seek.return_value = (True, "")
    dlna = mock.Mock()
    namespace = {
        "Async": SimpleNamespace(
            run=lambda work, done=None, failed=None, **_kwargs: jobs.append((work, done, failed))
        ),
        "castctl": cast,
        "streamer": mock.Mock(),
        "audio_delay": audio_delay,
        "subtitle_delay": subtitle_delay,
        "subtitle_style": subtitle_style,
        "subtitle_restart": subtitle_restart,
        "reliability_metrics": mock.Mock(),
        "save_config": mock.Mock(),
        "hls_pause_recovery": hls_pause_recovery,
        "playback_state": playback_state,
        "dlna": dlna,
        "pathlib": pathlib,
        "fmt_time": lambda seconds: str(int(seconds)),
        "owner_loop": SimpleNamespace(timeout_add=lambda _ms, callback: timers.append(callback) or len(timers)),
    }
    namespace.update(handler_globals())
    exec(compile(source, "<transport-serialization>", "exec"), namespace)

    class Window(namespace["Transport"]):
        def __init__(self):
            self.busy = False
            self._closing = False
            self.external = False
            self._playback_attempt = object()
            self._cast_starting = False
            self.device_state = "PAUSED" if paused else "PLAYING"
            self.session = SimpleNamespace(mode=mode, state=SimpleNamespace(
                file="/film.mkv", device="TV A", title="Film", mode=mode,
                stream_url="http://192.168.1.50:8767/movie.m3u8",
            ))
            self.tracker = mock.Mock()
            self.tracker.duration = 120.0
            self.media = None
            self.device_info = {
                "player_state": self.device_state, "title": "Film",
                "content_id": self.session.state.stream_url,
            }
            self.seekbar = mock.Mock()
            self.seekbar.buffered = 0.0
            self._preview_path = None
            self.queue_durations = {}
            self.now_playing = "/film.mkv"
            self._preview_position = 0.0
            self._current_device = "TV A"
            self._refresh_controls = mock.Mock()
            self._sync_encoder_supervision = mock.Mock()   # encoder supervision has its own tests
            self._poll_device = mock.Mock()
            self._resume_monitor = mock.Mock()
            self._stop_monitor = mock.Mock()
            self.toast = mock.Mock()
            if real_restart:
                self.cfg = {"audio": "original", "quality": "balanced"}
                self.tracker.value.return_value = None
                self.tracker.known = False
                self.media = SimpleNamespace(path=pathlib.Path("/film.mkv"), duration=120.0)
                namespace["streamer"].monitor_summary.return_value = None, ""
                self.session.state.speed = 1.0
                self.session.state.audio_track_index = -1
                self.session.state.audio_gain_db = 0.0
                self.encoder_position = 0
                self.session.stop = mock.Mock(
                    side_effect=lambda *_a, **_kw: setattr(self, "encoder_position", None))
                self.session.start_transcode = mock.Mock(
                    side_effect=lambda _media, target, **_kw: self._start_test_encoder(target))
                self._dlna_cancel = None
                for name in ("_update_audio_choices", "_start_monitor", "_set_levels_hint",
                             "_record_watch", "_console", "_rebuild_queue"):
                    setattr(self, name, mock.Mock())
            else:
                self._restart_at = mock.Mock()
            self._toggle_local_preview = mock.Mock()
            self._cast_path = mock.Mock()
            self._queue_preview = mock.Mock()
            self._show_nearest_preview = mock.Mock()
            if not real_deferred_seek:
                self._defer_seek = mock.Mock()
            self._test_timers = timers
            self.elapsed_label = mock.Mock()
            self.remaining_label = mock.Mock()
            self._join_slate_showing = lambda _info: False

        def _start_test_encoder(self, target):
            assert self.encoder_position is None
            self.encoder_position = target

        def _device(self):
            return self._current_device

        def _device_host(self, _device):
            return None

        def _dlna_renderer(self, device=None):
            return SimpleNamespace(key="renderer A") if mode == "dlna" else None

        def _local_stream(self):
            return None

    return Window(), jobs, cast, dlna


def run_job(jobs):
    work, done, failed = jobs.pop(0)
    try:
        value = work()
    except Exception as exc:
        if failed:
            failed(str(exc))
        return
    if done:
        done(value)


def takeover(window):
    window.device_info = {
        "player_state": "PLAYING",
        "title": "Other app",
        "content_id": "http://192.168.1.50:8767/other.m3u8",
    }
    window.device_state = "PLAYING"
    window._detect_external()


@requires_gui_modules("cast_discovery.py")
def test_pause_is_single_flight_and_only_updates_tracker_on_success():
    window, jobs, cast, _ = fixture()
    window.toggle_play()
    assert window.busy is True
    window.toggle_play()
    window.seek_to(25)
    assert len(jobs) == 1
    assert not window.seekbar.set_state.called
    window.tracker.set_state.assert_not_called()
    run_job(jobs)
    cast.pause.assert_called_once_with("TV A")
    assert window.busy is False
    window.tracker.set_state.assert_called_once_with(False)
    window._stop_monitor.assert_called_once_with(reset=False)
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_takeover_cancels_pending_play_without_touching_receiver():
    window, jobs, cast, _ = fixture()
    window.toggle_play()

    takeover(window)
    run_job(jobs)

    cast.play.assert_not_called()
    cast.pause.assert_not_called()
    assert window.external and not window.busy


@requires_gui_modules("cast_discovery.py")
def test_takeover_cancels_pending_seek_without_touching_receiver():
    window, jobs, cast, _ = fixture()
    window.seek_to(42)

    takeover(window)
    run_job(jobs)

    cast.seek.assert_not_called()
    assert window.external and not window.busy


@requires_gui_modules("cast_discovery.py")
def test_takeover_cancels_pending_stop_and_keeps_new_app_running():
    window, jobs, cast, _ = fixture()
    session = window.session
    session.stop = mock.Mock()
    window._record_watch = mock.Mock()
    window._stop_monitor = mock.Mock()
    window._set_levels_hint = mock.Mock()
    window._rebuild_queue = mock.Mock()
    window._finished_handled = False
    window.stop_stream()

    takeover(window)
    run_job(jobs)

    cast.stop.assert_not_called()
    cast.info.assert_not_called()
    session.stop.assert_called_once_with("TV A", send_stop=False)
    assert window.external and not window.busy


@requires_gui_modules("cast_discovery.py")
def test_external_playback_does_not_accept_a_new_transport_stop():
    window, jobs, cast, _ = fixture()
    window.session = None
    takeover(window)

    window.stop_stream()

    assert not jobs
    cast.stop.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_explicit_cast_attempt_survives_takeover_poll_during_start():
    window, _, _, _ = fixture()
    attempt = object()
    window._playback_attempt = attempt
    window._cast_starting = True

    takeover(window)

    assert window._playback_attempt is attempt


@requires_gui_modules("cast_discovery.py")
def test_transport_play_is_not_scheduled_for_already_external_playback():
    window, jobs, cast, _ = fixture()
    window.session = None
    takeover(window)

    window.toggle_play()

    assert not jobs
    cast.play.assert_not_called()
    cast.pause.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_play_failure_never_falsely_updates_tracker_or_monitor():
    window, jobs, cast, _ = fixture(paused=True)
    cast.play.return_value = (False, "Rejected by receiver")
    window.toggle_play()
    run_job(jobs)
    assert window.busy is False
    window.tracker.set_state.assert_not_called()
    window._resume_monitor.assert_not_called()
    window.toast.assert_called_with("Rejected by receiver", error=True)
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_dlna_pause_exception_is_reported_and_releases_lock():
    window, jobs, _, dlna = fixture(mode="dlna")
    dlna.pause.side_effect = RuntimeError("Network down")
    window.toggle_play()
    run_job(jobs)
    assert window.busy is False
    assert "Network down" in window.toast.call_args.args[0]
    window.tracker.set_state.assert_not_called()
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_long_paused_hls_rebuilds_from_frozen_source_time_at_one_and_two_x():
    for speed, position in ((1.0, 42.125), (2.0, 91.25)):
        window, jobs, cast, _ = fixture(mode="transcode", paused=True)
        window.external = False
        window.tracker.known = True
        window.tracker.playing = False
        window.tracker.paused_for.return_value = 35.0
        window.tracker.value.return_value = position
        window.session.state.speed = speed
        window.toggle_play()
        assert window.busy
        assert jobs == []  # no stale castctl.play against deleted HLS segments
        cast.play.assert_not_called()
        window._restart_at.assert_called_once_with(
            window.session, position, resume_after_pause=True,
        )
        window.toggle_play()
        window._restart_at.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_short_or_unknown_hls_pause_preserves_normal_receiver_resume():
    for pause_age, position in ((4.0, 40.0), (60.0, None)):
        window, jobs, cast, _ = fixture(mode="transcode", paused=True)
        window.tracker.known = True
        window.tracker.playing = False
        window.tracker.paused_for.return_value = pause_age
        window.tracker.value.return_value = position
        window.toggle_play()
        window._restart_at.assert_not_called()
        assert len(jobs) == 1
        run_job(jobs)
        cast.play.assert_called_once_with("TV A")
        window.tracker.set_state.assert_called_once_with(True)


@requires_gui_modules("cast_discovery.py")
def test_long_pause_refuses_foreign_cast_even_if_device_and_title_match():
    window, jobs, cast, _ = fixture(mode="transcode", paused=True)
    window.tracker.known = True
    window.tracker.playing = False
    window.tracker.paused_for.return_value = 120.0
    window.tracker.value.return_value = 30.0
    window.device_info["content_id"] = "http://192.168.1.50:8767/foreign.m3u8"
    window.toggle_play()
    window._restart_at.assert_not_called()
    assert len(jobs) == 0
    cast.play.assert_not_called()
    assert not window.busy
    window.toast.assert_called_once_with(
        "Receiver is playing different media; resume cancelled", error=True,
    )


@requires_gui_modules("cast_discovery.py")
def test_long_pause_does_not_restart_nonowned_or_noncast_stream():
    for mode, owner in (("dlna", "TV A"), ("direct", "TV A"), ("transcode", "TV B")):
        window, jobs, _, _ = fixture(mode=mode, paused=True)
        window.session.state.device = owner
        window.tracker.known = True
        window.tracker.playing = False
        window.tracker.paused_for.return_value = 100.0
        window.tracker.value.return_value = 42.0
        window.toggle_play()
        window._restart_at.assert_not_called()
        assert len(jobs) == 1


@requires_gui_modules("cast_discovery.py")
def test_direct_seek_is_single_flight_and_success_resyncs():
    window, jobs, cast, _ = fixture()
    window.seek_to(35)
    assert window.busy is True
    window.seek_to(80)
    window.toggle_play()
    assert len(jobs) == 1
    window.seekbar.set_state.assert_called_once_with(35, 120, 0.0)
    run_job(jobs)
    cast.seek.assert_called_once_with("TV A", 35)
    assert window.busy is False
    window._poll_device.assert_called_once()
    assert window.toast.call_args.args[0].startswith("Jumped to ")


@requires_gui_modules("cast_discovery.py")
def test_direct_seek_rejection_releases_lock_and_resyncs():
    window, jobs, cast, _ = fixture()
    cast.seek.return_value = (False, "Not seekable")
    window.seek_to(44)
    run_job(jobs)
    assert window.busy is False
    window.toast.assert_called_with("Not seekable", error=True)
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_dlna_seek_exception_releases_lock_and_resyncs():
    window, jobs, _, dlna = fixture(mode="dlna")
    session = window.session
    renderer = window._dlna_renderer()
    dlna.seek.side_effect = OSError("TV disconnected")
    window.seek_to(42)
    assert window.busy
    run_job(jobs)
    assert not window.busy
    assert "TV disconnected" in window.toast.call_args.args[0]
    dlna.seek.assert_called_once_with(renderer, 42)
    dlna.stop.assert_not_called()
    dlna.set_uri.assert_not_called()
    assert window.session is session
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_stale_callbacks_never_modify_a_replaced_session_or_device():
    """INV-008: Stale transport completion must never alter a replacement session."""
    for operation in ("toggle_play", "seek_to"):
        for replacement in ("device", "session", "closing"):
            window, jobs, _, _ = fixture()
            if operation == "toggle_play":
                window.toggle_play()
            else:
                window.seek_to(18)
            if replacement == "device":
                window._current_device = "TV B"
            elif replacement == "session":
                window.session = object()
            else:
                window._closing = True
            run_job(jobs)
            window.tracker.set_state.assert_not_called()
            window._poll_device.assert_not_called()
            # The retired command must not unlock a newer operation.
            assert window.busy


@requires_gui_modules("cast_discovery.py")
def test_delayed_pause_ack_from_replaced_receiver_cannot_change_or_retry_on_new_receiver():
    window, jobs, cast, _ = fixture()
    cast.pause.return_value = (True, "")
    window.toggle_play()  # Pause A.
    work, done, _failed = jobs.pop()
    result = work()
    assert cast.pause.call_args.args == ("TV A",)

    replacement = SimpleNamespace(
        mode="direct",
        state=SimpleNamespace(file="/next.mkv", device="TV B", title="Next"),
    )
    window.session = replacement
    window._current_device = "TV B"
    window._playback_attempt = object()
    window.device_state = "PLAYING"
    window.busy = True  # A's completion must not unlock B's operation.
    window.tracker.set_state.reset_mock()
    window._poll_device.reset_mock()

    done(result)

    assert [call.args for call in cast.pause.call_args_list] == [("TV A",)]
    cast.play.assert_not_called()
    window.tracker.set_state.assert_not_called()
    window._poll_device.assert_not_called()
    assert window.busy

    window.busy = False
    cast.pause.return_value = (True, "")
    window.toggle_play()  # A genuine pause of B still applies.
    run_job(jobs)

    assert [call.args for call in cast.pause.call_args_list] == [("TV A",), ("TV B",)]
    window.tracker.set_state.assert_called_once_with(False)
    window._poll_device.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_rejected_pause_ack_from_replaced_session_does_not_report_failure_on_new_session():
    window, jobs, cast, _ = fixture()
    cast.pause.return_value = (False, "A rejected pause")
    window.toggle_play()
    work, done, _failed = jobs.pop()
    result = work()

    window.session = SimpleNamespace(mode="direct", state=SimpleNamespace(title="Next"))
    window._current_device = "TV B"
    window._playback_attempt = object()
    window.external = False
    window.busy = True
    window.toast.reset_mock()
    window._poll_device.reset_mock()
    done(result)

    cast.pause.assert_called_once_with("TV A")
    window.toast.assert_not_called()
    window._poll_device.assert_not_called()
    assert window.busy


@requires_gui_modules("cast_discovery.py")
def test_pause_worker_exception_for_replaced_session_does_not_fail_new_session():
    window, jobs, cast, _ = fixture()
    window.toggle_play()
    _work, _done, failed = jobs.pop()

    replacement = SimpleNamespace(mode="direct", state=SimpleNamespace(title="Next"))
    window.session = replacement
    window._current_device = "TV B"
    window._playback_attempt = object()
    window.external = False
    window.busy = True
    window.toast.reset_mock()
    window._poll_device.reset_mock()

    failed("TV A disconnected")

    cast.pause.assert_not_called()
    window.toast.assert_not_called()
    window._poll_device.assert_not_called()
    assert window.busy


@requires_gui_modules("cast_discovery.py")
def test_transcode_seek_still_routes_through_hls_restart_once():
    window, jobs, _, _ = fixture(mode="transcode")
    window.seek_to(38)
    assert not jobs
    assert window.busy
    window._restart_at.assert_called_once_with(window.session, 38, feedback_label=None)
    window.seek_to(39)
    window._restart_at.assert_called_once()


@requires_gui_modules("cast_discovery.py")
def test_local_preview_still_seeks_without_remote_command():
    window, jobs, _, _ = fixture()
    window.session = None
    window._preview_path = "/film.mkv"
    window.seek_to(30)
    assert not jobs
    assert window._preview_position == 30
    window._queue_preview.assert_called_once_with(30)
    assert not window.busy


@requires_gui_modules("cast_discovery.py")
def test_bar_seek_while_busy_is_held_not_lost_and_never_overlaps():
    window, jobs, cast, _ = fixture()
    window.toggle_play()
    assert window.busy
    window.seek_to(25)  # a click/drag on the seekbar: no feedback label
    window._defer_seek.assert_called_once_with(25)
    assert len(jobs) == 1 and not window.seekbar.set_state.called
    window.toast.assert_not_called()
    run_job(jobs)
    cast.seek.assert_not_called()  # applied later by the retry, never concurrently


@requires_gui_modules("cast_discovery.py")
def test_labelled_or_exact_seeks_while_busy_are_still_refused():
    for kwargs in ({"feedback_label": "A–B repeat"}, {"exact_source_time": True}):
        window, jobs, cast, _ = fixture()
        window.toggle_play()
        window.seek_to(25, **kwargs)
        window._defer_seek.assert_not_called()
        window.toast.assert_called_with("Hold on — finishing the last command")
        assert len(jobs) == 1


@requires_gui_modules("cast_discovery.py")
def test_startup_scrubs_collapse_to_latest_position_on_readiness():
    window, jobs, cast, _ = fixture(real_deferred_seek=True)
    window.busy = True
    window._playback_attempt = object()
    window.seek_to(10)
    window.seek_to(40)
    window.seek_to(22)

    assert window._deferred_seek == 22
    assert len(window._test_timers) == 1
    assert not jobs

    window.busy = False  # the ordinary transport becomes ready
    assert window._retry_deferred_seek() is False
    assert len(jobs) == 1
    run_job(jobs)
    cast.seek.assert_called_once_with("TV A", 22)


@requires_gui_modules("cast_discovery.py")
def test_startup_scrub_is_discarded_when_stop_cancels_playback_attempt():
    window, jobs, cast, _ = fixture(real_deferred_seek=True)
    window.busy = True
    window._playback_attempt = object()
    window.seek_to(10)
    window.seek_to(40)
    window.seek_to(22)

    window._dlna_cancel = mock.Mock()
    window.stop_stream()
    window._dlna_cancel.set.assert_called_once_with()
    window.busy = False
    assert window._retry_deferred_seek() is False
    assert not jobs
    cast.seek.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_long_transcode_restart_retains_latest_seek():
    window, jobs, _, _ = fixture("transcode", real_deferred_seek=True, real_restart=True)
    session = window.session
    window.seek_to(30)
    window.seek_to(60)
    window.seek_to(90)
    assert len(jobs) == 1
    for _ in range(155):
        assert window._retry_deferred_seek() is True
    run_job(jobs)
    window._retry_deferred_seek()
    run_job(jobs)
    assert [call.args[1] for call in session.start_transcode.call_args_list] == [30, 90]
    assert session.stop.call_count == 2
    assert window.tracker.start.call_args.args[0] == window.encoder_position == 90
    assert not jobs


@requires_gui_modules("cast_discovery.py")
@pytest.mark.parametrize("encoder_started", [False, True])
def test_stop_during_transcode_restart_retires_encoder_and_queued_seek(encoder_started):
    window, jobs, cast, _ = fixture("transcode", real_deferred_seek=True, real_restart=True)
    session = window.session
    cast.info.return_value = window.device_info
    window.seek_to(30)
    work, done, _ = jobs.pop()
    result = work() if encoder_started else None
    window.seek_to(90)
    window.stop_stream()
    done(result if encoder_started else work())
    window._retry_deferred_seek()
    assert len(jobs) == 1
    run_job(jobs)
    assert window.session is None
    assert window.encoder_position is None
    assert session.start_transcode.call_count == int(encoder_started)
    assert session.stop.call_count == 1 + int(encoder_started)
    assert not jobs


@requires_gui_modules("cast_discovery.py")
def test_local_preview_seek_shows_the_nearest_cached_frame_before_decoding():
    window, _jobs, _, _ = fixture()
    window.session = None
    window._preview_path = "/film.mkv"
    window.seek_to(30)
    window._show_nearest_preview.assert_called_once_with(30)
    window._queue_preview.assert_called_once_with(30)
