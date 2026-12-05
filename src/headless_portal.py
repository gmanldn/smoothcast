"""GTK-free web-portal host for the windowless core (#2007 step 3, #1232).

``HeadlessPortalHost`` is the state ``portal_dispatch`` and the queue mixin
expect of a window (``queue``, ``cfg``, ``_portal_handle``, a published
status), backed by ``HeadlessOwner``'s ``RoomService`` so the local socket and
the browser see one queue. Writes run on an injected single owner scheduler
(never GLib). ``serve`` binds the real ``portal`` HTTP server to a loopback or
private-LAN address from the harness env contract (``SMOOTHCAST_PORTAL_*``).
"""
from __future__ import annotations

import ipaddress
import math
import os
import secrets
import sys
import threading
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING

import error_log
import guest_messages
import headless_portal_room
import portal
import portal_cast_upload
import portal_commands
import portal_cover
import portal_preview
import portal_dispatch
import portal_host_ops
import lan_sweep
import portal_host_receivers
import portal_status
import portal_uploads
from cast_portal_queue import PortalQueueController, PortalQueueMixin, playing_queue_id, up_next_title
import config_defaults
import settings
import paths
from config_persistence import configure, flush_config, load_config, save_config
import headless_discovery
import headless_external
import state_labels
import task_runtime
from web_scrub_preview import Source
from headless_owner import HeadlessOwner
from portal_errors import PortalRequestError

TRANSPORT_OPERATIONS = frozenset({"play_pause", "stop", "seek", "volume", "mute"})
NO_RECEIVER_REASON = "No receiver is attached to SmoothCast yet. Ask the host to select a TV or speaker."


