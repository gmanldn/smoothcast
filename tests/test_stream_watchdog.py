"""P0 #17: deterministic, GTK-free playback stall and retry tests."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gui_source import main_window_methods, requires_gui_modules
import progress_model
import stream_watchdog


def observe(w, now, *, session=None, epoch=1, state="PLAYING",
            owned=True, busy=False, encoded=10.0, received=5.0,
            done=False, remaining=100.0):
    if session is None:
        session = "movie A"
    return w.observe(
        session=session, epoch=epoch, now=now,
        receiver_state=state, owned=owned, busy=busy,
        encoder_seconds=encoded, receiver_seconds=received,
        encoder_done=done, seconds_remaining=remaining,
    )


def test_encoder_stall_restarts_once_and_stays_bounded_across_generation():
    """INV-002: Exactly one watchdog restart per owned movie is permitted."""
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35, max_restarts=1)
    assert observe(w, 0) is None
    assert observe(w, 10, encoded=11, received=6) is None
    assert observe(w, 29, encoded=11, received=9) is None
    assert observe(w, 30, encoded=11, received=9) == "encoder_stalled"
    assert w.restarts == 1
    # A restart produces a new FFmpeg timeline but not a new movie/session.
    assert observe(w, 31, epoch=2, encoded=0, received=0) is None
    assert observe(w, 52, epoch=2, encoded=0, received=2) == "recovery_exhausted"
    assert observe(w, 70, epoch=2, encoded=0, received=2) is None
    # Switching films resets the allowance.
    assert observe(w, 71, session="movie B", encoded=1, received=1) is None
    assert w.restarts == 0
    assert observe(w, 95, session="movie B", encoded=1, received=1) == "encoder_stalled"


def test_receiver_stall_only_when_encoder_advances_and_ownership_confirmed():
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35)
    assert observe(w, 0, encoded=4, received=8) is None
    assert observe(w, 20, encoded=24, received=8) is None
    assert observe(w, 36, encoded=40, received=8) == "receiver_stalled"
    assert w.restarts == 1
    missing = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35)
    assert observe(missing, 0, encoded=None, received=8) is None
    assert observe(missing, 60, encoded=None, received=8) is None
    assert missing.restarts == 0


def test_paused_busy_foreign_offline_and_finished_never_restart():
    gates = (
        {"state": "PAUSED"},
        {"state": "OFFLINE"},
        {"state": "IDLE"},
        {"owned": False},
        {"busy": True},
        {"done": True},
        {"remaining": 3},
    )
    for gate in gates:
        w = stream_watchdog.StreamWatchdog(encoder_timeout=20)
        assert observe(w, 0) is None
        assert observe(w, 100, **gate) is None, gate
        assert w.restarts == 0, gate
        # An ownership/pause transition must not immediately consume retry.
        assert observe(w, 101) is None, gate
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20)
    assert observe(w, 0) is None
    assert w.observe(session=None, epoch=None, now=100,
                     receiver_state="IDLE", owned=False, busy=False,
                     encoder_seconds=None, receiver_seconds=None) is None
    assert w.restarts == 0


def test_invalid_or_backward_progress_never_misdiagnosed_as_starvation():
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35)
    assert observe(w, 0, encoded=float("nan"), received=float("nan")) is None
    assert observe(w, 50, encoded=float("inf"), received=-5) is None
    assert w.restarts == 0
    assert observe(w, 51, encoded=20, received=10) is None
    # A seek/restart resets epoch and observed clocks.
    assert observe(w, 52, epoch=2, encoded=0, received=0) is None
    assert observe(w, 60, epoch=2, encoded=1, received=2) is None


URL = "http://192.168.1.10:8767/movie.m3u8"


def fake_window():
    w = SimpleNamespace()
    state = SimpleNamespace(mode="transcode", stream_url=URL, title="Film",
                            duration=140.0, offset=0.0, started_at=42.0)
    session = SimpleNamespace(mode="transcode", state=state)
    w.session = session
    w.device_info = {"player_state": "PLAYING", "content_id": URL,
                     "title": "Film", "current_time": 6.0}
    w.device_state = "PLAYING"
    w.busy = False
    w._closing = False
    w._cast_starting = False
    w._stream_watchdog = stream_watchdog.StreamWatchdog(
        encoder_timeout=20, receiver_timeout=35
    )
    for method in ("_refresh_controls", "_restart_at", "toast", "_console"):
        setattr(w, method, mock.Mock())
    return w, session

clock = [0.0]


def test_gui_wiring_restarts_own_hls_once_at_source_clock_and_never_blocks():
    w, session = fake_window()
    with mock.patch.object(stream_watchdog.time, "monotonic", side_effect=lambda: clock[0]):
        clock[0] = 0
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8, progress="continue"), 75)
        clock[0] = 21
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8, progress="continue"), 75)
        assert w.busy
        w._restart_at.assert_called_once_with(session, 75)
        w._console.assert_called_once()
        clock[0] = 50
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8, progress="continue"), 75)
    w._restart_at.assert_called_once()



def test_gui_wiring_refuses_remote_takeover_of_unrelated_content():
    w, _ = fake_window()
    w.device_info["content_id"] = "http://192.168.1.10:8767/other.m3u8"
    with mock.patch.object(stream_watchdog.time, "monotonic", side_effect=lambda: clock[0]):
        clock[0] = 0
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8), 20)
        clock[0] = 100
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8), 20)
    w._restart_at.assert_not_called()
    assert not w.busy


def test_gui_wiring_never_restarts_completed_or_paused_movie():
    w, _ = fake_window()
    with mock.patch.object(stream_watchdog.time, "monotonic", side_effect=lambda: clock[0]):
        clock[0] = 0
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8), 20)
        w.device_state = "PAUSED"
        clock[0] = 100
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8), 20)
        w.device_state = "PLAYING"
        clock[0] = 101
        stream_watchdog.recover_window(w, progress_model.Progress(out_time=8, progress="end"), 130)
    w._restart_at.assert_not_called()


@requires_gui_modules("cast_av.py", "cast_control.py", "cast_discovery.py", "cast_lifecycle_actions.py", "cast_portal.py", "cast_portal_host.py", "cast_queue.py", "cast_settings.py", "playlist_ui.py", "queue_row_ui.py", "queue_selection.py")
def test_existing_ui_tick_calls_watchdog_without_new_timer_or_cast():
    source = main_window_methods()["_tick"]
    assert "stream_watchdog.recover_window(self, snapshot, position)" in source
    init_source = main_window_methods()["__init__"]
    assert "self._playback_status = PlaybackStatusState()" in init_source
    playback_state = (Path(__file__).parents[1] / "src" / "playback_status_state.py").read_text()
    assert "default_factory=stream_watchdog.StreamWatchdog" in playback_state
    timer_source = main_window_methods()["_sync_ui_timers"]
    assert 'w._set_ui_timer("seek", schedule.seek_ms, w._tick)' in timer_source
    assert 'w._set_ui_timer("watchdog", schedule.watchdog_ms, w._hidden_watchdog_tick)' in timer_source
    assert "stream_watchdog.recover_window(w, session.progress()" in (
        main_window_methods()["_hidden_watchdog_tick"]
    )


def test_stale_receiver_status_is_unverified_and_never_restarts_a_healthy_stream():
    """A missed status poll freezes the cached playhead; that is not a receiver stall."""
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35)

    def seen(now, age, encoded, received=8):
        return w.observe(session="movie", epoch=1, now=now, receiver_state="PLAYING",
                         owned=True, busy=False, encoder_seconds=encoded,
                         receiver_seconds=received, receiver_age=age, seconds_remaining=100.0)

    assert seen(0, 0.5, 4) is None
    # Status polls keep missing: the reading ages while the encoder keeps going.
    for now in range(10, 130, 10):
        assert seen(now, 9.0 + now, 4 + now) is None
    assert w.restarts == 0
    # The same frozen playhead with a fresh reading is a real stall.
    assert seen(131, 0.5, 135) is None
    assert seen(170, 0.5, 174) == "receiver_stalled"
    assert w.restarts == 1


def test_a_reading_just_inside_the_freshness_limit_still_counts():
    w = stream_watchdog.StreamWatchdog(encoder_timeout=20, receiver_timeout=35)
    edge = stream_watchdog.STALE_RECEIVER_STATUS_SECONDS
    kwargs = dict(session="m", epoch=1, receiver_state="PLAYING", owned=True, busy=False,
                  receiver_seconds=8, receiver_age=edge, seconds_remaining=100.0)
    assert w.observe(now=0, encoder_seconds=4, **kwargs) is None
    assert w.observe(now=36, encoder_seconds=40, **kwargs) == "receiver_stalled"


def test_gui_wiring_ignores_a_status_reading_older_than_the_limit():
    w, session = fake_window()
    w._receiver_seen_at = -100.0          # last good reading is long gone
    with mock.patch.object(stream_watchdog.time, "monotonic", side_effect=lambda: clock[0]):
        for tick in (0, 21, 50):
            clock[0] = tick
            stream_watchdog.recover_window(
                w, progress_model.Progress(out_time=8 + tick, progress="continue"), 75)
    w._restart_at.assert_not_called()


def test_restart_evidence_line_reports_numbers_and_tolerates_missing_values():
    line = stream_watchdog._evidence("receiver_stalled", 120.0, None, float("nan"), 3.25, "PLAYING")
    assert line == ("cause=receiver_stalled receiver_state=PLAYING encoder_out=120.0s "
                    "receiver_pos=n/a buffer_ahead=n/a receiver_age=3.2s")
