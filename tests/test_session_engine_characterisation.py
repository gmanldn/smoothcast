"""Characterisation of the session engine against FakeCast, no GTK (Refs #2007).

Safety net before the engine is edited for the headless host: these tests pin
what ``cast_session.SessionMixin`` and the cast path (``cast_path``) do today
for cast, pause, seek, stop, next, finish, a failed LOAD and receiver
drop/adopt.  Nothing is mocked on the receiver side: the real ``castctl`` and
``streamer.Session`` talk to the ``catt`` stand-in of ``tests/fake_receivers``.

The engine is driven the way ``MainWindow`` drives it.  ``Host`` is a plain
``SessionMixin`` subclass whose window-only attributes are recorders (the
contract is listed in ``tests/test_host_contract.py``), and ``Async.run`` is
replaced by a queue that the test pumps explicitly, so ordering is
deterministic and no timer or thread decides a result.  The receiver clock is
``FakeCast.advance``; ``streamer`` sleeps are stubbed.  A test that pins
behaviour that looks wrong says so and is ``xfail(strict=True)``.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import traceback
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import async_jobs  # noqa: E402
import cast_path  # noqa: E402
import cast_session  # noqa: E402
import castctl  # noqa: E402
import config_defaults  # noqa: E402
import hdr_tonemap  # noqa: E402
import install_store  # noqa: E402
import position_tracker  # noqa: E402
import streamer  # noqa: E402
from fake_receivers import FakeCast  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "posix", reason="FakeCast is a POSIX shebang script")

DEVICE = "Living Room"
FILM_SECONDS = 100.0


class Procs:
    """Makes the streamer's poll interval deterministic instead of timing based.

    ``streamer`` starts ``catt cast`` with Popen and then polls the receiver
    every 0.25s.  Stubbing the sleep to a no-op lets three polls race ahead of
    a slow fake catt and trip ``DirectPlaybackRejected`` (the repeated-IDLE
    fail-fast of ``_confirm_receiver``).  Instead the stubbed sleep waits for
    every ``catt cast`` helper started so far to exit, which is what the 0.25s wait
    stands for; no wall-clock sleeping and no race.
    """

    def __init__(self):
        self.started: list = []
        real = subprocess.Popen

        def recording(*args, **kwargs):
            proc = real(*args, **kwargs)
            argv = list(proc.args) if isinstance(proc.args, (list, tuple)) else []
            if "cast" in argv:  # only the load helper; other children are not awaited
                self.started.append(proc)
            return proc

        self.popen = recording

    def sleep(self, _seconds):
        for proc in self.started:
            proc.wait()  # no timeout: a timed wait polls time.sleep, i.e. this stub


class FakeAsync:
    """``Async.run`` whose jobs run when the test says so, on the test thread."""

    def __init__(self):
        self.jobs: list[tuple] = []
        self.errors: list[BaseException] = []  # work() failures, for diagnosis

    def run(self, work, done=None, failed=None, *, domain="background", valid=None):
        self.jobs.append((work, done, failed, domain))
        return True

    def pump(self, limit: int = 20) -> list[str]:
        """Run every queued job (and the jobs they queue); return the domains run."""
        ran: list[str] = []
        while self.jobs:
            assert len(ran) < limit, "job storm: the engine keeps queueing work"
            work, done, failed, domain = self.jobs.pop(0)
            ran.append(domain)
            try:
                value = work()
            except Exception as exc:  # noqa: BLE001 - mirrors async_jobs: report, then failed()
                self.errors.append(exc)
                traceback.print_exception(exc)  # shown by pytest only when the test fails
                expected = exc if isinstance(exc, async_jobs.UserFacingError) else exc.__cause__
                message = (expected.user_message if isinstance(expected, async_jobs.UserFacingError)
                           else async_jobs._FAILURE_MESSAGES.get(domain, async_jobs._DEFAULT_FAILURE))
                if failed is not None:
                    failed(message)
            else:
                if done is not None:
                    done(value)
        return ran


class Label:
    def __init__(self):
        self.text = ""

    def set_text(self, text):
        self.text = text

    def get_text(self):
        return self.text


class Seekbar:
    scrubbing = False
    buffered = None

    def __init__(self):
        self.states = []

    def set_state(self, position, duration, buffered=None, **_kw):
        self.states.append((position, duration))


class Host(cast_session.SessionMixin):
    """The window-owned half of the contract; every UI hook is recorded in ``events``."""

    def __init__(self, cfg: dict, queue: list[str]):
        self.events: list[tuple] = []
        self.toasts: list[tuple[str, bool]] = []
        self.consoles: list[str] = []
        self.cfg = cfg
        self.queue = list(queue)
        self.queue_durations: dict = {}
        self.session = None
        self.media = None
        self.now_playing = None
        self.selected_index = None
        self.busy = False
        self.external = False
        self.device_info = None
        self.device_state = "IDLE"
        self.tracker = position_tracker.PositionTracker()
        self.seekbar = Seekbar()
        self.elapsed_label = Label()
        self.remaining_label = Label()
        self.np_meta = Label()
        self.np_title = Label()
        self.preview = None
        self.menu_button = SimpleNamespace(set_menu_model=lambda _m: None)
        self.local_playback = SimpleNamespace(stop=lambda: self.events.append(("local_stop",)))
        self.ab_repeat = SimpleNamespace(manual_seek=lambda _t: None,
                                         boundary_target=lambda *_a, **_k: None)
        self._closing = False
        self._syncing = False
        self._cast_starting = False
        self._preflight_ok: set = set()
        self._preview_path = None
        self._preview_generation = 0
        self._preview_pending = None
        self._preview_position = 0.0
        self._local_video_path = None
        self._playback_attempt = None
        self._finished_handled = False
        self._dlna_cancel = None
        self._stop_context = None
        self._adopting_session = None
        self._room_service = SimpleNamespace(
            submit_queue=lambda *a: self.events.append(("submit_queue", a[1], a[2])))
        self.device_name = DEVICE

    # -- window services (recorded, never GTK) -----------------------------------
    def _device(self):
        return self.device_name

    def _device_host(self, _device):
        return "192.168.1.50"

    def _dlna_renderer(self, _device):
        return None

    def _local_stream(self):
        return None

    def toast(self, text, error=False, **_kw):
        self.toasts.append((text, error))

    def _console(self, text):
        self.consoles.append(text)

    def _record(name):  # noqa: N805 - builds recorder methods for the class body
        def method(self, *args, **_kw):
            self.events.append((name, *args))
        method.__name__ = name
        return method

    for _name in ("_refresh_controls", "_poll_device", "_rebuild_queue", "_stop_monitor",
                  "_start_monitor", "_resume_monitor", "_set_levels_hint", "_record_watch",
                  "_notify", "_add_recent", "_note_device_used", "_update_audio_choices",
                  "_update_embedded_choices", "_set_now_playing_labels", "_unload_local_video",
                  "_finish_delayed_close", "_cast_preflight_failed", "_update_transport_icon",
                  "_update_details", "_publish_portal_status", "_reset_ab_repeat", "close",
                  "_queue_preview", "_show_nearest_preview", "_toggle_local_preview",
                  "open_video"):
        locals()[_name] = _record(_name)
    del _name

    def _build_menu(self):
        return None

    def _resolve_subs(self, _path, config=None):
        return None

    def _retry_action(self):
        return None

    def _portal_timing(self):
        return None, 0.0

    def kinds(self, name):
        return [e for e in self.events if e[0] == name]


@pytest.fixture()
def rig(tmp_path):
    cast_dir = tmp_path / "cast"
    cast_dir.mkdir()
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    films = []
    for name in ("A.mp4", "B.mp4", "C.mp4"):
        film = media_dir / name
        film.write_bytes(b"x")
        films.append(str(film))
    fake_async = FakeAsync()
    procs = Procs()
    saved: list[dict] = []

    def ffprobe(path, cancel=None):
        return streamer.MediaInfo(path=pathlib.Path(path), duration=FILM_SECONDS,
                                  width=1280, height=720, fps=24.0, vcodec="h264",
                                  acodec="aac", channels=2, audio_tracks=1, direct_ok=True)

    cfg = {**config_defaults.DEFAULTS, "direct": True, "audio": "original", "subs": "off",
           "autonext": False, "loop": False, "loop_all": False}
    patches = [
        mock.patch.object(cast_session, "Async", fake_async),
        mock.patch.object(cast_path, "Async", fake_async),
        mock.patch.object(cast_session, "save_config", lambda c: saved.append(dict(c))),
        mock.patch.object(cast_path, "CONFIG_DIR", tmp_path / "config"),
        mock.patch.object(install_store, "record_event", lambda *_a, **_k: None),
        mock.patch.object(streamer, "ffprobe", ffprobe),
        mock.patch.object(streamer, "require_compatible_ffmpeg", lambda: (7, 0)),
        mock.patch.object(hdr_tonemap, "require_available", lambda _m: None),
        mock.patch.object(streamer, "_save_session", lambda *_a, **_k: None),
        mock.patch.object(streamer, "clear_session", lambda *_a, **_k: None),
        mock.patch.object(streamer, "load_session", lambda *_a, **_k: None),
        mock.patch.object(streamer.time, "sleep", procs.sleep),
        mock.patch.object(streamer.subprocess, "Popen", procs.popen),
    ]
    (tmp_path / "config").mkdir()
    # Setup can fail before yield (e.g. an unsupported receiver fixture).
    # Global subprocess/media mocks must never survive that failure.
    with ExitStack() as stack:
        for patcher in patches:
            stack.enter_context(patcher)
        cast = stack.enter_context(FakeCast(cast_dir))
        cast.add_device(DEVICE)
        host = Host(cfg, films)
        host.films = films
        host.async_ = fake_async
        host.cast = cast
        host.saved = saved
        yield host


def cast_film(host: Host, index: int = 0, offset: float = 0.0):
    reason = host._cast_path(pathlib.Path(host.films[index]), offset)
    assert reason is None
    host.async_.pump()
    host.cast.update(DEVICE, duration=FILM_SECONDS)
    return host


RECEIVER_FAILED = "The receiver command failed. Check the receiver connection and try again."


def receiver(host: Host) -> dict:
    return host.cast.device(DEVICE)


def sync_state(host: Host) -> str:
    """What the window's status poll does: copy the receiver's report into the host."""
    info = castctl.info(DEVICE)
    host.device_info = info
    host.device_state = castctl.player_state(info)
    return host.device_state


# -- cast -------------------------------------------------------------------------

def test_cast_prepares_busy_then_confirms_direct_playback(rig):
    assert rig._cast_path(pathlib.Path(rig.films[0]), 0.0) is None
    # Submitted, not yet playing: the guard is held and nothing is adopted.
    assert (rig.busy, rig._cast_starting, rig.session) == (True, True, None)
    assert rig._cast_feedback["state"] == "preparing"
    assert rig.async_.jobs and rig.async_.jobs[0][3] == "cast_start"
    assert rig.cast.calls("cast") == []
    assert rig.async_.pump()[0] == "cast_start"
    assert (rig.busy, rig._cast_starting) == (False, False)
    assert rig.session.mode == "direct" and rig.session.state.title == "A"
    assert rig.now_playing == rig.films[0] and rig.selected_index == 0
    assert rig.media.duration == FILM_SECONDS
    assert rig._cast_feedback["state"] == "confirmed"
    assert rig.tracker.known and rig.tracker.playing and rig.tracker.duration == FILM_SECONDS
    assert receiver(rig)["player_state"] == "PLAYING" and receiver(rig)["title"] == "A"
    assert receiver(rig)["content_id"] == rig.films[0]
    argv = rig.cast.calls("cast")[0]
    assert argv[:4] == ["cast", "--stream-type", "buffered", "-l"] and "--no-subs" in argv
    for hook in ("_add_recent", "_note_device_used", "_record_watch", "_rebuild_queue",
                 "_refresh_controls", "_poll_device", "_start_monitor"):
        assert rig.kinds(hook), hook
    assert ("_record_watch", "start") in rig.events
    assert any(t.startswith("Casting") and not err for t, err in rig.toasts)
    assert rig.consoles[-1].endswith("(direct)")


def test_cast_is_rejected_while_a_command_is_in_flight(rig):
    rig.busy = True
    reason = rig._cast_path(pathlib.Path(rig.films[0]), 0.0)
    assert reason == "Hold on — finishing the last command"
    assert rig.toasts == [(reason, False)]
    assert rig.async_.jobs == [] and rig.cast.calls() == []


def test_cast_without_a_receiver_is_rejected_before_any_work(rig):
    rig.device_name = "  "
    reason = rig._cast_path(pathlib.Path(rig.films[0]), 0.0)
    assert reason == "Choose a TV or speaker before casting"
    assert rig.toasts == [(reason, True)]
    assert (rig.busy, rig.async_.jobs, rig.cast.calls()) == (False, [], [])


def test_cast_with_a_resume_offset_uses_the_hls_path_not_direct(rig):
    # direct needs offset == 0; a resume offset leaves start_direct unused.
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 0, offset=30.0)
    assert rig.cast.calls("cast") == []
    assert rig.session is None and rig.busy is False
    assert rig.toasts[-1][1] is True and rig.toasts[-1][0].startswith("Cast failed:")


def test_a_second_cast_replaces_the_first_and_records_the_new_item(rig):
    cast_film(rig, 0)
    first = rig.session
    with mock.patch.object(streamer, "clear_session") as clear:
        cast_film(rig, 1)
    clear.assert_not_called()
    assert first.state is None
    assert rig.session is not first and rig.now_playing == rig.films[1]
    assert rig.selected_index == 1 and receiver(rig)["title"] == "B"
    assert [c[-1] for c in rig.cast.calls("cast")] == [rig.films[0], rig.films[1]]
    assert rig.cast.calls("stop") == []  # the old session is retired locally, not stopped on the TV


def test_a_cast_superseded_while_starting_retires_its_own_session(rig):
    rig._cast_path(pathlib.Path(rig.films[0]), 0.0)
    rig._playback_attempt = object()  # a Stop or newer selection won the race
    rig.async_.pump()
    assert rig.session is None and rig.now_playing is None
    assert rig.busy is False and rig._cast_starting is False


# -- pause / resume ----------------------------------------------------------------

def test_pause_then_resume_drive_the_receiver_and_tracker(rig):
    cast_film(rig)
    sync_state(rig)
    rig.toggle_play()
    assert rig.busy is True and rig.cast.calls("pause") == []  # nothing sent until the worker runs
    rig.async_.pump()
    assert rig.cast.calls("pause") == [["pause"]]
    assert (rig.busy, rig.tracker.playing) == (False, False)
    assert receiver(rig)["player_state"] == "PAUSED"
    assert rig.kinds("_stop_monitor")
    sync_state(rig)
    rig.toggle_play()
    rig.async_.pump()
    assert rig.cast.calls("play") == [["play"]]
    assert rig.tracker.playing is True and receiver(rig)["player_state"] == "PLAYING"
    assert rig.kinds("_resume_monitor")


def test_toggle_play_is_ignored_while_busy_and_for_external_playback(rig):
    cast_film(rig)
    rig.busy = True
    rig.toggle_play()
    assert rig.async_.jobs == [] and rig.toasts[-1][0].startswith("Casting")
    rig.busy = False
    rig.external = True
    rig.toggle_play()
    assert rig.toasts[-1] == ("External playback is not controlled by SmoothCast", True)
    assert rig.async_.jobs == []


def test_pause_on_an_offline_receiver_toasts_and_sends_nothing(rig):
    cast_film(rig)
    rig.cast.go_offline(DEVICE)
    assert sync_state(rig) == "OFFLINE"
    rig.toggle_play()
    assert rig.toasts[-1] == ("Receiver offline. Check its power and network connection.", True)
    assert rig.async_.jobs == [] and rig.cast.calls("pause") == []


def test_a_refused_pause_reports_the_receiver_message_and_frees_the_guard(rig):
    cast_film(rig)
    sync_state(rig)
    rig.cast.fail("pause", "Failed to connect", times=1)
    rig.toggle_play()
    rig.async_.pump()
    assert rig.toasts[-1] == (RECEIVER_FAILED, True)
    assert rig.busy is False and rig.tracker.playing is True
    assert receiver(rig)["player_state"] == "PLAYING"


def test_toggle_play_without_a_session_toggles_the_local_preview(rig):
    rig.toggle_play()
    assert rig.kinds("_toggle_local_preview") and rig.cast.calls() == []


# -- seek ---------------------------------------------------------------------------

def test_in_place_seek_goes_to_a_seekable_direct_receiver(rig):
    cast_film(rig)
    sync_state(rig)
    assert castctl.is_seekable(rig.device_info), rig.device_info
    rig.seek_to(40.4)
    assert rig.busy is True and rig.seekbar.states[-1] == (40.4, FILM_SECONDS)
    assert rig.cast.calls("seek") == []
    rig.async_.pump()
    assert rig.cast.calls("seek") == [["seek", "40"]]  # whole seconds on the wire; the bar keeps 40.4
    assert receiver(rig)["current_time"] == 40
    assert rig.busy is False and rig.toasts[-1] == ("Jumped to 0:40", False)


def test_seek_target_is_clamped_to_one_second_before_the_end(rig):
    cast_film(rig)
    sync_state(rig)
    rig.seek_to(10_000)
    rig.async_.pump()
    assert receiver(rig)["current_time"] == FILM_SECONDS - 1
    rig.seek_to(-5)
    rig.async_.pump()
    assert receiver(rig)["current_time"] == 0


def test_a_click_during_a_command_is_deferred_not_dropped(rig):
    cast_film(rig)
    sync_state(rig)
    rig.busy = True
    with mock.patch.object(cast_session.owner_loop, "timeout_add", return_value=7) as timer:
        rig.seek_to(55.0)
    assert rig._deferred_seek == 55.0 and rig._deferred_seek_timer == 7
    timer.assert_called_once()
    assert timer.call_args.args[0] == 100
    assert rig.async_.jobs == []
    assert rig._retry_deferred_seek() is True  # still busy: keep waiting
    rig.busy = False
    assert rig._retry_deferred_seek() is False  # free: apply it once
    assert rig._deferred_seek is None and rig.busy is True
    rig.async_.pump()
    assert receiver(rig)["current_time"] == 55


def test_a_labelled_seek_during_a_command_is_refused_not_deferred(rig):
    cast_film(rig)
    rig.busy = True
    rig.seek_to(55.0, feedback_label="Skip")
    assert rig.toasts[-1] == ("Hold on — finishing the last command", False)
    assert getattr(rig, "_deferred_seek", None) is None


def test_a_refused_seek_toasts_the_failure_and_frees_the_guard(rig):
    cast_film(rig)
    sync_state(rig)
    rig.cast.fail("seek", "nope", times=1)
    rig.seek_to(20.0)
    rig.async_.pump()
    assert rig.toasts[-1] == (RECEIVER_FAILED, True)
    assert rig.busy is False and receiver(rig)["current_time"] == 0


def test_seek_on_external_playback_is_refused(rig):
    rig.external = True
    rig.seek_to(10.0)
    assert rig.toasts == [("The position of an external stream is unknown", True)]
    assert rig.cast.calls() == []


def test_seek_with_nothing_playing_says_so(rig):
    rig.seek_to(10.0)
    assert rig.toasts == [("Nothing is playing yet", False)]


def test_seek_after_the_session_is_gone_recasts_the_current_item_at_the_target(rig):
    rig.now_playing = rig.films[0]
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        rig.seek_to(30.0)
        assert rig.busy is True  # a _cast_path was submitted at offset 30
        rig.async_.pump()
    assert rig.cast.calls("cast") == []  # offset > 0 never uses direct


def test_skip_without_a_known_position_does_nothing_useful(rig):
    rig._skip(10)
    assert rig.toasts == [("Position unknown — nothing to skip in", False)]


# -- stop ---------------------------------------------------------------------------

def test_stop_sends_stop_for_an_owned_direct_cast_and_clears_state(rig):
    cast_film(rig)
    sync_state(rig)
    old = rig.session
    rig.stop_stream()
    # Detached synchronously, cleaned up by the worker.
    assert rig.session is None and rig.busy is True and rig._stop_context[1] is old.state
    rig.async_.pump()
    assert rig.cast.calls("stop") == [["stop"]]
    assert receiver(rig)["player_state"] == "IDLE"
    assert (rig.busy, rig.now_playing, rig.tracker.known) == (False, None, False)
    assert rig.toasts[-1] == ("Stopped", False)
    assert rig.consoles[-1] == "Stopped casting to TV"
    assert rig._stop_context is None
    assert ("_record_watch", "stop") in rig.events
    assert str(rig.films[0]) in rig.saved[-1]["positions"]  # resume point stored before Stop


def test_stop_does_not_stop_a_receiver_that_now_plays_something_else(rig):
    cast_film(rig)
    sync_state(rig)
    rig.cast.update(DEVICE, title="Someone else", content_id="http://example.invalid/x")
    rig.stop_stream()
    rig.async_.pump()
    assert rig.cast.calls("stop") == []
    assert receiver(rig)["title"] == "Someone else"
    assert rig.toasts[-1] == ("Local stream stopped; receiver did not confirm Stop", False)
    assert rig.session is None and rig.busy is False


def test_stop_with_nothing_to_stop_only_refreshes(rig):
    rig.device_state = "IDLE"
    rig.stop_stream()
    assert rig.async_.jobs == [] and rig.cast.calls() == []
    assert rig.kinds("_refresh_controls") and rig.busy is False


def test_stop_during_cast_preparation_cancels_the_handoff(rig):
    rig._cast_path(pathlib.Path(rig.films[0]), 0.0)
    cancel = rig._dlna_cancel
    rig.stop_stream()
    assert cancel.is_set() and rig.toasts[-1][0].startswith("Cancelling cast setup")
    assert rig.busy is True  # the preparing cast still owns the guard
    rig.async_.pump()
    assert rig.session is None and rig.cast.calls("cast") == []
    assert rig.busy is False


def test_stop_on_external_playback_is_refused(rig):
    rig.external = True
    rig.stop_stream()
    assert rig.toasts[-1] == ("External playback is not controlled by SmoothCast", True)


# -- next / previous -----------------------------------------------------------------

def test_next_casts_the_following_queue_item_from_the_start(rig):
    cast_film(rig, 0)
    rig.on_next()
    rig.async_.pump()
    assert rig.now_playing == rig.films[1] and receiver(rig)["title"] == "B"


def test_next_on_the_last_item_does_nothing(rig):
    cast_film(rig, 2)
    calls = len(rig.cast.calls())
    rig.on_next()
    assert rig.async_.jobs == [] and len(rig.cast.calls()) == calls


def test_previous_casts_the_prior_item_and_keeps_now_playing_until_accepted(rig):
    cast_film(rig, 1)
    rig.on_prev()
    assert rig.now_playing == rig.films[1]
    rig.async_.pump()
    assert rig.now_playing == rig.films[0] and receiver(rig)["title"] == "A"


def test_previous_on_the_first_item_restarts_it_via_seek_to_zero(rig):
    cast_film(rig, 0)
    sync_state(rig)
    receiver_time = 30
    rig.cast.update(DEVICE, current_time=receiver_time)
    rig.on_prev()
    rig.async_.pump()
    assert receiver(rig)["current_time"] == 0


# -- finish ---------------------------------------------------------------------------

def finish_on_receiver(host: Host):
    """The film ends on the TV; the window's poll then calls _maybe_finished."""
    host.cast.advance(DEVICE, FILM_SECONDS)
    assert sync_state(host) == "IDLE"
    host._maybe_finished()


