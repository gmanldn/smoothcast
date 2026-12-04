"""lifecycle_core: GTK-free shutdown sequencing, confirm port, stale flush (#3070)."""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lifecycle_core as core
import shutdown_plan

SRC = Path(__file__).resolve().parents[1] / "src"


def make_host(*, mode="transcode", keep=False, starting=False, session=True):
    stopped = threading.Event()
    sess = mock.Mock(mode=mode)
    sess.active.return_value = True
    sess.stop.side_effect = lambda *_: stopped.set()
    host = SimpleNamespace(
        _closing=False, _closing_hold=False, _cast_starting=starting, _dlna_cancel=None,
        cfg={"keep_streaming": keep}, session=sess if session else None, stopped=stopped,
        finished=0, plan=shutdown_plan.ShutdownPlan(),
        _stop_ui_timers=lambda: None, _cancel_queue_prewarm=lambda: None,
        _stop_sc_core=lambda: None, _stop_portal=lambda: None,
        _stop_house_services=lambda: None, _stop_monitor=lambda: None,
        _unload_local_video=lambda: None, _device=lambda: "TV")
    host._shutdown_plan = lambda: host.plan
    host._finish_shutdown = lambda: setattr(host, "finished", host.finished + 1)
    return host


def run(host, confirm, reason="close", **kw):
    ports = core.ShutdownPorts(confirm=confirm, **kw)
    with mock.patch.object(core.app_supervisor, "shutdown"):
        return core.shutdown(host, ports, reason=reason)


def test_headless_close_never_stops_a_live_cast_and_tears_nothing_down():
    asked = []
    host = make_host()
    result = run(host, lambda prompt: asked.append(prompt) or False)
    assert result is True and asked == [core.STOP_LIVE_CAST]
    assert host._shutdown_refused == "live_cast"
    assert host._closing is False and host.finished == 0
    assert host.session is not None
    host.session.stop.assert_not_called()


def test_window_close_still_stops_the_portal_off_the_main_loop():
    """The portal stop (room, mesh goodbye, server) must survive the lifecycle
    refactor: it runs as a threaded, deadline-bounded plan step (#1849)."""
    host = make_host(session=False)
    stopped = []
    host._stop_portal = lambda: stopped.append(threading.current_thread())
    assert run(host, core.allow_confirm) is False
    assert len(stopped) == 1 and stopped[0] is not threading.main_thread()
    assert host.finished == 1


def test_confirmed_close_stops_session_once():
    host = make_host()
    session = host.session
    assert run(host, core.allow_confirm) is False
    assert host.stopped.wait(2) and host.session is None and host.finished == 1
    session.stop.assert_called_once_with("TV")


def test_keep_streaming_and_bounce_keep_cast_without_asking():
    asked = []
    host = make_host(keep=True)
    assert run(host, lambda p: asked.append(p) or False) is False
    assert not asked and host.session is not None and host.finished == 1
    host = make_host()
    run(host, lambda p: asked.append(p) or False, bounce_pending=lambda: True, bounce_granted=lambda: True)
    assert not asked and host.session is not None


def test_shutdown_detaches_retained_encoder_before_supervisor_shutdown():
    host = make_host(keep=True)
    events = []
    with mock.patch.object(
            core.app_supervisor, "release", side_effect=lambda *_: events.append("release")), \
            mock.patch.object(
                core.app_supervisor, "shutdown", side_effect=lambda *_: events.append("shutdown")):
        assert core.shutdown(host, core.ShutdownPorts(confirm=core.deny_confirm)) is False
    assert events == ["release", "shutdown"]

    host = make_host(keep=True)
    events = []
    with mock.patch.object(
            core.app_supervisor, "release", side_effect=lambda *_: events.append("release")), \
            mock.patch.object(
                core.app_supervisor, "shutdown", side_effect=lambda *_: events.append("shutdown")):
        assert core.shutdown(
            host, core.ShutdownPorts(confirm=core.deny_confirm), reason="signal",
        ) is False
    assert events == ["shutdown"]

    host = make_host()
    events = []
    with mock.patch.object(
            core.app_supervisor, "release", side_effect=lambda *_: events.append("release")), \
            mock.patch.object(
                core.app_supervisor, "shutdown", side_effect=lambda *_: events.append("shutdown")):
        assert core.shutdown(
            host,
            core.ShutdownPorts(confirm=core.deny_confirm, bounce_pending=lambda: True),
        ) is False
    assert events == ["release", "shutdown"]


def test_dlna_cannot_survive_exit_so_headless_refuses_even_with_keep_streaming():
    host = make_host(mode="dlna", keep=True)
    assert run(host, core.deny_confirm) is True
    assert host._shutdown_refused == "live_cast" and host.session is not None


def test_no_session_closes_without_prompt():
    host = make_host(session=False)
    assert run(host, core.deny_confirm) is False and host.finished == 1


