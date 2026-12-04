"""Executable receiver-ownership regressions; no GTK or actual Cast device.

P0 SC-058: treat saved sessions as untrusted until an exact receiver stream
identity and completed local HLS are confirmed. Stop must not hit other media.
"""
from __future__ import annotations

import pathlib
import secrets
import textwrap
import time
from types import SimpleNamespace
from unittest import mock

from gui_source import main_window_methods, requires_gui_modules
import castctl
import idle_slate
import playback_state
import reliability_metrics
import streamer

URL = "http://192.168.1.10:8767/movie.m3u8"
GOOD = {"player_state": "PLAYING", "content_id": URL, "title": "Film", "current_time": 0.0}
OTHER = {"player_state": "PLAYING", "content_id":
         "http://192.168.1.10:8767/other.m3u8", "title": "Other"}


def extracted(*names, async_runs):
    code = "class Methods:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(main_window_methods()[name]), "    ")
        for name in names
    )
    namespace = {
        "streamer": streamer,
        "playback_state": playback_state,
        "castctl": castctl,
        "idle_slate": idle_slate,
        "reliability_metrics": reliability_metrics,
        "fmt_time": castctl.fmt_time,
        "pathlib": pathlib,
        "time": time,
        "secrets": secrets,
        "Async": SimpleNamespace(run=lambda work, done=None, failed=None, **_kwargs:
                                 async_runs.append((work, done, failed))),
        "save_config": lambda _cfg: None,
        "install_store": SimpleNamespace(record_event=lambda *_a, **_k: None),
    }
    exec(compile(code, "<hls-adoption-handlers>", "exec"), namespace)
    return namespace["Methods"]


def saved_state():
    return streamer.SessionState(
        file="/film.mkv", mode="transcode", offset=35.0, duration=200.0,
        device="TV", title="Film", stream_url=URL, started_at=time.time()-5,
    )


class PendingSession:
    def __init__(self, *, recoverable=True):
        self.state = None
        self.recoverable = recoverable
        self.stop = mock.Mock(side_effect=lambda _device, *, send_stop=True: bool(send_stop))

    def restore(self, state):
        self.state = state

    @property
    def mode(self):
        return self.state.mode

    def active(self):
        return self.mode == "direct"  # completed HLS encoder or active direct cast

    def recoverable_hls(self):
        return self.recoverable


def window(*names):
    queued = []
    Methods = extracted(*names, async_runs=queued)
    class Window(Methods):
        def __init__(self):
            self.cfg = {"device": "TV"}
            self.session = None
            self.busy = False
            self.external = False
            self._cast_starting = False
            self._closing = False
            self._dlna_cancel = None
            self._preview_path = None
            self._preview_generation = 0
            self.selected_index = None
            self.device_state = "PLAYING"
            self.device_info = None
            self.media = None
            self.queue = []
            self._room_service = SimpleNamespace(
                submit_queue=lambda _request, _action, paths: self.queue.extend(paths))
            self.tracker = mock.Mock()
            self.tracker.value.return_value = None
            for name in ("_refresh_controls", "_poll_device", "_rebuild_queue", "_sync_encoder_supervision",
                         "_start_monitor", "_set_levels_hint",
                         "_set_now_playing_labels", "_stop_monitor",
                         "_console", "toast", "_cast_failed", "_record_watch"):
                setattr(self, name, mock.Mock())
            self._finished_handled = False
            self._join_slate_showing = lambda _info: False  # idle slate is not user playback (#420)

        def _device(self):
            return self.cfg["device"]

        def _dlna_renderer(self, _device=None):
            return None

    return Window(), queued


def test_completed_hls_is_not_published_until_worker_proves_ownership():
    w, jobs = window("_adopt_session")
    candidate = PendingSession()
    media = SimpleNamespace(path=pathlib.Path("/film.mkv"), duration=200.0)
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=candidate), \
         mock.patch.object(streamer, "ffprobe", return_value=media), \
         mock.patch.object(castctl, "info", return_value=GOOD):
        w._adopt_session()
        assert w.session is None
        assert w.queue == []
        assert not w.tracker.start.called
        assert len(jobs) == 1
        work, done, _ = jobs.pop()
        answer = work()
        assert w.session is None  # even a completed worker doesn't own the TV
        done(answer)
    assert w.session is candidate
    assert w.external is False
    assert w.now_playing == "/film.mkv"
    assert w.queue == ["/film.mkv"]
    w.tracker.start.assert_called()
    w._start_monitor.assert_called_once()


