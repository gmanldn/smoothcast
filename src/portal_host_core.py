#!/usr/bin/env python3
"""GTK-free host-side room logic (#2007, #3070 slice 4).

Extracted verbatim from ``cast_portal_host.PortalHostController`` so the headless
owner can run the same library indexer, shutdown plan, guest control and activity
snapshot. ``host`` is duck-typed (the desktop window today, a headless host later);
widget synchronisation, dialogs and toasts stay in the GTK controller, which
delegates here and renders the plain values these functions return.
"""
from __future__ import annotations

from typing import Callable, NamedTuple

import error_log
import latency_stats
import paths
import shutdown_plan
import portal_uploads
from ui_async import Async


def attach_update_runner(host, *, quit_app: Callable[[], None] | None = None) -> None:
    """Give the portal and the front page one shared one-click updater (#711).

    ``quit_app`` defaults to asking the host's application to quit (desktop);
    a headless host passes its own stop callback.
    """
    server = host._portal.server
    if getattr(server, "update_runner", None) is not None:
        return
    from pathlib import Path
    import owner_loop  # the state owner's timers (#2007)
    import portal_update_runner

    def busy() -> bool:
        stream = getattr(host, "stream", None)
        return bool(getattr(host, "session", None) is not None
                    or (stream is not None and stream.get_playing()))

    def default_quit() -> None:
        app = host.get_application()
        if app is not None:
            owner_loop.idle_add(app.quit)

    server.update_runner = host.update_runner = portal_update_runner.build_runner(
        getattr(host, "cfg", {}) or {}, root=Path(__file__).resolve().parents[1],
        busy=busy, quit_app=quit_app or default_quit)


def portal_timing(host) -> tuple[float | None, float]:
    """Position and total runtime for guests; external media uses the receiver's own length."""
    if host.external:
        clock = getattr(host, "_external_display_clock", None)
        if clock is not None:
            return clock.value(), clock.duration
        return getattr(host, "_external_runtime", None) or (None, 0.0)
    return host.tracker.value(), host.tracker.duration or (host.media.duration if host.media else 0.0)


def shutdown_plan_for(host):
    """The one ordered, deadline-bounded shutdown plan for this host (#465)."""
    plan = host.__dict__.get("_shutdown_plan_obj")
    if plan is None:
        plan = shutdown_plan.ShutdownPlan(
            log=lambda msg: error_log.log(msg, code="runtime.shutdown_slow"))
        host._shutdown_plan_obj = plan
    return plan


def finish_shutdown(host) -> None:
    """Record that this exit completed; the next start counts it as clean."""
    plan = shutdown_plan_for(host)
    report = plan.report()
    if not report["within_budget"]:
        error_log.log(f"Shutdown took {report['total_ms']:.0f} ms (budget "
                      f"{report['budget_ms']:.0f} ms); slow steps: {', '.join(report['overruns']) or 'none'}"
                      f"; longest: {report.get('longest') or 'none'}",
                      code="runtime.shutdown_slow")
    shutdown_plan.ShutdownLedger().end(report)
    try:
        latency_stats.record_shutdown(report, paths.ensure_private(paths.cache_dir()))
    except OSError:
        pass          # latency history is best-effort; never block exit


def stop_house_services(host, *, keep_fingerprint: bool = False) -> None:
    """Stop the library indexer and mesh-library threads; safe to call twice.

    A service bounce passes ``keep_fingerprint`` so the process-wide content
    key cache (used when casting and queueing) survives; only application
    exit closes it.
    """
    mesh, host._mesh_library = getattr(host, "_mesh_library", None), None
    indexer, host._library_indexer = getattr(host, "_library_indexer", None), None
    if mesh is not None:
        mesh.stop()
    if indexer is not None:
        indexer.stop(0.3)
    if not keep_fingerprint:
        import fingerprint
        fingerprint.KEYS.close()


def library_handles(host):
    import portal_library_attach
    return portal_library_attach.LibraryHandles(
        getattr(host, "_library_indexer", None), getattr(host, "_mesh_library", None))


def library_busy(host) -> bool:
    return bool(getattr(host, "session", None) and host.busy)


def ensure_library_indexer(host, folders=None) -> None:
    """Start the shared-library indexer once folders exist (#408)."""
    import portal_library_attach
    handles = library_handles(host)
    try:
        portal_library_attach.ensure_indexer(
            host.cfg, getattr(getattr(host, "_portal", None), "server", None), handles, folders,
            busy=lambda: library_busy(host))
    finally:
        host._library_indexer, host._mesh_library = handles.indexer, handles.mesh


