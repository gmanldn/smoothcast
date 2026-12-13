"""P0 #13: early Cast errors must not disrupt the original owned stream.

GTK-free: execute real extracted GUI handlers with stubbed side effects.
No receiver/network commands or live desktop are launched.
"""
from __future__ import annotations

import pathlib

import pytest

from async_jobs import UserFacingError
import textwrap
import threading
from types import SimpleNamespace
from unittest import mock

from gui_source import handler_globals, main_window_methods, requires_gui_modules
import dlna
import hdr_tonemap
import idle_slate
import playback_state
import castctl
import queue_metadata
import reliability_metrics
import streamer
import subtitle_style
import watch_history

# Reads only surviving engine modules: verified under SMOOTHCAST_GUI_ABSENT=doomed.
pytestmark = requires_gui_modules()


def window(*, device="TV", subs="auto", active=True, owner=None, dependencies=None):
    names = ("_cast_path", "_cast_preflight_failed", "stop_stream")
    methods = main_window_methods()
    source = "class Handlers:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(methods[name]), "    ")
        for name in names
    )
    ns = {"idle_slate": idle_slate, "playback_state": playback_state, "threading": threading, "pathlib": pathlib,
          "watch_history": watch_history, "queue_metadata": queue_metadata,
          "reliability_metrics": reliability_metrics,
          "hdr_tonemap": __import__("hdr_tonemap"),
          "fingerprint": __import__("fingerprint"),
          "Async": SimpleNamespace(run=lambda _work, **_kwargs: None)}
    ns.update(handler_globals())
    ns.update(dependencies or {})
    exec(compile(source, "<cast-preflight-failure>", "exec"), ns)
    previous = SimpleNamespace(
        state=SimpleNamespace(device=device if owner is None else owner),
        active=lambda: active,
    )

    class Window(ns["Handlers"]):
        def __init__(self):
            self.cfg = {"positions": {}, "subs": subs}
            self.session = previous
            self.busy = False
            self._dlna_cancel = None
            self._media_cache = {}
            self._cancel_queue_prewarm = mock.Mock()
            self._local_video_path = None
            self._preview_generation = 0
            self._preview_pending = None
            self._preview_position = 19.0
            self.local_playback = mock.Mock()
            self._unload_local_video = mock.Mock()
            self._refresh_controls = mock.Mock()
            self._cast_failed = mock.Mock()
            self._stop_monitor = mock.Mock()
            self.toast = mock.Mock()
            self._console = mock.Mock()
            self._resolve_subs = mock.Mock(return_value=None)
            self.tracker = object()

        def _device(self):
            return device

        def _dlna_renderer(self, selection):
            return None

        def _device_host(self, selection):
            return "192.168.1.41"

        def _local_stream(self):
            return None

    return Window(), previous


def test_undiscovered_dlna_does_not_stop_prior_active_cast_or_monitor():
    w, previous = window(device="DLNA · Living Room · 192.168.1.41")
    tracker = w.tracker
    reason = w._cast_path(pathlib.Path("/unavailable.mkv"), 49.0)
    assert reason == "That TV or speaker is not currently discovered; scan your network again"
    assert w.session is previous
    assert w.tracker is tracker
    w._cast_failed.assert_not_called()
    w._stop_monitor.assert_not_called()
    assert w.busy is False and w._dlna_cancel is None
    assert "That TV or speaker is not currently discovered" in w.toast.call_args.args[0]
    assert w.toast.call_args.kwargs == {"error": True}
    assert "Cast preparation failed" in w._console.call_args.args[0]
    w._refresh_controls.assert_called()


def test_missing_explicit_subtitles_preserves_position_and_old_cast():
    w, previous = window(subs="pick")
    tracker = w.tracker
    reason = w._cast_path(pathlib.Path("/another.mkv"), 33.0)
    assert reason == "Selected subtitle file is missing or unsupported; choose a valid .srt"
    w._resolve_subs.assert_called_once()
    assert w.session is previous
    assert w.tracker is tracker
    assert w._preview_position == 33.0
    w._cast_failed.assert_not_called()
    w._stop_monitor.assert_not_called()
    assert w.busy is False
    assert "subtitle file is missing" in w.toast.call_args.args[0]


def test_no_valid_predecessor_uses_normal_failure_cleanup():
    for active, owner in ((False, "TV"), (True, "Someone else")):
        w, previous = window(subs="pick", active=active, owner=owner)
        w._cast_path(pathlib.Path("/another.mkv"), 0.0)
        w._cast_failed.assert_called_once_with(
            "Selected subtitle file is missing or unsupported; choose a valid .srt"
        )
        assert w.session is previous