def test_close_saves_then_flushes_the_debounced_config_writer():
    host = make_host(session=False)
    calls = []
    assert run(host, core.deny_confirm, save_config=lambda cfg: calls.append(("save", cfg)),
               flush_config=lambda: calls.append("flush")) is False
    assert calls == [("save", host.cfg), "flush"]


def test_cast_starting_defers_close_via_view_hook():
    host = make_host(session=False, starting=True, keep=True)
    view = mock.Mock()
    ports = core.ShutdownPorts(confirm=core.deny_confirm)
    with mock.patch.object(core.app_supervisor, "shutdown"):
        assert core.shutdown(host, ports, core.ShutdownView(hold_for_cast_start=view)) is True
    view.assert_called_once_with()
    assert host.finished == 0


def test_headless_close_while_cast_starting_refuses_before_any_teardown():
    host = make_host(session=False, starting=True)
    torn = []
    host._stop_ui_timers = lambda: torn.append("ui")
    host._stop_portal = lambda: torn.append("portal")
    assert run(host, core.deny_confirm) is True
    assert host._shutdown_refused == "live_cast" and torn == [] and host._closing is False
    assert host.finished == 0


def test_two_pass_close_starting_then_live_never_stops_without_consent():
    host = make_host(session=False, starting=True, keep=True)   # keep: no consent needed to start
    assert run(host, core.deny_confirm) is True and host._closing is True
    live = mock.Mock(mode="transcode")
    live.active.return_value = True
    host.session, host._cast_starting, host.cfg["keep_streaming"] = live, False, False
    assert run(host, core.deny_confirm) is True            # now would stop a live cast: refused
    live.stop.assert_not_called()
    assert host.session is live and host.finished == 0


def test_bounce_pending_but_not_granted_does_not_stop_live_cast():
    host = make_host()
    session = host.session
    assert run(host, core.deny_confirm, bounce_pending=lambda: True,
               bounce_granted=lambda: False) is False
    session.stop.assert_not_called()
    assert host.session is session and host._shutdown_refused == "live_cast"


def test_every_cast_lifecycle_action_has_a_headless_answer():
    import inspect

    import cast_lifecycle_actions  # GTK is lazy there: importing builds no dialog
    import local_api
    import portal
    actions = {name for _, cls in inspect.getmembers(cast_lifecycle_actions, inspect.isclass)
               if cls.__module__ == cast_lifecycle_actions.__name__
               for name, member in vars(cls).items()
               if name.startswith("action_") and callable(member)}
    assert actions, "no lifecycle actions found: the module's actions moved"
    assert actions <= set(core.HEADLESS_PROMPTS), actions - set(core.HEADLESS_PROMPTS)
    page = portal._page().decode("utf-8")  # the room page browsers are served
    for name, entry in core.HEADLESS_PROMPTS.items():
        assert entry["kind"] in ("web", "auto")
        if entry["kind"] == "web":
            assert entry["ref"] in local_api.COMMANDS or f'id="{entry["ref"]}"' in page, name
        else:
            assert entry["choice"] and "signoff" in entry, name


def test_flush_stale_state_resets_engine_fields():
    monitor = mock.Mock()
    host = SimpleNamespace(
        monitor=monitor, session=1, media=1, device_info=1, now_playing=1, selected_index=3,
        external=True, busy=True, _dlna_cancel=1, poll_busy=True, scan_busy=True, _scan_again=True,
        queue=[1], queue_durations={1: 2}, _preview_generation=4, _preview_path="p",
        _preview_position=2.0, _preview_pending=1, tracker=mock.Mock(), _finished_handled=True,
        _last_state="PLAYING", _volume_job=1, _volume_target=1, _volume_user_ts=1.0,
        _syncing=True, _subs_cache=("x", 1), _hover_time=1)
    core.flush_stale_state(host)
    monitor.stop.assert_called_once_with()
    assert host.monitor is None and host.session is None and host.queue == []
    assert host._preview_generation == 5 and host._last_state == "IDLE"
    host.tracker.clear.assert_called_once_with()


def test_imports_without_gi():
    code = ("import sys; sys.modules['gi']=None; sys.path.insert(0, %r); import lifecycle_core" % str(SRC))
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0


def test_signal_shutdown_cleanly_stops_live_cast_without_asking():
    for keep in (False, True):
        asked = []
        host = make_host(keep=keep)
        session = host.session
        assert run(host, lambda p: asked.append(p) or False, reason="signal") is False
        assert not asked and host.stopped.wait(2)
        session.stop.assert_called_once_with("TV")
        assert host.session is None and host.finished == 1


def test_signal_shutdown_honours_granted_bounce_handoff():
    host = make_host()
    session = host.session
    run(host, core.deny_confirm, reason="signal", bounce_granted=lambda: True)
    session.stop.assert_not_called()
    assert host.finished == 1


def test_user_close_after_failed_handoff_grant_never_silently_stops():
    host = make_host()
    session = host.session
    run(host, core.deny_confirm, bounce_pending=lambda: True, bounce_granted=lambda: False)
    session.stop.assert_not_called()
    assert host.session is session