def test_finish_with_auto_next_off_cleans_up_and_clears_now_playing(rig):
    cast_film(rig, 0)
    old = rig.session
    finish_on_receiver(rig)
    assert rig.session is None and rig.busy is True  # held until the old stream is cleaned up
    assert rig.now_playing is None and rig.toasts[-1] == ("Finished", False)
    assert ("_notify", "finished", rig.films[0]) in rig.events
    assert ("_record_watch", "completed") in rig.events
    rig.async_.pump()
    assert rig.busy is False
    assert rig.cast.calls("stop") == []  # never stop after a confirmed IDLE: another app may have started
    assert old.state is None  # but the finished session is retired locally


def test_finish_with_auto_next_casts_the_successor(rig):
    rig.cfg["autonext"] = True
    cast_film(rig, 0)
    finish_on_receiver(rig)
    assert rig.now_playing == rig.films[1] and rig.toasts[-1] == ("Up next: B.mp4", False)
    rig.async_.pump()
    assert rig.session is not None, (rig.toasts, rig.consoles)
    assert rig.session.state.title == "B"
    assert receiver(rig)["title"] == "B" and rig.busy is False


def test_finish_with_repeat_one_recasts_the_same_item(rig):
    rig.cfg["loop"] = True
    cast_film(rig, 0)
    finish_on_receiver(rig)
    assert rig.toasts[-1] == ("Repeating: A.mp4", False)
    rig.async_.pump()
    assert [c[-1] for c in rig.cast.calls("cast")] == [rig.films[0]] * 2


