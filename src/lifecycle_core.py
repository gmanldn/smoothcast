#!/usr/bin/env python3
"""GTK-free lifecycle core: shutdown sequencing and stale-state flush (#2007, #3070).

Extracted from ``cast_lifecycle`` so the headless owner can reuse the exact same
ordered, deadline-bounded exit. The host object is duck-typed (the desktop
window today, a headless host later); everything view-related goes through
``ShutdownView`` and every side effect or decision goes through ``ShutdownPorts``.

Safety rule: closing must never stop a live cast unless the ``confirm`` port
agrees. The desktop adapter confirms (its long-standing behaviour is unchanged);
the headless default never confirms, so a live cast is left running and the
shutdown is refused with an explicit reason instead of silently dropping it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Optional

import app_supervisor
import error_log
import paths
import restart_intent
import task_runtime

STOP_LIVE_CAST = "stop_live_cast"

# Every prompt/dialog of cast_lifecycle_actions and what a headless owner does.
# kind "web": a verified equivalent exists (``ref`` names a local_api command or
# the portal page element). kind "auto": no prompt, fixed choice, ``signoff`` True
# means the owner must approve the choice (nothing equivalent exists yet).
HEADLESS_PROMPTS: dict[str, dict] = {
    "action_open": {"kind": "web", "equivalent": "local_api play", "ref": "play"},
    "action_add_files": {"kind": "web", "equivalent": "local_api queue.add", "ref": "queue.add"},
    "action_stop": {"kind": "web", "equivalent": "local_api stop", "ref": "stop"},
    "action_shortcuts": {"kind": "web", "equivalent": "portal page dialog#shortcutsHelp",
                         "ref": "shortcutsHelp"},
    "action_custom_speed": {"kind": "auto", "signoff": False,  # owner-approved
                            "choice": "no speed dialog; keep the configured playback speed (no web speed control exists yet)"},
    "action_about": {"kind": "auto", "signoff": False,  # owner-approved
                     "choice": "no about dialog; version is reported by `smoothcast --version` and diagnostics"},
    "close_with_live_cast": {"kind": "auto", "signoff": False,
                             "choice": "user close never stops a live cast without consent (refused: live_cast); reason=signal (SIGTERM) cleanly stops it"},
    "close_while_cast_starting": {"kind": "auto", "signoff": False,
                                  "choice": "ask before teardown if the cast could be stopped; else wait for the attempt, then close"},
}


@dataclass
class ShutdownView:
    """Window-only behaviour. The default is the headless no-op view."""
    hold_for_cast_start: Callable[[], None] = lambda: None
    save_window_state: Callable[[], None] = lambda: None


@dataclass
class ShutdownPorts:
    confirm: Callable[[str], bool]
    save_config: Callable[[dict], object] = lambda _cfg: None
    flush_config: Callable[[], object] = lambda: None
    finish_metrics: Callable[[object], None] = lambda _host: None
    record_activity: Callable[[], None] = lambda: None
    bounce_granted: Callable[[], bool] = field(default=lambda: False)
    bounce_pending: Callable[[], bool] = field(default=lambda: False)


def deny_confirm(_prompt: str) -> bool:
    """Headless default: never agree to stop a live cast."""
    return False


def allow_confirm(_prompt: str) -> bool:
    """Desktop adapter: closing the window already means 'stop' (unchanged behaviour)."""
    return True


def default_bounce_granted() -> bool:
    try:
        return bool(restart_intent.grant(paths.cache_dir(), os.getpid()))
    except Exception:  # noqa: BLE001 - unreadable intent means a normal stop
        return False


def default_bounce_pending() -> bool:
    try:
        return bool(restart_intent.pending(paths.cache_dir(), os.getpid()))
    except Exception:  # noqa: BLE001
        return False


def session_is_live(session) -> bool:
    if session is None:
        return False
    try:
        return bool(session.active())
    except Exception:  # noqa: BLE001 - a session without a status is treated as live
        return True


def wants_session_stop(session, keep_streaming: bool, bounced: Callable[[], bool]) -> bool:
    """True when closing must stop ``session`` (DLNA always; others unless kept/bounced)."""
    if session is None:
        return False
    if session.mode == "dlna":
        return True
    if keep_streaming:
        return False
    return not (session.mode in ("direct", "transcode") and bounced())


def shutdown(host, ports: ShutdownPorts, view: Optional[ShutdownView] = None, *,
             reason: str = "close") -> bool:
    """Run the ordered exit. Returns True when the close must be held (cast starting).

    Returns False when finished. If a live cast would be stopped and ``confirm``
    refuses, nothing is torn down and ``host._shutdown_refused`` names why.
    """
    view = view or ShutdownView()
    signalled = reason == "signal"   # OS shutdown: clean stop, no consent (owner ruling)
    if signalled:
        host._stop_consent = True
    session = host.session
    bounce_pending = bool(ports.bounce_pending()) if not signalled else False
    stops_if_live = session is not None and (session.mode == "dlna" or not (
        host.cfg["keep_streaming"]
        or (session.mode in ("direct", "transcode") and bounce_pending)))
    # A cast still starting may turn live before the stop decision is made, so
    # consent is gathered before ANY teardown (a refusal leaves the host intact).
    could_stop = (session_is_live(session) and stops_if_live) or (
        host._cast_starting and session is None
        and not (host.cfg["keep_streaming"] or bounce_pending))
    consent = bool(getattr(host, "_stop_consent", False))
    if could_stop and not consent:
        consent = bool(ports.confirm(STOP_LIVE_CAST))
        if not consent:
            host._shutdown_refused = "live_cast"
            return True
        host._stop_consent = True
    host._closing = True
    plan = host._shutdown_plan()            # ordered steps, per-step deadlines, 1 s budget (#465)
    plan.run("ui_timers", host._stop_ui_timers)
    plan.run("metrics", lambda: ports.finish_metrics(host))
    plan.run("background_work", lambda: (
        getattr(host, "_cancel_music_import", lambda: None)(), host._cancel_queue_prewarm()))
    plan.run("join_slate", getattr(host, "_join_slate_clear_now", bool), deadline=0.4, threaded=True)
    plan.run("sc_core", host._stop_sc_core, deadline=0.4, threaded=True)
    # The portal stop blocks on the mesh goodbye and a 3 s bounded server stop.
    # Run it off the main loop: a non-threaded step cannot be preempted by its
    # deadline and would wedge the loop (#1849).
    plan.run("portal", host._stop_portal, deadline=1.5, threaded=True)
    plan.run("house_services", host._stop_house_services, deadline=0.4, threaded=True)
    # A retained HLS session outlives this UI process. Detach its encoder
    # before the app supervisor shuts down, or closing the window would cut
    # off playback that keep_streaming / a pending update bounce preserves.
    preserve_encoder = (
        session is not None and session.mode == "transcode"
        and not signalled and (bool(host.cfg["keep_streaming"]) or bounce_pending)
    )
    if preserve_encoder:
        app_supervisor.release(host, "encoder")
    plan.run("supervisor", lambda: app_supervisor.shutdown(host), deadline=0.5, threaded=True)

    def receiver_watch() -> None:
        watch = getattr(host, "_cast_status_watch", None)
        if watch is not None:
            watch.close()
        if host._dlna_cancel is not None:
            host._dlna_cancel.set()
    plan.run("receiver_watch", receiver_watch)
    if host._cast_starting:
        # Keep the main loop alive until the cast worker reports back.
        if not host._closing_hold:
            view.hold_for_cast_start()
        return True
    plan.run("media", lambda: (host._stop_monitor(), host._unload_local_video()))

    def save_settings() -> None:
        view.save_window_state()
        ports.save_config(host.cfg)
        ports.flush_config()
    plan.run("settings", save_settings)
    # DLNA's local HTTP server is process-owned; unlike Chromecast's HLS
    # keep-streaming path it cannot survive closing this application.
    session = host.session
    stop = wants_session_stop(
        session, False if signalled else bool(host.cfg["keep_streaming"]), ports.bounce_granted)
    if stop and session_is_live(session) and not getattr(host, "_stop_consent", False):
        # Policy says stop but nobody agreed (e.g. a bounce grant that did not
        # materialise): never stop a live cast without consent.
        if ports.confirm(STOP_LIVE_CAST):
            host._stop_consent = True
        else:
            stop = False
            host._shutdown_refused = "live_cast"
    if stop:
        stale, host.session = session, None
        device = host._device()
        runtime = task_runtime.shared()
        runtime.spawn_daemon(
            "cast-session-stop", runtime.scope(),
            lambda _scope: stale.stop(device),
            thread_name="smoothcast-cast-session-stop", daemon=False,
            run_after_cancel=True)
    plan.run("activity", ports.record_activity)
    host._finish_shutdown()
    return False


def flush_stale_state(host) -> None:
    """Clear leftover engine state from a previous run (view reset stays with the view)."""
    if host.monitor is not None:
        try:
            host.monitor.stop()
        except Exception:  # noqa: BLE001 - best-effort monitor stop
            error_log.log("Stale receiver monitor did not stop cleanly", exc_info=True,
                          code="cast.backend_cleanup_failed")
        host.monitor = None
    host.session = None
    host.media = None
    host.device_info = None
    host.now_playing = None
    host.selected_index = None
    host.external = False
    host.busy = False
    host._dlna_cancel = None
    host.poll_busy = False
    host.scan_busy = False
    host._scan_again = False
    host.queue = []
    host.queue_durations = {}
    host._preview_generation += 1
    host._preview_path = None
    host._preview_position = 0.0
    host._preview_pending = None
    host.tracker.clear()
    host._finished_handled = False
    host._last_state = "IDLE"
    host._volume_job = None
    host._volume_target = None
    host._volume_user_ts = 0.0
    host._syncing = False
    host._subs_cache = ("", None)
    host._hover_time = None
