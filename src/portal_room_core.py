#!/usr/bin/env python3
"""GTK-free room status, link/QR and service-bounce logic (#2007, #3070 slice 4).

Extracted from ``cast_portal_room.PortalRoomController`` so a headless host can
publish the same room status and join link. ``host`` is duck-typed (the desktop
window today). The QR image itself is served by the portal at ``/join-qr.png``
(``portal_screens_http``); ``qr_png_or_none`` is the one shared renderer, and the
GTK controller only turns its bytes into a texture.
"""
from __future__ import annotations

import paths

from portal_errors import PortalRequestError
import portal_commands
import portal_host_ops
import portal_join
from settings import PlaybackSettings, RoomSettings
from ui_async import Async


def default_save(cfg: dict) -> None:
    import config_persistence

    config_persistence.save_config(cfg)


def join_link(current) -> str:
    """The room join URL a QR code or copy button should carry (never a PIN)."""
    joiner = getattr(current, "join_url", None)
    return joiner() if callable(joiner) else current.url


def qr_png_or_none(url: str) -> bytes | None:
    """PNG bytes for ``url``, or None when no QR can be made (missing segno, bad URL)."""
    try:
        return portal_join.qr_png(url)
    except (ImportError, ValueError):
        return None


def reload_house_services(host) -> None:
    """Restart the room, mesh, library indexer and heartbeat in place.

    A relaunch of ``sc.py`` while SmoothCast runs reaches here so a changed
    checkout or settings take effect without a full restart. Playback
    ownership is untouched: the active cast, session and tracker keep
    running while the room and its helpers come back on the current LAN.
    """
    if host._closing:
        return
    current = getattr(host, "_portal", None)
    # Keep the printed PIN valid across the bounce; guests still rejoin the
    # restarted room and re-authenticate with the same code.
    host._portal_reuse_pin = current.pin if current is not None else None
    host._stop_portal()          # room, mesh and heartbeat
    # Keep the process-wide content key cache: only application exit closes it.
    host._stop_house_services(keep_fingerprint=True)  # library indexer, mesh-library
    host._refresh_portal()       # rebuild everything on the current LAN


def activity_period_ms(mapped: bool) -> int:
    """Room refresh period: once per second when visible, relaxed when not."""
    return 1000 if mapped else 15000


def apply_music_autogain(host, value: bool, *, save=default_save) -> str:
    return portal_host_ops.set_music_autogain(host.cfg, value, save=save)


def apply_command(host, envelope: portal_commands.MutationEnvelope):
    """Reject stale commands before owner dispatch, then run one mutation."""
    portal_commands.precheck(host, getattr(host, "_portal_fence", None), envelope)
    try:
        return host._portal_dispatch("command", {"envelope": envelope})
    except PortalRequestError as exc:
        raise portal_commands.CommandError(exc.status, exc.message) from exc


def rename_room(host, value: object, *, save=default_save) -> None:
    """Rename the existing room without restarting its services."""

    def changed() -> None:
        host._publish_portal_status()
        host.toast("Room name updated")

    portal_host_ops.rename_room(host.cfg, value, save=save, changed=changed)


def publish_status(host) -> None:
    """Publish owner-held status for HTTP threads without dispatch waits."""
    snapshot = getattr(host, "_portal_status", None)
    if snapshot is None or host._closing:
        return
    current = getattr(host, "_portal", None)
    room = getattr(getattr(current, "server", None), "room", None)
    if room is not None:
        room.set_name(RoomSettings.from_config(host.cfg).name)
    try:
        state = host._portal_handle("status", {})
    except Exception as exc:  # noqa: BLE001 - a failed status publish is logged to the console
        console = getattr(host, "_console", None)
        if console is not None:
            console(f"Could not publish room status: {exc}")
        return
    if isinstance(state, dict):
        import stream_health

        # Cross-process telemetry is advisory; disk I/O must not delay
        # the status/seek tick or incoming web control commands.
        reader = getattr(host, "_portal_health_reader", None)
        if reader is None:
            reader = host._portal_health_reader = stream_health.SnapshotReader()
        measured = reader.get(paths.cache_dir, Async.run)
        if measured is not None:
            state["stream_health"] = measured
        chapters = getattr(getattr(host, "media", None), "chapters", ()) or ()
        if chapters and not host.external:
            # Same chapters the desktop menu shows, so the web room can jump to them (#39).
            state["chapters"] = [{"start": round(float(c.start), 2), "title": str(c.title)[:80]}
                                 for c in chapters[:128]]
            import skip_segments

            marks = skip_segments.for_playback(chapters, getattr(host.media, "duration", 0))
            if marks:
                # Chapter-named intro/recap the room may skip with one press (#9330).
                state["skip_marks"] = marks
                state["skip_auto"] = PlaybackSettings.from_config(host.cfg).skip_intro_auto
        if host.external:
            from playback_state import external_details, external_media_labels, external_runtime
            from castctl import fmt_time

            state["title"], state["media_size"] = external_media_labels(host.device_info)
            label = getattr(host, "_external_duration_label", None)
            state["media_details"] = external_details(host.device_info, length_label=label)
            runtime = external_runtime(host.device_info)
            if label is not None:
                state["length_label"] = label
            elif runtime is not None:
                state["length_label"] = fmt_time(runtime[1])
            elif str((host.device_info or {}).get("stream_type") or "").upper() == "LIVE":
                state["length_label"] = "Live"
            else:
                state["length_label"] = "Length unknown"
        server = getattr(current, "server", None)
        if server is not None:
            import growing_http
            import portal_cover
            import portal_preview

            portal_cover.publish_room_cover(
                server, host, state, submit=Async.run, embedded=_embedded_art)
            portal_preview.publish_room_source(
                server, host, state, submit=Async.run,
                is_arriving=growing_http.is_arriving)
        snapshot.publish(state)


def _embedded_art(path) -> bytes:
    import screenshot

    return screenshot.cover_art(path)


def upload_target(host) -> dict:
    """Read owner-held selection/status only; never perform network I/O here."""
    receiver = host._device()
    return portal_host_ops.upload_target(
        host.cfg, receiver=receiver, host=host._device_host(receiver), state=host.device_state,
        has_info=bool(host.device_info), active=bool(host.session is not None or host.external or host.busy))