def test_finish_on_the_last_item_with_repeat_all_wraps_to_the_first(rig):
    rig.cfg.update(autonext=True, loop_all=True)
    cast_film(rig, 2)
    finish_on_receiver(rig)
    rig.async_.pump()
    assert rig.now_playing == rig.films[0]


def test_finish_is_handled_once_per_session(rig):
    cast_film(rig, 0)
    finish_on_receiver(rig)
    count = len(rig.kinds("_record_watch"))
    rig.session = object()  # even if something re-attaches a session before the guard clears
    rig._maybe_finished()
    assert len(rig.kinds("_record_watch")) == count


def test_finish_is_not_acted_on_while_busy_or_without_a_session(rig):
    cast_film(rig, 0)
    rig.busy = True
    rig._maybe_finished()
    assert rig.session is not None and rig._finished_handled is False
    rig.busy = False
    rig.session = None
    rig._maybe_finished()
    assert rig._finished_handled is False and rig.kinds("_record_watch").count(("_record_watch", "completed")) == 0


def test_finish_with_auto_shutdown_closes_the_host_after_cleanup(rig):
    rig.cfg["auto_shutdown"] = True
    cast_film(rig, 0)
    finish_on_receiver(rig)
    assert not rig.kinds("close")
    rig.async_.pump()
    assert rig.kinds("close")