def ensure_mesh_library(host, indexer, current) -> None:
    """House-wide search: replicas of peers' shared libraries (#411, #412)."""
    import portal_library_attach
    handles = library_handles(host)
    try:
        portal_library_attach.ensure_mesh(
            current.server, handles, indexer, busy=lambda: library_busy(host))
    finally:
        host._mesh_library = handles.mesh
    # An update restart may have interrupted peer copies: pick them up again (#7903).
    resume = getattr(getattr(host, "_portal_queue_controller", None), "resume_pending_copies", None)
    if resume is not None and handles.mesh is not None:
        try:
            resume()
        except Exception as exc:  # noqa: BLE001 - resuming is best effort, never blocks the mesh attach
            import error_log
            error_log.log(f"resume pending copies failed: {exc!r}")


def revoke_selected_guest(host, selected: int | None) -> str:
    """Eject the guest at roster index ``selected``; returns the outcome for the view.

    ``"no_portal"`` / ``"no_selection"``: nothing done; ``"revoked"``;
    ``"already_left"``. Only the local host may eject an identified guest.
    """
    current = getattr(host, "_portal", None)
    ids = getattr(host, "portal_guest_ids", ())
    if selected is None:
        selected = len(ids)
    if current is None or selected < 0 or selected >= len(ids):
        return "no_selection"
    if current.revoke_guest(ids[selected]):
        return "revoked"
    return "already_left"


def end_guest_access(host) -> str | None:
    """Sign every guest out and rotate the PIN; returns the new PIN, or None when no room runs."""
    current = getattr(host, "_portal", None)
    if current is None:
        return None
    pin = current.end_guest_access()
    host.portal_guest_ids = ()
    return pin


def read_room_lock(server, done, failed=lambda _message=None: None) -> bool:
    """Read the lock policy off the owner thread; ``done(locked)`` gets the value."""
    import portal_room_lock
    return Async.run(lambda: portal_room_lock.is_locked(server), done=done,
                     failed=failed, domain="background")


def toggle_room_lock(server, done, failed) -> bool:
    """Host-only lock/unlock through the shared module, not HTTP (#2887, #2882)."""
    import portal_room_lock
    return Async.run(lambda: portal_room_lock.toggle(server), done=done,
                     failed=failed, domain="background")


class GuestRoster(NamedTuple):
    roster: tuple          # ((id, display name), ...)
    ids: tuple
    online_names: tuple


def guest_roster(participants) -> GuestRoster:
    rows = tuple((person["id"], str(person.get("name") or "Guest"))
                 for person in participants if isinstance(person, dict)
                 and isinstance(person.get("id"), str))
    online = tuple(str(person.get("name") or "Guest")
                   for person in participants if isinstance(person, dict)
                   and isinstance(person.get("id"), str)
                   and person.get("online", True) is True)
    return GuestRoster(rows, tuple(guest_id for guest_id, _ in rows), online)


def roster_selection(ids: tuple, prior: tuple, chosen) -> int | None:
    """Index to select after a roster change; None means nothing selected.

    A departed selected guest must not silently select someone else.
    """
    if chosen in ids:
        return ids.index(chosen)
    return 0 if not prior and ids else None


def collect_activity(portal) -> tuple:
    """Detached snapshot of uploads, room, screens and peers (may block on portal locks)."""
    server = getattr(portal, "server", None)
    uploads = getattr(portal, "uploads", None)
    room = getattr(server, "room", None)
    screens = getattr(server, "screens", None)
    peers = getattr(portal, "peers", None)
    return (uploads.snapshot() if uploads is not None else [],
            room.snapshot() if room is not None else {},
            screens.snapshot() if screens is not None else [],
            peers.snapshot() if peers is not None else [],
            getattr(portal, "peer_discovery_available", False))


class ActivityView(NamedTuple):
    text: str
    participants: list
    peers: list
    screens: list
    available: bool


def activity_view(result) -> ActivityView:
    """Turn a ``collect_activity`` result into the room summary line plus raw rows."""
    activity, room_state, screen_rows, peer_list, available = result
    participants = room_state.get("participants", [])
    names = [person["name"] for person in participants if isinstance(person, dict)
             and isinstance(person.get("name"), str) and person.get("online", True) is True]
    roster = ", ".join(names[:4])
    if len(names) > 4:
        roster += f", +{len(names) - 4} more"
    summary = portal_uploads.format_portal_activity(activity)
    presence = f"In room: {roster}" if roster else "No guests connected"
    ready = [f"{row['name']} ({row['state']})" for row in screen_rows[:3]
             if isinstance(row, dict) and row.get("ready")]
    shown = f" · Screens: {', '.join(ready)}" if ready else ""
    room_name = room_state.get("name", "Your room")
    return ActivityView(f"{room_name} · {presence} · {summary}{shown}",
                        participants, peer_list, screen_rows, available)


def apply_activity_effects(host, view: ActivityView) -> None:
    """Non-widget consequences of a fresh activity snapshot (mesh, updater, recovery)."""
    if getattr(host, "_portal", None) is not None:
        host._portal.server.nodes_provider = lambda: view.peers
        attach_update_runner(host)
    mesh = getattr(host, "_mesh_library", None)
    if mesh is not None:
        Async.run(lambda: mesh.observe_peers(view.peers), domain="background")
    host._reconcile_portal_casts()