def test_no_previous_session_uses_normal_failure_cleanup():
    w, _ = window(subs="pick")
    w.session = None
    w._cast_path(pathlib.Path("/another.mkv"), 0.0)
    w._cast_failed.assert_called_once()


def test_independent_cast_preflight_checks_run_in_parallel(monkeypatch):
    import audio_delay
    import subtitle_delay

    rendezvous = threading.Barrier(3)
    reached = []

    def arrive(label):
        rendezvous.wait(timeout=2)
        reached.append(label)

    def run(work, *, done, failed, domain):
        try:
            done(work())
        except Exception as exc:
            failed(str(exc))

    w, _previous = window(subs="auto", dependencies={
        "Async": SimpleNamespace(run=run), "streamer": streamer,
        "audio_delay": audio_delay, "subtitle_delay": subtitle_delay,
        "subtitle_style": subtitle_style,
    })
    w.cfg.update(direct=True, audio="original")
    w.session = None
    w._closing = False
    w.np_meta = mock.Mock()
    w._resolve_subs = lambda *_args, **_kwargs: arrive("subtitles")
    monkeypatch.setattr(queue_metadata, "media_for_cast",
                        lambda *_args, **_kwargs: (arrive("media") or object(), None))
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: arrive("ffmpeg"))

    def stop_after_preflight(_media):
        raise RuntimeError("stop after preflight")

    monkeypatch.setattr(hdr_tonemap, "require_available", stop_after_preflight)

    _traced_cast_handler(w)(w, pathlib.Path("/private/movie.mkv"), 0.0)

    assert set(reached) == {"subtitles", "media", "ffmpeg"}
    w._cast_failed.assert_called_once_with("stop after preflight")
    import command_trace
    trace = command_trace.recent()[-1]
    stages = [event["stage"] for event in trace["stages"]]
    assert "preflight_started" in stages
    assert {"subtitle_scanned", "media_probed", "encoder_ready"} <= set(stages)
    assert stages.index("preflight_started") < min(
        stages.index(name) for name in ("subtitle_scanned", "media_probed", "encoder_ready"))
    assert "/private/movie.mkv" not in str(trace)

def test_incompatible_dlna_formats_preserve_previous_cast(monkeypatch):
    import audio_delay
    import subtitle_delay

    def run(work, *, done=None, failed=None, domain):
        try:
            result = work()
        except UserFacingError as exc:
            if failed is not None:
                failed(exc.user_message)
        else:
            if done is not None:
                done(result)
            else:
                raise AssertionError("incompatible cast reached playback")

    w, previous = window(device="DLNA · Living Room · 192.168.1.41", subs="off",
                         dependencies={
                             "Async": SimpleNamespace(run=run), "dlna": dlna,
                             "UserFacingError": UserFacingError,
                             "streamer": streamer, "subtitle_style": subtitle_style,
                             "audio_delay": audio_delay, "subtitle_delay": subtitle_delay,
                         })
    renderer = dlna.Renderer("Living Room", "192.168.1.41", "", "", "")
    w._dlna_renderer = mock.Mock(return_value=renderer)
    w.np_meta = mock.Mock()
    w._closing = False
    w.cfg.update(direct=True, audio="original")
    previous.stop = mock.Mock()
    monkeypatch.setattr(streamer, "ffprobe", lambda path, **_kwargs: object())
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)
    monkeypatch.setattr(dlna, "advertised_http_formats", lambda target: {"video/webm"})

    w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)

    previous.stop.assert_not_called()
    w._cast_failed.assert_not_called()
    assert w.session is previous
    assert not w.busy and w._dlna_cancel is None
    assert "no supported MP4 or MPEG-TS" in w.toast.call_args.args[0]