# -- failed LOAD ----------------------------------------------------------------------

def test_failed_load_reports_the_failure_and_leaves_nothing_adopted(rig):
    rig.cast.fail("cast", "Failed to connect", times=1)
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 0)
    assert rig.session is None and rig.now_playing is None
    assert rig.busy is False and rig._cast_starting is False
    assert rig.tracker.known is False and rig._finished_handled is False
    text, is_error = rig.toasts[-1]
    assert is_error and text.startswith("Cast failed: ")
    assert rig._cast_feedback["state"] == "failed"
    assert rig._cast_tried == [(DEVICE, "direct")]
    assert any(c.startswith("Cast failed [") for c in rig.consoles)
    assert any(e[0] == "_notify" and e[1] == "error" for e in rig.events)
    assert receiver(rig)["player_state"] == "IDLE"


def test_failed_load_after_handoff_keeps_the_previous_cast(rig):
    # Intended behaviour change (#3251). The previous direct LOAD still owns the TV.
    cast_film(rig, 0)
    previous = rig.session
    rig.cast.fail("cast", "Failed to connect", times=1)
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 1)
    assert rig.session is previous and rig.now_playing == rig.films[0]
    assert rig.tracker.known and rig.tracker.playing
    assert rig.busy is False and rig.toasts[-1][1]
    assert receiver(rig)["title"] == "A"
    assert rig.media.path == pathlib.Path(rig.films[0])
    sync_state(rig)
    rig.stop_stream()
    rig.async_.pump()
    assert rig.cast.calls("stop") == [["stop"]]
    assert receiver(rig)["player_state"] == "IDLE"