class HeadlessPortalHost(PortalQueueMixin):
    """The portal-facing state of a windowless owner (attribute contract of ``MainWindow``)."""

    if TYPE_CHECKING:  # bound at runtime by PortalQueueMixin's delegating methods
        _portal_queue_status: Callable[[], list[dict]]
        _portal_observe_queue: Callable[[], int]
        _portal_queue_action: Callable[[str, dict], object]

    busy = False
    selected_index = None
    _upload_contributor: str | None = None  # the guest behind the cast-now upload (#3507)
    _entry_name: object | None = None  # the house entry name, set by HostedPortal (room_presence)

    def __init__(self, owner: HeadlessOwner, *, cfg: dict | None = None,
                 save: Callable[[dict], object] = save_config,
                 scan_source: headless_discovery.ScanSource | None = None,
                 port_factory: headless_discovery.PortFactory | None = None,
                 observer_factory: Callable[[str, object], object] | None = None) -> None:
        self.owner = owner
        if cfg is None:  # production: the same profile file the desktop window uses
            configure(paths.config_dir() / "config.json", config_defaults.DEFAULTS,
                      lambda message: print(message, file=sys.stderr))
            cfg = load_config()
        self.cfg = cfg
        self._save = save
        self._room_service = owner.room
        self._closing = False
        self._portal: object | None = None
        self._preview_scope = None
        self.queue_durations: dict = {}
        self.on_queue_change: Callable[[], object] = lambda: None  # the daemon saves its checkpoint
        self.on_queue_delivery: Callable[[str], bool] | None = None
        self.queue_delivery_authorised = True  # production profile binding may deny ownership
        self._portal_status = portal_status.PublishedStatus()
        self.fence = portal_commands.CommandFence(generation=lambda: (self.now_playing,))
        self._lock = threading.RLock()
        # No scan source (tests, embedders) means no discovery: never the real LAN by default.
        self.receivers = headless_discovery.ReceiverDirectory(
            owner, cfg, save, scan_source=scan_source, port_factory=port_factory,
            on_change=self._publish_portal_status)
        # Another app's cast on the bound receiver (#3920): the owner's model, configured
        # with this room's settings and duration providers, fed by one observation loop.
        model = owner.external
        model.cfg = lambda: self.cfg
        model.provider = lambda: getattr(getattr(self._portal, "server", None),
                                         "link_readiness_provider", None)
        model.indexer = lambda: getattr(self, "_library_indexer", None)
        model.on_change = self._publish_portal_status
        # With no receiver selected, every discovered receiver is observed passively.
        self.external_watch = headless_external.ExternalWatch(
            model, owner.bound_port, owner.own_playback, self._publish_portal_status,
            discovered=self.receivers.discovered, observer=observer_factory or self._observer_port)
        owner.external_poke = self.external_watch.poke
        owner.external_port = self.external_watch.port_for

    # -- the window attribute contract portal_host_receivers.apply expects ----------
    devices: list = []
    session = None

    @property
    def external(self) -> str | None:
        """Truthy while a cast runs, so Add receiver refuses to switch under it."""
        return self.now_playing

    def scan_devices(self) -> None:
        self.receivers.refresh()

    def _scan_done(self, _devices) -> None:
        self._publish_portal_status()

    def _poll_device(self) -> None:
        self.receivers.sync_manual_target()

    media = None  # no desktop selection: "Check this film" answers "Select a film first."

    def _device(self) -> str:
        return settings.TargetSettings.from_config(self.cfg).device

    def _dlna_renderer(self, _device: str | None = None) -> None:
        return None  # DLNA rows are listed but not selectable yet

    def _device_host(self, _device: str) -> str:
        return str(self.owner.receiver_view()["host"] or "")

    # -- queue, backed by the shared RoomService ----------------------------
    @property
    def queue(self) -> list[str]:
        return [row["item"] for row in self.owner.room.snapshot()["queue"]["items"]]

    def _queue_command(self, kind: str, **fields) -> bool:
        ok = bool(self.owner.room.command(
            {"kind": kind, "key": secrets.token_hex(8), **fields})["ok"])
        if ok:
            self.on_queue_change()
        return ok

    def _rebuild_queue(self) -> None:
        self._publish_portal_status()

    def _enqueue(self, paths: list[str]) -> None:
        for path in paths:
            self._queue_command("add", item=path)
        self._publish_portal_status()

    def _remove_queue(self, index: int, expected_revision: int | None = None) -> bool:
        items = self.queue
        if not 0 <= index < len(items):
            return False
        extra = {} if expected_revision is None else {"base_revision": expected_revision}
        return self._queue_command("remove", item=items[index], **extra)

    def clear_queue(self, expected_revision: int | None = None) -> bool:
        extra = {} if expected_revision is None else {"base_revision": expected_revision}
        return self._queue_command("clear", **extra)

    # -- playback: through the receiver owner; refused while none is attached ---
    @property
    def now_playing(self) -> str | None:
        state = self.owner.room.snapshot()["playback"]
        return state["item"] if state["owner"] == "core" and state["status"] != "idle" else None

    def _cast_path(self, path, start: float) -> str | None:
        reply = self.owner.handle("play", {"media": str(path), "start": start})
        self._publish_portal_status()
        if reply.get("accepted"):
            return None
        return NO_RECEIVER_REASON if reply.get("reason") == "no_receiver_owner" else (
            "The receiver did not accept this media. Check the TV and try again.")

    def _step(self, offset: int) -> None:
        queue, current = self.queue, self.now_playing
        if current not in queue:
            raise PortalRequestError(409, "There is no item in that direction")
        index = queue.index(current) + offset
        if not 0 <= index < len(queue):
            raise PortalRequestError(409, "There is no item in that direction")
        reason = self._cast_path(queue[index], 0.0)
        if reason is not None:
            raise PortalRequestError(409, reason)

    def on_next(self) -> None:
        self._step(1)

    def on_prev(self) -> None:
        self._step(-1)

    # -- status ---------------------------------------------------------------
    def status(self) -> dict:
        room = self.owner.room.snapshot()["playback"]
        active = room["owner"] == "core" and room["status"] != "idle"
        duration = self.owner.playback_duration(room["item"]) if active else 0.0
        queue = self._portal_queue_status()
        item = room["item"]
        name = getattr(self, "_portal_queue_display_names", {}).get(item)
        loaded = self.owner.preview_media(item) if active else None
        title = up_next_title(item, loaded[1] if loaded else None, name) if item else ""
        display = self.owner.playback_display(item) if active else None
        position, rate, observed = display if display is not None else (room["position"], 1.0, None)
        session_id, revision, _owner = self.fence.snapshot()
        receiver = self.owner.snapshot()["receiver"] or ""
        # The room reads "playing" the moment a play is accepted, but the TV has nothing yet:
        # say so until the LOAD settles instead of showing "Playing" (never fake readiness).
        starting = active and room["status"] == "playing" and self.owner.loading()
        playing_state = "BUFFERING" if starting else room["status"].upper()
        if not starting and active and observed in {"PLAYING", "PAUSED", "BUFFERING"}:
            playing_state = observed
        doc = {"session_id": session_id, "revision": revision,
                # Now Playing names it as Media and Up Next do, like the desktop's display_title (#3568).
                "title": title,
                "state": playing_state,
                "state_label": (f"Starting on {receiver}…" if receiver else "Starting…")
                if starting else playing_state.title(), "active": active,
                "receiver": receiver,
                **self.owner.receiver_audio(),
                "busy": False, "last_error": self.owner.last_error,
                "cast_recovery": self.owner.recovery_offer(closing=self._closing),
                "position": position, "rate": rate, "duration": duration, "can_seek": duration > 0,
                "can_play_pause": active, "queue": queue, "queue_total": len(queue),
                "queue_revision": self._portal_observe_queue(), **self.receivers.view(),
                "queue_playing_id": playing_queue_id(self.queue, room["item"]) if active else None,
                "external": None}
        external = self._external_status(active)
        if external is not None:
            # Another app plays on our receiver (#3920): show it, never as our session
            # (``active`` stays False so uploads, the fence and recovery keep off it).
            doc.update(state="EXTERNAL", state_label=state_labels.present("EXTERNAL").label,
                       title=external["title"] or "", position=external["position"] or 0.0,
                       duration=external["duration"] or 0.0, can_seek=external["can_seek"],
                       can_play_pause=external["can_pause"], external=external)
            if self.owner.bound_port() is None:  # a discovered receiver: its own volume
                doc.update(volume=external["volume"], muted=self.owner.external.muted())
        self._publish_preview(doc, room["item"] if active else None)
        return doc

    def _preview_submit(self, work, lane="media") -> None:
        runtime = task_runtime.shared()
        if self._preview_scope is None:
            self._preview_scope = runtime.scope()
        if runtime.submit(lane, self._preview_scope, lambda _scope: work()) is None:
            raise RuntimeError("preview worker unavailable")

    def _cover_submit(self, work) -> None:
        try:
            self._preview_submit(work, "disk")
        except RuntimeError:
            pass  # placeholder remains; optional artwork must not break status

    def _publish_preview(self, doc: dict, item: str | None) -> None:
        """Wire the existing opaque-token bridges to the actual headless LOAD."""
        server = getattr(self._portal, "server", None)
        if server is None:
            return
        published = self.owner.preview_media(item) if item and not self._closing else None
        source = cover = None
        if published is not None:
            generation, info = published
            from video_settings import VideoSettings
            name = getattr(self, "_portal_queue_display_names", {}).get(item)
            title, year = portal_cover.parse_title(name or info.path.name)
            cover = portal_cover.Cover(info.path, title, year, info.is_audio_only,
                                      VideoSettings.from_config(self.cfg).show_cover_art)
            duration = doc["duration"]
            if (info.has_video and type(duration) in (int, float) and math.isfinite(duration)
                    and duration > 0 and type(info.video_stream_index) is int
                    and info.video_stream_index >= 0):
                source = Source(generation, info.path, duration, info.video_stream_index)
        external = doc.get("external")
        provider = getattr(server, "link_readiness_provider", None)
        if cover is None and isinstance(external, dict) and not self._closing and provider is not None:
            url = portal_cover.canonical_external_art(external.get("artwork"))
            policy = "external_duration_lookup" if url and url.startswith("https://i.ytimg.com/") else "external_title_duration_lookup"
            if url and self.cfg.get(policy, config_defaults.DEFAULTS[policy]) is True:
                cover = portal_cover.ExternalCover(url, external.get("title") or "External stream",
                                                  None, external.get("receiver") or "")
        preview = getattr(server, "preview_bridge", None)
        art = getattr(server, "cover_bridge", None)
        if preview is not None:
            doc["preview_id"] = preview.publish(source, allow_decode=bool(
                doc["can_seek"] and not doc["busy"] and doc["state"] in {"PLAYING", "PAUSED"}))
            doc["can_preview"] = doc["preview_id"] is not None
        if art is not None:
            if isinstance(cover, portal_cover.ExternalCover):
                doc["cover_id"] = art.publish(
                    cover, start=lambda work: self._preview_submit(work, "network"),
                    retry_after=60.0,
                    resolve=lambda c, cancelled: portal_cover.fetch_external(
                        c, provider, lambda: self._closing or cancelled()))
            else:
                doc["cover_id"] = art.publish(cover)
            doc["cover_title"] = cover.title if cover else None
            doc["cover_year"] = cover.year if cover else None

    def _external_status(self, active: bool) -> dict | None:
        """The bound receiver's external media, or with none bound, a discovered one's."""
        if active or self.owner.loading():
            return None
        port = self.owner.bound_port()
        if port is not None and not self.owner.external.active(getattr(port, "name", None)):
            return None
        return self.owner.external.snapshot()

    def _observer_port(self, kind: str, device: object) -> object:
        """A passive observer for a discovered receiver (never launches an app or STOPs)."""
        if kind == "cast":
            import cast_receiver_port
            return cast_receiver_port.CastReceiverPort(
                headless_discovery.cast_address(device.host, device.port), cfg=self.cfg)
        import dlna_receiver_port
        return dlna_receiver_port.DlnaReceiverPort(device, cfg=self.cfg)

    def _transport(self, operation: str, payload: dict) -> str:
        """play_pause, stop and seek through the receiver owner (portal and MPRIS share this)."""
        status = self.owner.room.snapshot()["playback"]["status"]
        args: dict = {}
        if operation == "play_pause":
            command = "pause" if status == "playing" else "resume"
            external = self._external_status(self.now_playing is not None)
            if external is not None:  # another app's media: toggle from what the receiver shows
                command = "resume" if external["paused"] else "pause"
        elif operation == "stop":
            command = "stop"
        elif operation == "volume":
            value = payload.get("value")
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise PortalRequestError(400, "Volume must be from 0 to 100")
            command, args = "volume", {"level": value / 100}
        elif operation == "mute":
            muted = payload.get("value")  # absent: toggle from a fresh receiver read
            if muted is not None and not isinstance(muted, bool):
                raise PortalRequestError(400, "Mute must be on or off")
            command, args = "mute", {"muted": muted}
        else:
            value = payload.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PortalRequestError(400, "Seek position must be a number")
            command, args = "seek", {"position": float(value)}
        reply = self.owner.handle(command, args)
        self._publish_portal_status()
        if not reply.get("accepted"):
            if reply.get("reason") == "no_volume_control":
                raise PortalRequestError(409, f"Receiver {command} is unavailable")
            if reply.get("reason") == "not_seekable":
                raise PortalRequestError(409, "This stream cannot be moved from SmoothCast")
            if reply.get("reason") == "mute_state_unknown":
                raise PortalRequestError(409, "The receiver did not report its mute state")
            raise PortalRequestError(409, NO_RECEIVER_REASON if reply.get("reason") == "no_receiver_owner"
                                     else "There is nothing playing" if reply.get("reason") == "not_playing"
                                     else "The receiver did not accept that command.")
        return "Command received; checking receiver state."

    def _publish_portal_status(self) -> None:
        self._crawl_sync()
        self._portal_status.publish(self.status())

    # -- Up Next crawl (#423, #2071): probe + scrub stills for queued items ------
    _queue_crawler = None
    _crawl_last: tuple | None = None

    def enable_queue_crawl(self, crawler=None) -> None:
        """Start crawling queued media in the background (production wiring only)."""
        import queue_crawl
        self._queue_crawler = crawler or queue_crawl.QueueCrawler(
            queue_crawl.thread_submit,
            busy=lambda: self._closing or bool(self.owner.loading()))
        self._crawl_last = None
        self._crawl_sync()

    def _crawl_sync(self) -> None:
        """Reconcile the crawl with the queue; only when the queue or playing item changed."""
        crawler = self._queue_crawler
        if crawler is None or self._closing:
            return
        try:
            seen = (tuple(self.queue), self.now_playing)
            if seen != self._crawl_last:
                self._crawl_last = seen
                crawler.sync(*seen)
        except Exception:  # noqa: BLE001 - a crawl problem must never break status publishing
            pass

    # -- portal operations ------------------------------------------------------
    def dispatch(self, scheduler) -> Callable[[str, dict], object]:
        def run(operation: str, payload: dict) -> object:
            return portal_dispatch.dispatch(self, operation, payload, scheduler=scheduler)
        return run

    def _portal_upload_target(self) -> dict:
        view = self.owner.receiver_view()
        return portal_host_ops.upload_target(
            self.cfg, receiver=self.owner.snapshot()["receiver"] or "", host=view["host"],
            state=view["state"], has_info=view["has_info"], active=view["active"])

    def _cast_upload(self, payload: dict) -> str:
        """A guest's finished upload, cast now: the desktop's ``portal_cast_upload`` (#3507)."""
        if payload.get("early"):
            # No growing-file HLS here, and a partial file must never be direct-cast.
            # Transient: the finished upload is cast when it completes.
            raise PortalRequestError(409, "Casting starts when the upload finishes.")
        self._upload_contributor = PortalQueueController(self)._portal_contributor(payload)
        return portal_cast_upload.cast_upload(self, payload)

    def set_selection(self, path: str) -> None:
        """Select a cast-now upload, adding it to Up Next for its guest if needed."""
        if path not in self.queue:
            PortalQueueController(self)._portal_enqueue_contributed(
                path, self._upload_contributor, "upload")
            if path not in self.queue:
                raise PortalRequestError(503, "The room could not accept this media. Retry shortly.")
        self.selected_index = self.queue.index(path)

    def _portal_handle(self, operation: str, payload: dict) -> object:
        if self._closing:
            raise PortalRequestError(503, "SmoothCast is shutting down")
        key = payload.get("_portal_auth_key")
        server = getattr(self._portal, "server", None)
        if key is not None and (server is None or not server.session_key_active(key)):
            raise PortalRequestError(401, guest_messages.ACCESS_REMOVED)
        if operation in {"settings_read", "settings_update", "room_rename"}:
            portal_host_ops.require_host(server, key, portal_host_ops.HOST_ONLY_SETTINGS)
            if operation == "settings_read":
                return portal_host_ops.settings_read(self.cfg)
            if operation == "room_rename":
                return portal_host_ops.room_rename(self.cfg, payload, save=self._save)
            return portal_host_ops.settings_update(self.cfg, payload, save=self._save)
        if operation == "host_receivers":
            return portal_host_receivers.apply(self, payload)
        if operation == "music_autogain":
            return portal_host_ops.music_autogain(self.cfg, payload, save=self._save)
        if operation == "upload_target":
            return self._portal_upload_target()
        if operation == "cast_upload":
            return self._cast_upload(payload)
        if operation == "status":
            return self.status()
        if operation in TRANSPORT_OPERATIONS:
            return self._transport(operation, payload)
        if operation == "recover":  # the room page's one-click recovery (#3579, #3062)
            refused = self.owner.recover(payload.get("token"), closing=self._closing)
            if refused:
                raise PortalRequestError(409, refused)
            return "Recovery started; the dashboard will refresh with receiver state."
        # A standalone test/embedding host may have no checkpoint. Production
        # installs bind the profile's durable writer before serving delivery.
        if operation == "queue_add" and not self.queue_delivery_authorised:
            raise PortalRequestError(503, "This node does not own the durable room queue.")
        handled = self._portal_queue_action(operation, payload)
        if operation == "queue_add" and self.on_queue_delivery is not None:
            path = str(self._portal_upload_path(payload))
            if not self.on_queue_delivery(path):
                raise PortalRequestError(503, "Media received; queue recovery is not saved yet. Retry shortly.")
        if handled is None:
            raise PortalRequestError(400, "Unsupported action")
        return handled