@pytest.mark.parametrize("overrides", [
    {"strip_mode": "manual", "strip_bass": 4.0},
    {"eq_preset": "speech"},  # saved EQ alone also needs the encoder (#6224)
])
def test_manual_master_eq_on_dlna_is_refused_before_handoff(monkeypatch, overrides):
    """#6264: manual tone/trim needs the Cast encoder; DLNA must not silently ignore it."""
    import audio_delay
    import subtitle_delay

    def run(work, *, done=None, failed=None, domain):
        try:
            result = work()
        except UserFacingError as exc:
            if failed is not None:
                failed(exc.user_message)
        else:
            if done is not None and not isinstance(result, pathlib.Path):
                raise AssertionError(f"manual master EQ reached DLNA handoff: {result!r}")

    w, previous = window(device="DLNA · Living Room · 192.168.1.41", subs="off",
                         dependencies={
                             "Async": SimpleNamespace(run=run), "dlna": dlna,
                             "UserFacingError": UserFacingError,
                             "streamer": streamer, "subtitle_style": subtitle_style,
                             "audio_delay": audio_delay, "subtitle_delay": subtitle_delay,
                         })
    renderer = dlna.Renderer("Living Room", "192.168.1.41", "", "", "")
    w._dlna_renderer = mock.Mock(return_value=renderer)
    w.np_meta = mock.Mock()
    w._closing = False
    w.cfg.update(direct=True, audio="original", **overrides)
    previous.stop = mock.Mock()
    monkeypatch.setattr(streamer, "ffprobe", lambda path, **_kwargs: object())
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)
    negotiate = mock.Mock()
    monkeypatch.setattr(dlna, "negotiate_media_type", negotiate)

    w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)

    negotiate.assert_not_called()
    previous.stop.assert_not_called()
    w._cast_failed.assert_not_called()
    assert w.session is previous
    assert "Manual master EQ requires a Cast encoder" in w.toast.call_args.args[0]


def test_stop_cancels_cast_during_probe_before_stopping_previous_session(monkeypatch):
    import audio_delay
    import subtitle_delay

    def run(work, *, done, failed, domain):
        try:
            done(work())
        except Exception as exc:
            failed(str(exc))

    w, previous = window(device="DLNA · Living Room · 192.168.1.41", subs="off",
                         dependencies={
                             "Async": SimpleNamespace(run=run), "dlna": dlna,
                             "streamer": streamer, "subtitle_style": subtitle_style,
                             "audio_delay": audio_delay, "subtitle_delay": subtitle_delay,
                         })
    renderer = dlna.Renderer("Living Room", "192.168.1.41", "", "", "")
    w._dlna_renderer = mock.Mock(return_value=renderer)
    w.np_meta = mock.Mock()
    w._closing = False
    w.cfg.update(direct=True, audio="original")
    w.tracker = mock.Mock()
    w.media = None
    previous.stop = mock.Mock()

    def probe(_path, **_kwargs):
        w.stop_stream()
        return object()

    monkeypatch.setattr(streamer, "ffprobe", probe)
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)

    w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)

    previous.stop.assert_not_called()
    w._cast_failed.assert_not_called()
    assert w.session is previous and not w.busy and w._dlna_cancel is None
    assert any("Cancelling cast setup" in call.args[0]
               for call in w.toast.call_args_list)


def test_stop_during_old_session_stop_aborts_new_receiver_handoff(monkeypatch):
    import audio_delay
    import subtitle_delay

    def run(work, *, done, failed, domain):
        try:
            done(work())
        except Exception as exc:
            failed(str(exc))

    w, previous = window(
        device="DLNA · Living Room · 192.168.1.41", subs="off",
        dependencies={
            "Async": SimpleNamespace(run=run), "dlna": dlna,
            "streamer": streamer, "audio_delay": audio_delay,
            "subtitle_delay": subtitle_delay, "subtitle_style": subtitle_style,
        },
    )
    renderer = dlna.Renderer("Living Room", "192.168.1.41", "", "", "")
    w._dlna_renderer = mock.Mock(return_value=renderer)
    w.np_meta = mock.Mock()
    w._closing = False
    w.cfg.update(direct=True, audio="original")
    w.tracker = mock.Mock()
    w.tracker.value.return_value = None
    w.media = None
    stopped = {"value": False}

    def stop_previous(*_args, **_kwargs):
        stopped["value"] = True
        w.stop_stream()

    previous.stop = mock.Mock(side_effect=stop_previous)
    previous.mode = "dlna"
    previous.active = lambda: not stopped["value"]
    monkeypatch.setattr(streamer, "ffprobe", lambda _path, **_kwargs: object())
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)
    monkeypatch.setattr(dlna, "negotiate_media_type", lambda _renderer: "video/mp4")
    with mock.patch.object(dlna, "Session") as session:
        w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)
        session.assert_not_called()
    previous.stop.assert_called_once_with(
        "DLNA · Living Room · 192.168.1.41", send_stop=True,
    )
    assert w.session is previous
    w._cast_failed.assert_called_once_with("Cast cancelled before handoff to the TV or speaker")