def test_failed_load_after_handoff_drops_the_previous_cast(rig):
    # Only when another load owns the TV (#3251), even one with the same title.
    cast_film(rig, 0)
    previous = rig.session
    rig.cast.update(DEVICE, content_id="other-app", title="A")
    rig.cast.fail("cast", "Failed to connect", times=1)
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 1)
    assert previous.state is None
    assert rig.session is None and rig.now_playing is None
    assert not rig.tracker.known
    assert receiver(rig)["content_id"] == "other-app"
    assert rig.cast.calls("stop") == []


def test_preflight_failure_keeps_the_previous_cast(rig):
    cast_film(rig, 0)
    previous = rig.session
    with mock.patch.object(streamer, "ffprobe", side_effect=streamer.StreamError("unreadable")):
        cast_film(rig, 1)
    assert rig.session is previous and rig.now_playing == rig.films[0]
    assert previous.state is not None and rig.busy is False
    assert rig.toasts[-1][1] is True and rig.toasts[-1][0].startswith("Cast not started: ")
    assert rig.cast.calls("cast")[-1][-1] == rig.films[0]  # nothing new was loaded


def test_an_offline_receiver_fails_the_cast_without_a_session(rig):
    rig.cast.go_offline(DEVICE)
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 0)
    assert rig.session is None and rig.busy is False
    assert rig.toasts[-1][0].startswith("Cast failed: ")