def test_other_content_on_same_hls_port_is_never_adopted():
    w, jobs = window("_adopt_session")
    candidate = PendingSession()
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=candidate), \
         mock.patch.object(streamer, "clear_session") as clear, \
         mock.patch.object(castctl, "info", return_value=OTHER), \
         mock.patch.object(streamer, "ffprobe") as probe:
        w._adopt_session()
        work, done, _ = jobs.pop()
        done(work())
    assert w.session is None
    assert w.queue == []
    assert not w.tracker.start.called
    probe.assert_not_called()
    clear.assert_called_once()


def test_missing_hls_segments_cannot_claim_matching_receiver():
    w, jobs = window("_adopt_session")
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=PendingSession(recoverable=False)), \
         mock.patch.object(castctl, "info", return_value=GOOD), \
         mock.patch.object(streamer, "ffprobe") as probe:
        w._adopt_session()
        work, done, _ = jobs.pop()
        done(work())
    assert w.session is None
    probe.assert_not_called()


def test_inflight_recovery_cannot_overwrite_new_cast_or_changed_target():
    for interruption in ("cast", "busy", "close", "target", "selection"):
        w, jobs = window("_adopt_session")
        media = SimpleNamespace(path=pathlib.Path("/film.mkv"), duration=200.0)
        with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
             mock.patch.object(streamer, "Session", return_value=PendingSession()), \
             mock.patch.object(castctl, "info", return_value=GOOD), \
             mock.patch.object(streamer, "ffprobe", return_value=media):
            w._adopt_session()
            work, done, _ = jobs.pop()
            result = work()
            if interruption == "cast":
                replacement = object()
                w.session = replacement
            elif interruption == "busy":
                w.busy = True
            elif interruption == "close":
                w._closing = True
            elif interruption == "selection":
                w._preview_path = "/new.mkv"
                w._preview_generation += 1
            else:
                w.cfg["device"] = "Another TV"
            done(result)
        assert w.session is (replacement if interruption == "cast" else None)
        if interruption == "selection":
            assert w._preview_path == "/new.mkv"
        assert not w.tracker.start.called


def test_recovery_does_not_start_after_user_already_selected_new_media():
    w, jobs = window("_adopt_session")
    w._preview_path = "/new.mkv"
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=PendingSession()):
        w._adopt_session()
    assert jobs == []
    assert w._preview_path == "/new.mkv"
    assert getattr(w, "_adopting_session", None) is None


def test_failed_recovery_does_not_report_after_user_selects_new_media():
    w, jobs = window("_adopt_session")
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=PendingSession()):
        w._adopt_session()
        _, _, failed = jobs.pop()
        w._preview_path = "/new.mkv"
        w._preview_generation += 1
        failed("receiver unavailable")
    assert w._adopting_session is None
    assert w._preview_path == "/new.mkv"
    w._console.assert_not_called()


def test_unavailable_receiver_does_not_discard_saved_session():
    w, jobs = window("_adopt_session")
    with mock.patch.object(streamer, "load_session", return_value=saved_state()), \
         mock.patch.object(streamer, "Session", return_value=PendingSession()), \
         mock.patch.object(castctl, "info", return_value=None), \
         mock.patch.object(streamer, "clear_session") as clear:
        w._adopt_session()
        work, done, _ = jobs.pop()
        done(work())
    assert w.session is None
    clear.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_external_detector_requires_exact_saved_url_even_when_encoder_alive():
    w, _ = window("_detect_external")
    w.session = PendingSession()
    w.session.restore(saved_state())
    for info, is_external in ((GOOD, False), (OTHER, True)):
        w.device_info = info
        w.device_state = "PLAYING"
        w._detect_external()
        assert w.external is is_external


@requires_gui_modules("cast_discovery.py")
def test_external_native_clock_shows_total_length_not_negative_remaining():
    w, _ = window("_detect_external")

    class Label:
        def __init__(self):
            self.text = ""

        def set_text(self, text):
            self.text = text

        def set_tooltip_text(self, _text):
            pass

    w.np_title = Label()
    w.np_meta = Label()
    w.elapsed_label = Label()
    w.remaining_label = Label()
    w.seekbar = SimpleNamespace(scrubbing=False, set_state=lambda *_args, **_kwargs: None)
    w.device_info = {"player_state": "PLAYING", "current_time": 42,
                     "duration": 3723.6, "stream_type": "BUFFERED"}
    w._detect_external()
    assert w.elapsed_label.text == "0:42"
    assert w.remaining_label.text == "1:02:04"

    w.device_info = {"player_state": "PLAYING", "current_time": 0,
                     "duration": 0, "stream_type": "LIVE"}
    w._detect_external()
    assert w.remaining_label.text == "Live"

    w.device_info = {"player_state": "PLAYING", "current_time": 10,
                     "duration": None, "stream_type": "BUFFERED"}
    w._detect_external()
    assert w.remaining_label.text == "Length unknown"