def test_stop_during_new_session_start_stops_owned_receiver(monkeypatch):
    import audio_delay
    import subtitle_delay

    def run(work, *, done, failed, domain):
        try:
            done(work())
        except Exception as exc:
            failed(str(exc))

    w, previous = window(
        device="TV", subs="off",
        dependencies={
            "Async": SimpleNamespace(run=run), "dlna": dlna,
            "streamer": streamer, "audio_delay": audio_delay,
            "subtitle_delay": subtitle_delay, "subtitle_style": subtitle_style,
            "playback_state": SimpleNamespace(
                hls_session_matches=lambda *_args: True,
                start_offset=lambda requested, _saved=None: requested,
            ),
            "pretty_title": lambda _path: "New Film", "DEFAULTS": {"audio_gain": 0.0},
        },
    )
    w._closing = False
    w.cfg.update(direct=False, audio="original", quality="high")
    w.tracker = mock.Mock()
    w.tracker.value.return_value = None
    w.media = None
    stopped = {"value": False}
    previous.stop = mock.Mock(side_effect=lambda *_a, **_k: stopped.update(value=True))
    previous.mode = "transcode"
    previous.active = lambda: not stopped["value"]
    previous.state.stream_url = "http://192.168.1.41:8000/movie.m3u8"
    previous.stop_owned_hls = mock.Mock()
    monkeypatch.setattr(streamer, "ffprobe", lambda _path, **_kwargs: SimpleNamespace(direct_ok=False))
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)
    stop_calls = []

    class NewSession:
        mode = "transcode"
        state = None

        def start_transcode(self, *_args, **_kwargs):
            self.state = SimpleNamespace(
                stream_url="http://192.168.1.41:8000/new.m3u8", title="New Film",
            )
            monkeypatch.setattr(castctl, "info", lambda *_a, **_k: {
                "content_id": "http://192.168.1.41:8000/new.m3u8",
                "player_state": "PLAYING", "title": "New Film",
            })
            w.stop_stream()

        def stop(self, _device, *, send_stop=True):
            stop_calls.append(send_stop)

    monkeypatch.setattr(streamer, "Session", NewSession)
    w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)

    assert stop_calls == [True, False]
    assert w._cast_failed.call_args.args == ("Cast cancelled during handoff to the TV or speaker",)


def test_missing_receiver_rejects_without_touching_current_playback():
    w, previous = window(device="")
    reason = w._cast_path(pathlib.Path("/another.mkv"), 0.0)
    assert reason == "Choose a TV or speaker before casting"
    assert w.session is previous
    assert not w.busy
    w._unload_local_video.assert_not_called()
    w.local_playback.stop.assert_not_called()
    w._cast_failed.assert_not_called()


def test_automatic_subtitle_scan_is_deferred_until_cast_worker(monkeypatch):
    import audio_delay
    import subtitle_delay

    submitted = []
    def run(work, *, done, failed, domain):
        submitted.append((work, domain))

    w, previous = window(subs="auto", dependencies={
        "Async": SimpleNamespace(run=run), "streamer": streamer,
        "subtitle_style": subtitle_style, "subtitle_delay": subtitle_delay,
        "audio_delay": audio_delay,
    })
    w.cfg.update(direct=True, audio="original")
    previous.stop = mock.Mock()
    path = pathlib.Path("/new-film.mp4")
    assert w._cast_path(path, 0.0) is None
    w._resolve_subs.assert_not_called()
    previous.stop.assert_not_called()
    assert w.busy and w._dlna_cancel is not None
    assert len(submitted) == 1
    work, domain = submitted[0]
    assert domain == "cast_start"

    # Cancellation while waiting for the worker never performs disk scans.
    w._dlna_cancel.set()
    import pytest
    with pytest.raises(streamer.StreamError, match="cancelled"):
        work()
    w._resolve_subs.assert_not_called()
    previous.stop.assert_not_called()