def test_a_retry_after_a_failed_load_succeeds_and_resets_the_attempt_history(rig):
    rig.cast.fail("cast", "Failed to connect", times=1)
    with mock.patch.object(streamer.Session, "start_transcode",
                           side_effect=streamer.StreamError("no ffmpeg in this test")):
        cast_film(rig, 0)
    assert rig._cast_tried
    cast_film(rig, 0)
    assert rig.session is not None and rig.session.mode == "direct"
    assert rig._cast_tried == []


# -- receiver drop and adopt -----------------------------------------------------------

def test_receiver_dropping_mid_cast_keeps_the_session_but_offline_state(rig):
    cast_film(rig)
    rig.cast.go_offline(DEVICE)
    assert sync_state(rig) == "OFFLINE"
    assert rig.session is not None and rig.now_playing == rig.films[0]
    assert playback_ended_for(rig, "PLAYING", "OFFLINE") is False


def playback_ended_for(host, previous, current):
    import playback_state
    return playback_state.playback_ended(previous, current, has_session=host.session is not None,
                                         busy=host.busy)


def test_stop_after_the_receiver_dropped_is_local_cleanup_only(rig):
    cast_film(rig)
    rig.cast.go_offline(DEVICE)
    sync_state(rig)
    rig.stop_stream()
    rig.async_.pump()
    assert rig.cast.calls("stop") == []
    assert rig.session is None and rig.busy is False
    assert rig.toasts[-1] == ("Local stream stopped; receiver did not confirm Stop", False)