def test_stop_rechecks_receiver_identity_before_sending_remote_stop():
    for info, expected in ((GOOD, True), (OTHER, False), (None, False)):
        w, jobs = window("stop_stream")
        w.session = PendingSession()
        w.session.restore(saved_state())
        with mock.patch.object(castctl, "info", return_value=info), \
             mock.patch.object(castctl, "stop") as stop_other:
            w.stop_stream()
            work, done, _ = jobs.pop()
            sent = work()
            done(sent)
        assert sent is expected
        w._console.assert_called()
        # session.stop handles own process cleanup; no direct fallback Stop.
        stop_other.assert_not_called()


def recover_at(info, *, saved_duration=200.0, probed_duration=200.0):
    w, jobs = window("_adopt_session")
    state = saved_state()
    state.duration = saved_duration
    state.speed = 2.0
    media = SimpleNamespace(path=pathlib.Path(state.file), duration=probed_duration)
    with mock.patch.object(streamer, "load_session", return_value=state), \
         mock.patch.object(streamer, "Session", return_value=PendingSession()), \
         mock.patch.object(streamer, "ffprobe", return_value=media), \
         mock.patch.object(castctl, "info", return_value=info):
        w._adopt_session()
        work, done, _ = jobs.pop()
        done(work())
    return w, state


def test_restart_accepts_zero_receiver_time_and_saved_source_runtime():
    w, state = recover_at({**GOOD, "stream_type": "LIVE", "duration": 0})
    w.tracker.start.assert_called_once_with(35.0, 200.0, True, rate=2.0)
    assert w.session.state is state and not w.external


def test_restart_paused_or_buffering_uses_source_time_without_wall_time():
    for status in ("PAUSED", "BUFFERING"):
        w, _ = recover_at({**GOOD, "player_state": status, "current_time": 17.0})
        w.tracker.start.assert_called_once_with(69.0, 200.0, False, rate=2.0)


def test_restart_missing_or_invalid_position_never_guesses_playhead():
    for current in (None, True, -1, float("nan"), float("inf"), "invalid"):
        w, _ = recover_at({**GOOD, "current_time": current})
        assert w.session is not None and not w.external
        w.tracker.start.assert_not_called()
        w.tracker.clear.assert_called_once()
        assert w.tracker.duration == 200.0


def test_restart_uses_probed_duration_when_saved_runtime_missing():
    w, state = recover_at({**GOOD, "current_time": 10}, saved_duration=0.0,
                          probed_duration=240.0)
    w.tracker.start.assert_called_once_with(55.0, 240.0, True, rate=2.0)
    assert state.duration == 240.0


DIRECT_ID = "http://192.168.1.10:9000/movie.mp4"
DIRECT_STATUS = {"player_state": "PAUSED", "title": "Film",
                 "content_id": DIRECT_ID, "current_time": 42.0}


def saved_direct(identity=DIRECT_ID):
    state = saved_state()
    state.mode = "direct"
    state.stream_url = ""
    state.direct_content_id = identity
    return state


def test_direct_restart_requires_persisted_exact_identity():
    for identity, info, expected in (
        (DIRECT_ID, DIRECT_STATUS, True),
        (DIRECT_ID, {**DIRECT_STATUS, "content_id": "http://other/movie.mp4"}, False),
        (DIRECT_ID, {**DIRECT_STATUS, "content_id": None}, False),
        ("", DIRECT_STATUS, False),
    ):
        w, jobs = window("_adopt_session")
        state = saved_direct(identity)
        media = SimpleNamespace(path=pathlib.Path(state.file), duration=200.0)
        with mock.patch.object(streamer, "load_session", return_value=state), \
             mock.patch.object(streamer, "Session", return_value=PendingSession()), \
             mock.patch.object(streamer, "ffprobe", return_value=media) as probe, \
             mock.patch.object(streamer, "clear_session"), \
             mock.patch.object(castctl, "info", return_value=info):
            w._adopt_session()
            work, done, _ = jobs.pop()
            done(work())
        assert (w.session is not None) is expected
        if expected:
            assert w.session._smoothcast_direct_content_id == DIRECT_ID
            w.tracker.start.assert_called_once_with(42.0, 200.0, False, rate=1.0)
        else:
            probe.assert_not_called()
            w.tracker.start.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_direct_poll_never_claims_same_title_different_content():
    w, _ = window("_detect_external")
    w.session = PendingSession()
    w.session.restore(saved_direct())
    for info, external in (
        (DIRECT_STATUS, False),
        ({**DIRECT_STATUS, "content_id": "http://other/movie.mp4"}, True),
        ({**DIRECT_STATUS, "content_id": ""}, True),
    ):
        w.device_info = info
        w.device_state = "PAUSED"
        w._detect_external()
        assert w.external is external