def test_late_cast_failure_cannot_clear_newer_attempt_controls():
    import audio_delay
    import subtitle_delay

    submitted = []

    def run(work, *, done, failed, domain):
        submitted.append((work, done, failed, domain))

    w, _previous = window(subs="auto", dependencies={
        "Async": SimpleNamespace(run=run), "streamer": streamer,
        "subtitle_style": subtitle_style, "subtitle_delay": subtitle_delay,
        "audio_delay": audio_delay,
    })
    w.cfg.update(direct=True, audio="original")
    assert w._cast_path(pathlib.Path("/new-film.mp4"), 0.0) is None
    _work, _done, failed, domain = submitted.pop()
    assert domain == "cast_start"
    w._refresh_controls.reset_mock()
    old_cancel = w._dlna_cancel

    # Model a Stop followed by another playback operation taking control.
    w._playback_attempt = object()
    w._dlna_cancel = threading.Event()
    w.busy = True
    feedback = w._cast_feedback
    failed("late failure from prior cast")

    assert w.busy is True
    assert w._dlna_cancel is not old_cancel
    assert w._cast_feedback is feedback
    w._cast_failed.assert_not_called()
    w._refresh_controls.assert_not_called()



def _traced_cast_handler(window):
    # Load the actual decorated method without importing GTK. The normal
    # GUI source helper deliberately strips decorators from extracted methods.
    import ast
    import command_trace

    path = pathlib.Path(__file__).resolve().parents[1] / "src" / "cast_path.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mixin = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == "CastPathMixin")
    method = next(node for node in mixin.body
                  if isinstance(node, ast.FunctionDef) and node.name == "_cast_path")
    namespace = dict(window._cast_path.__func__.__globals__, command_trace=command_trace)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["_cast_path"]


def test_desktop_missing_subtitles_creates_private_cast_rejection_trace():
    import command_trace

    w, previous = window(subs="pick")
    cast = _traced_cast_handler(w)
    assert cast(w, pathlib.Path("/private/secret-film.mkv"), 0.0)
    trace = command_trace.recent()[-1]
    assert trace["source"] == "desktop" and trace["action"] == "cast"
    assert any(event["stage"] == "rejected" and event.get("code") == 422
               for event in trace["stages"])
    assert "secret-film" not in str(trace)
    assert command_trace.current_id() is None and w.session is previous


def test_cast_reuses_existing_portal_trace_without_new_identity():
    import command_trace

    w, previous = window(device="")
    cast = _traced_cast_handler(w)
    with command_trace.scope("portal", "cast") as trace:
        assert cast(w, pathlib.Path("/private/film.mkv"), 0.0)
        assert command_trace.current_id() == trace.id
    assert any(event["stage"] == "rejected" and event.get("code") == 400
               for event in trace.stages)
    assert w.session is previous


@pytest.mark.parametrize("overrides", [
    {"compressor_preset": "cinema"},
    {"eq_preset": "bass_boost"},
])
def test_first_cast_passes_saved_compressor_or_eq_to_the_encoder(monkeypatch, overrides):
    """#7033: the first cast must carry the saved compressor/EQ, not only a manual strip."""
    import audio_delay
    import subtitle_delay

    def run(work, *, done, failed, domain):
        try:
            done(work())
        except Exception as exc:
            failed(str(exc))

    w, previous = window(
        device="TV", subs="off",
        dependencies={
            "Async": SimpleNamespace(run=run), "dlna": dlna,
            "streamer": streamer, "audio_delay": audio_delay,
            "subtitle_delay": subtitle_delay, "subtitle_style": subtitle_style,
            "playback_state": SimpleNamespace(
                hls_session_matches=lambda *_args: True,
                start_offset=lambda requested, _saved=None: requested,
            ),
            "pretty_title": lambda _path: "New Film", "DEFAULTS": {"audio_gain": 0.0},
        },
    )
    w._closing = False
    w.cfg.update(direct=False, audio="original", quality="high", strip_mode="autogain", **overrides)
    w.tracker = mock.Mock()
    w.tracker.value.return_value = None
    w.media = None
    previous.stop = mock.Mock()
    previous.state.stream_url = "http://192.168.1.41:8000/movie.m3u8"
    previous.stop_owned_hls = mock.Mock()
    previous.mode = "transcode"
    previous.active = lambda: False
    monkeypatch.setattr(streamer, "ffprobe", lambda _path, **_kwargs: SimpleNamespace(direct_ok=False))
    monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: None)
    seen = {}

    class NewSession:
        mode = "transcode"
        state = None

        def start_transcode(self, *_args, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("captured")

        def stop(self, _device, *, send_stop=True):
            pass

    monkeypatch.setattr(streamer, "Session", NewSession)
    w._cast_path(pathlib.Path("/new-film.mp4"), 0.0)
    assert "master_strip" in seen, w._cast_failed.call_args