def saved_direct_state(host: Host, index: int = 0, **changes):
    path = host.films[index]
    fields = dict(file=path, mode="direct", offset=0.0, duration=FILM_SECONDS, device=DEVICE,
                  title=pathlib.Path(path).stem, direct_content_id=path, audio="original")
    fields.update(changes)
    return streamer.SessionState(**fields)


def test_adopt_reattaches_to_a_cast_the_receiver_still_plays(rig):
    cast_film(rig)
    rig.session = None
    rig.now_playing = None
    rig.tracker.clear()
    rig.cast.update(DEVICE, current_time=42)
    state = saved_direct_state(rig)
    with mock.patch.object(streamer, "load_session", return_value=state):
        assert rig._adopt_session() is False  # always False: the work is asynchronous
        assert rig._adopting_session is not None and rig.session is None
        rig.async_.pump()
    assert rig._adopting_session is None
    assert rig.session.mode == "direct" and rig.now_playing == rig.films[0]
    assert rig.external is False
    assert rig.toasts[-1] == ("Reconnected to A.mp4", False)
    assert rig.tracker.known and rig.tracker.playing and rig.tracker.value() >= 42
    assert rig.session._smoothcast_direct_content_id == rig.films[0]
    assert rig.kinds("_start_monitor")[-1][1] == pathlib.Path(rig.films[0])


