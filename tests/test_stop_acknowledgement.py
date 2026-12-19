"""Stop state reports remote acknowledgement, not local cleanup success."""
from __future__ import annotations

from pathlib import Path
import sys
import textwrap
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import dlna
import playback_state
import reliability_metrics
import streamer
from gui_source import main_window_methods, requires_gui_modules


def test_cast_session_stop_returns_receiver_result(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", mock.Mock())
    monkeypatch.setattr(streamer, "_terminate", mock.Mock())
    monkeypatch.setattr(streamer.castctl, "stop", mock.Mock(return_value=(False, "offline")))
    session = streamer.Session()
    session.state = streamer.SessionState(
        file="film.mp4", mode="direct", offset=0, duration=60,
        device="TV", title="Film",
    )
    session._playlist_name = "unmanaged.m3u8"
    session._segment_pattern = "unused-*.ts"
    session._stop_sampler = mock.Mock()

    assert session.stop("TV") is False
    streamer.castctl.stop.assert_called_once_with("TV")


def test_local_session_cleanup_without_remote_stop_reports_false(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer, "clear_session", mock.Mock())
    monkeypatch.setattr(streamer, "_terminate", mock.Mock())
    stop = mock.Mock()
    monkeypatch.setattr(streamer.castctl, "stop", stop)
    session = streamer.Session()
    session._playlist_name = "unmanaged.m3u8"
    session._segment_pattern = "unused-*.ts"
    session._stop_sampler = mock.Mock()

    assert session.stop("TV", send_stop=False) is False
    stop.assert_not_called()


@pytest.mark.parametrize(("failure", "expected"), [(False, True), (True, False)])
def test_dlna_session_stop_reports_soap_result(monkeypatch, failure, expected):
    session = dlna.Session()
    renderer = object()
    session.renderer = renderer
    session._owns_renderer = True
    send = mock.Mock(side_effect=dlna.DlnaError("unreachable") if failure else None)
    monkeypatch.setattr(dlna, "stop", send)

    assert session.stop("TV") is expected
    send.assert_called_once_with(renderer)


def make_window(stop_result):
    methods = main_window_methods()
    source = "\n".join(
        textwrap.indent(textwrap.dedent(methods[name]), "    ")
        for name in ("stop_stream", "_detect_external")
    )
    jobs = []
    namespace = {
        "Async": SimpleNamespace(
            run=lambda work, done=None, failed=None, **_kwargs:
                jobs.append((work, done, failed)),
        ),
        "idle_slate": SimpleNamespace(arm=lambda _w: None),
        "playback_state": playback_state,
        "castctl": SimpleNamespace(info=mock.Mock(), stop=mock.Mock(return_value=(True, ""))),
        "dlna": SimpleNamespace(stop=mock.Mock()),
        "save_config": mock.Mock(),
        "install_store": SimpleNamespace(record_event=mock.Mock()),
        "reliability_metrics": reliability_metrics,
    }
    exec(compile("class Window:\n" + source, "<stop-stream>", "exec"), namespace)
    window = namespace["Window"]()
    window._closing = False
    window.tracker = SimpleNamespace(value=lambda: None, clear=mock.Mock())
    window.media = None
    window.cfg = {}
    window.busy = False
    window._dlna_cancel = None
    window._preview_path = None
    window._join_slate_showing = lambda _info: False
    window.external = False
    window.device_state = "PLAYING"
    window.session = SimpleNamespace(
        mode="direct", state=SimpleNamespace(mode="direct"),
        stop=mock.Mock(return_value=stop_result),
    )
    window.now_playing = "film.mp4"
    window._finished_handled = False
    window._record_watch = mock.Mock()
    window._refresh_controls = mock.Mock()
    window._sync_encoder_supervision = mock.Mock()   # encoder supervision has its own tests
    window._device = lambda: "TV"
    window._dlna_renderer = lambda _device=None: None
    window._stop_monitor = mock.Mock()
    window._set_levels_hint = mock.Mock()
    window.toast = mock.Mock()
    window._console = mock.Mock()
    window._rebuild_queue = mock.Mock()
    window._poll_device = mock.Mock()
    window.testing = namespace
    window.jobs = jobs
    return window


@requires_gui_modules("cast_discovery.py")
@pytest.mark.parametrize(
    ("stop_result", "expected_toast"),
    [(True, "Stopped"), (False, "Local stream stopped; receiver did not confirm Stop")],
)
def test_stop_ui_reports_actual_receiver_acknowledgement(stop_result, expected_toast):
    window = make_window(stop_result)
    window.stop_stream()
    work, done, _failed = window.jobs.pop()
    result = work()
    done(result)

    assert result is stop_result
    window.toast.assert_called_once_with(expected_toast)


@requires_gui_modules("cast_discovery.py")
def test_late_stop_completion_keeps_replacement_playback_and_resources():
    window = make_window(True)
    stopped_session = window.session
    window.stop_stream()
    work, done, _failed = window.jobs.pop()
    result = work()

    replacement = SimpleNamespace(stop=mock.Mock())
    window._playback_attempt = object()
    window.session = replacement
    window.now_playing = "next-film.mp4"
    window.busy = True
    done(result)

    stopped_session.stop.assert_called_once_with("TV", send_stop=False)
    assert window.session is replacement
    assert window.now_playing == "next-film.mp4"
    assert window.busy is True
    window.tracker.clear.assert_not_called()
    window._stop_monitor.assert_not_called()
    replacement.stop.assert_not_called()
    window.toast.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_late_failed_stop_reports_a_outcome_without_mutating_b():
    window = make_window(False)
    stopped_session = window.session
    window.stop_stream()
    work, done, _failed = window.jobs.pop()
    result = work()

    replacement = SimpleNamespace(stop=mock.Mock())
    window._playback_attempt = object()
    window.session = replacement
    window.now_playing = "next-film.mp4"
    window.busy = True
    done(result)

    stopped_session.stop.assert_called_once_with("TV", send_stop=False)
    window.toast.assert_called_once_with(
        "Stop of previous playback was not confirmed", error=True,
    )
    assert window.session is replacement
    assert window.now_playing == "next-film.mp4"
    assert window.busy is True
    window.tracker.clear.assert_not_called()
    window._stop_monitor.assert_not_called()
    replacement.stop.assert_not_called()


@requires_gui_modules("cast_discovery.py")
def test_late_stop_worker_error_is_reported_without_mutating_b():
    window = make_window(False)
    stopped_session = window.session
    stopped_session.stop.side_effect = RuntimeError("receiver timed out")
    window.stop_stream()
    work, _done, failed = window.jobs.pop()
    with pytest.raises(RuntimeError, match="receiver timed out"):
        work()

    replacement = SimpleNamespace(stop=mock.Mock())
    window._playback_attempt = object()
    window.session = replacement
    window.now_playing = "next-film.mp4"
    window.busy = True
    failed("receiver timed out")

    stopped_session.stop.assert_called_once_with("TV", send_stop=False)
    window.toast.assert_called_once_with(
        "Stop of previous playback failed: receiver timed out", error=True,
    )
    assert window.session is replacement
    assert window.now_playing == "next-film.mp4"
    assert window.busy is True
    window.tracker.clear.assert_not_called()
    window._stop_monitor.assert_not_called()
    replacement.stop.assert_not_called()


@requires_gui_modules("cast_discovery.py")
@pytest.mark.parametrize(("receiver_content_id", "expected_remote_stop"), [
    ("http://smoothcast/movie.mp4", True),
    ("https://other-app/movie.mp4", False),
    ("", False),
])
def test_direct_stop_only_targets_the_confirmed_receiver_media(
    receiver_content_id, expected_remote_stop,
):
    window = make_window(True)
    session = window.session
    session._smoothcast_direct_content_id = "http://smoothcast/movie.mp4"
    session.state.title = "Film"
    window.testing["castctl"].info.return_value = {
        "content_id": receiver_content_id,
        "player_state": "PLAYING",
        "title": "Film",
    }

    window.stop_stream()
    work, _done, _failed = window.jobs.pop()
    work()

    session.stop.assert_called_once_with(
        "TV", send_stop=expected_remote_stop,
    )


@requires_gui_modules("cast_discovery.py")
@pytest.mark.parametrize("mode", ["direct", "transcode"])
@pytest.mark.parametrize("replacement", [False, True])
def test_receiver_update_during_stop_preserves_only_owned_playback(mode, replacement):
    window = make_window(not replacement)
    session = window.session
    owned_url = "http://smoothcast/movie.m3u8"
    session.state = SimpleNamespace(
        mode=mode, title="Film", stream_url=owned_url, direct_content_id=owned_url,
    )
    session._smoothcast_direct_content_id = owned_url
    owned_status = {"content_id": owned_url, "player_state": "PLAYING", "title": "Film"}

    def ownership_probe(*_args, **_kwargs):
        content_id = "https://other-app/movie.mp4" if replacement else owned_url
        window.device_info = {**owned_status, "content_id": content_id}
        window._detect_external()
        return owned_status

    window.testing["castctl"].info.side_effect = ownership_probe
    window.stop_stream()
    work, done, _failed = window.jobs.pop()
    done(work())

    session.stop.assert_called_once_with("TV", send_stop=not replacement)
    assert window.external is replacement
    assert not window.busy
    assert window._stop_context is None


@requires_gui_modules("cast_discovery.py")
def test_stop_external_playback_without_session_is_acknowledged():
    window = make_window(True)
    window.external = True
    window.session = None
    window.stop_stream()

    window.toast.assert_called_once_with(
        "External playback is not controlled by SmoothCast", error=True)
    window._refresh_controls.assert_called_once()
    assert window.jobs == []