def bind_address(env: Mapping[str, str]) -> tuple[str, int] | None:
    """Where to serve, from ``SMOOTHCAST_PORTAL_BIND``/``_PORT``; None means do not host.

    Only loopback or a private IPv4 is accepted; hosting stays opt-in until cutover.
    """
    host = env.get("SMOOTHCAST_PORTAL_BIND", "").strip()
    if not host:
        return None
    address = ipaddress.IPv4Address(host)
    if not (address.is_loopback or address.is_private):
        raise portal.PortalError("Refusing to host the portal on a non-private interface")
    port = int(env.get("SMOOTHCAST_PORTAL_PORT", "0") or 0)
    return str(address), port


class HostedPortal:
    """A running portal HTTP server plus its owner scheduler; ``close`` stops both."""

    def __init__(self, host: HeadlessPortalHost, address: tuple[str, int], pin: str,
                 *, pin_required: bool = True) -> None:
        self.host = host
        self.pin = pin
        self.pin_required = pin_required
        self.scheduler = portal_dispatch.BoundedOwnerScheduler()
        self.publish = host._publish_portal_status
        self.publish()
        uploads = portal_uploads.UploadManager(
            active_playback_path=lambda: host.now_playing)
        self.server, self.port_fallback = portal.bind_room_server(
            address, pin, host.dispatch(self.scheduler),
            uploads=uploads, status_snapshot=host._portal_status.read, fence=host.fence,
            pin_required=pin_required, room_name=settings.RoomSettings.from_config(host.cfg).name)
        self.server.status_peek = host._portal_status.peek
        self.server.survey_receivers = host.receivers.discovered  # passive catalogue (#710)
        self.sweeper = lan_sweep.Sweeper(
            network=lan_sweep.own_address_network(str(self.server.server_address[0])),
            busy=lambda: bool(host.receivers.scan_busy or host.owner.snapshot().get("busy")),
            enabled=settings.PortalSettings.from_config(host.cfg).survey_scan)
        self.server.survey_sweeper = self.sweeper
        self.server.survey_prefs_save = self._save_survey_scan
        self.server.after_command = host._publish_portal_status
        # "Sign everyone out" issues a new PIN; keep ours (and the daemon's endpoint) in step.
        self.on_pin_rotated: Callable[[str], object] | None = None
        self.server.pin_rotated = self._pin_rotated
        self.server.preview_bridge = portal_preview.PreviewBridge(host._preview_submit)
        self.server.cover_bridge = portal_cover.CoverBridge(host._cover_submit)
        host._portal = SimpleNamespace(server=self.server)
        # Tests never crawl real media unless asked; SMOOTHCAST_QUEUE_CRAWL=0 opts out.
        flag = os.environ.get("SMOOTHCAST_QUEUE_CRAWL")
        if flag == "1" or (flag != "0" and os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1"):
            host.enable_queue_crawl()
        self.publish()
        self.port = int(self.server.server_address[1])
        self.url = f"http://{self.server.server_address[0]}:{self.port}/"
        if self.port_fallback:
            print(f"SmoothCast: requested room port {address[1]} is unavailable; using {self.url}. "
                  "The preferred port will be retried on the next launch.", file=sys.stderr, flush=True)
        # Links, library, serve thread, presence and mesh, in the desktop room's order.
        headless_portal_room.start(self, uploads.root)

    def publish_endpoint(self, write: Callable[[str, str | None], object] | None = None) -> None:
        """Publish ``core.json`` for launchers: the URL, plus the PIN only when one is required."""
        import daemon_launch
        pin = self.pin if self.pin_required else None
        if write is not None:
            write(self.url, pin)
        else:
            daemon_launch.write_endpoint(self.url, pin, build=portal.page_build())

    def _pin_rotated(self, pin: str) -> None:
        self.pin = pin
        listener = self.on_pin_rotated
        if listener is None:
            return
        try:
            listener(pin)
        except Exception:  # noqa: BLE001 - the new PIN is already in force for the room
            error_log.log("Could not republish the new House PIN", exc_info=True,
                          code="runtime.background_job_failed")

    def _save_survey_scan(self, value: bool) -> None:
        self.host.cfg["survey_scan"] = bool(value)
        self.host._save(self.host.cfg)

    def persist_port(self) -> None:
        """Migrate legacy automatically saved ports, never persist a fallback."""
        portal = settings.PortalSettings.from_config(self.host.cfg)
        if not portal.port_custom and portal.port:
            self.host.cfg["portal_port"] = 0
            self.host._save(self.host.cfg)

    def close(self) -> None:
        self.host._closing = True
        if self.host._queue_crawler is not None:
            self.host._queue_crawler.close()
        self.server.preview_bridge.publish(None, allow_decode=False)
        self.server.cover_bridge.publish(None)
        if self.host._preview_scope is not None:
            self.host._preview_scope.cancel()
        self.host.external_watch.close()
        self.host.receivers.close()
        self.sweeper.close()
        self.mesh.close()  # before the entry name it may reuse, as the desktop stops the mesh first
        self.presence.close()
        self.host._entry_name = None
        self.server.stopping.set()
        self.links.close()
        self.library.close()
        self.server.shutdown()
        self.server.server_close()
        self.scheduler.shutdown()
        flush_config()


def serve(owner: HeadlessOwner, env: Mapping[str, str]) -> HostedPortal | None:
    """Host the portal over *owner* when the env asks for it (else touch nothing)."""
    address = bind_address(env)
    if address is None:
        return None
    # Unset keeps the harness contract (PIN required); the launcher sets "0" for no house PIN.
    required = env.get("SMOOTHCAST_PORTAL_PIN_REQUIRED", "1") != "0"
    # Under the test context discovery rows are fixtures: never dial them to observe (#3920).
    hermetic = env.get("SMOOTHCAST_TEST_CONTEXT") == "1"
    host = HeadlessPortalHost(owner, scan_source=headless_discovery.scan_source_from_env(env),
                              observer_factory=(lambda _kind, _device: None) if hermetic else None)
    hosted = HostedPortal(host, address,
                          env.get("SMOOTHCAST_PIN") or portal.new_pin(), pin_required=required)
    host.receivers.restore()
    host.receivers.start_periodic()
    host.external_watch.start()  # another app's cast on the bound receiver (#3920)
    if env.get("SMOOTHCAST_TEST_CONTEXT") != "1":  # the harness never looks at a real LAN (#710)
        hosted.sweeper.start()
    return hosted


def start_mpris(hosted: HostedPortal, *, bus=None):
    """Publish MPRIS2 for the hosted portal: state from the published status, commands through
    the same serialized owner scheduler as the portal. A logged no-op without a session bus."""
    import mpris_service

    def send(action: str, payload: dict) -> object:
        return portal_dispatch.dispatch(hosted.host, action, payload, scheduler=hosted.scheduler)

    return mpris_service.start(mpris_service.Ports(
        state=mpris_service.StatusState(hosted.host._portal_status.read),
        commands=mpris_service.PortalCommands(send)), bus=bus)