def test_adopt_refuses_a_receiver_playing_someone_elses_media(rig):
    cast_film(rig)
    rig.session = None
    rig.now_playing = None
    rig.cast.update(DEVICE, content_id="http://example.invalid/other", title="Other")
    with mock.patch.object(streamer, "load_session", return_value=saved_direct_state(rig)), \
         mock.patch.object(streamer, "clear_session") as clear:
        rig._adopt_session()
        rig.async_.pump()
    assert rig.session is None and rig.now_playing is None
    assert rig.toasts[-1] == ("Previous cast could not be verified", False)
    clear.assert_called_once()  # a known mismatch forgets the saved session


def test_adopt_keeps_saved_state_when_the_receiver_is_unreachable(rig):
    cast_film(rig)
    rig.session = None
    rig.now_playing = None
    rig.cast.go_offline(DEVICE)
    with mock.patch.object(streamer, "load_session", return_value=saved_direct_state(rig)), \
         mock.patch.object(streamer, "clear_session") as clear:
        rig._adopt_session()
        rig.async_.pump()
    assert rig.session is None
    assert rig.toasts[-1] == ("Previous cast could not be verified", False)
    clear.assert_not_called()


def test_adopt_ignores_a_session_saved_for_another_receiver_or_when_one_exists(rig):
    other = saved_direct_state(rig, device="Kitchen")
    with mock.patch.object(streamer, "load_session", return_value=other):
        assert rig._adopt_session() is False
    assert rig.async_.jobs == [] and rig._adopting_session is None
    cast_film(rig)
    with mock.patch.object(streamer, "load_session", return_value=saved_direct_state(rig)):
        assert rig._adopt_session() is False
    assert rig.async_.jobs == []
    with mock.patch.object(streamer, "load_session", return_value=None):
        assert rig._adopt_session() is False


def test_adopt_yields_to_a_newer_selection(rig):
    cast_film(rig)
    rig.session = None
    rig.now_playing = None
    with mock.patch.object(streamer, "load_session", return_value=saved_direct_state(rig)):
        rig._adopt_session()
    rig.queue = list(rig.films)
    rig.selected_index = 1  # the user picked another item while the probe ran
    rig.async_.pump()
    assert rig.session is None
    assert not any(t.startswith("Reconnected") for t, _ in rig.toasts)
