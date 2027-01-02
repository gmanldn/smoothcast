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
import secrets
import sys
import threading
import time
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING

import cast_first_paint
import native_youtube
import youtube_queue_metadata
import encode_pace
import error_log
import headless_portal_room
import portal
import portal_command_ack
import portal_commands
import portal_cover
import portal_cover_cache
import portal_preview
import portal_transcript
import portal_dispatch
import portal_loopback
import lan_sweep
import portal_status
import portal_uploads
import session_meter
from cast_portal_queue import PortalQueueMixin, playing_queue_id, up_next_title
import config_defaults
import server_films
import settings
import settings_catalog
import paths
from config_persistence import configure, flush_config, load_config, save_config
import headless_discovery
import headless_external
import state_labels
import task_runtime
from headless_owner import HeadlessOwner
from headless_portal_ops import TRANSPORT_OPERATIONS, HeadlessOpsMixin  # noqa: F401
from headless_portal_preview import HeadlessPreviewMixin
from headless_portal_transport import NO_RECEIVER_REASON, HeadlessTransportMixin  # noqa: F401
from headless_recovery import UNREACHABLE
from portal_errors import PortalRequestError, QUEUE_NOT_SAVED



class HeadlessPortalHost(HeadlessOpsMixin, HeadlessTransportMixin, HeadlessPreviewMixin, PortalQueueMixin):
    """The portal-facing state of a windowless owner (attribute contract of ``MainWindow``)."""

    if TYPE_CHECKING:  # bound at runtime by PortalQueueMixin's delegating methods
        _portal_queue_status: Callable[[], list[dict]]
        _portal_observe_queue: Callable[[], int]
        _portal_queue_action: Callable[[str, dict], object]

    busy = False
    selected_index = None
    _upload_contributor: str | None = None  # the guest behind the cast-now upload (#3507)
    _entry_name: object | None = None  # the house entry name, set by HostedPortal (room_presence)
    _cast_accepted: tuple[tuple, float] | None = None  # ((item, LOAD generation), monotonic) (#4000)
    _last_length: tuple[str, float] | None = None  # (item, seconds) last shown; bridges a restart (#9085)

    def toast(self, message: str, *, error: bool = False) -> None:
        """The desktop's toast, as a stderr line: copy and queue paths report through it."""
        print(f"smoothcast: {message}", file=sys.stderr)

    def __init__(self, owner: HeadlessOwner, *, cfg: dict | None = None,
                 save: Callable[[dict], object] = save_config,
                 scan_source: headless_discovery.ScanSource | None = None,
                 port_factory: headless_discovery.PortFactory | None = None,
                 observer_factory: Callable[[str, object], object] | None = None) -> None:
        self.owner = owner
        owner.films_elsewhere = self.bind_remote_sources
        if cfg is None:  # production: the same profile file the desktop window uses
            configure(paths.config_dir() / "config.json", config_defaults.DEFAULTS,
                      lambda message: print(message, file=sys.stderr))
            cfg = load_config()
        self.cfg = cfg
        self._save = save
        self._room_service = owner.room
        self._closing = False
        self._follow_tv_apps: Callable[[], None] | None = None  # set while the room serves
        self._casting = threading.local()  # the caster of the portal operation on this thread
        self._portal: object | None = None
        self._preview_scope = None
        self._youtube_metadata = youtube_queue_metadata.QueueYouTubeMetadata(
            lambda work: self._preview_submit(work, "network"),
            lambda: getattr(getattr(self._portal, "server", None), "link_readiness_provider", None),
            lambda: not self._closing and settings.ExternalLookupSettings.from_config(self.cfg).video,
            lambda: self._publish_portal_status())
        self._prepared_covers: portal_cover_cache.PreparedCoverCache | None = None
        self.queue_durations: dict = {}
        self.on_queue_change: Callable[[], object] = lambda: None  # the daemon saves its checkpoint
        self.on_queue_delivery: Callable[[str], bool] | None = None
        self.queue_delivery_authorised = True  # production profile binding may deny ownership
        self._portal_status = portal_status.PublishedStatus()
        self._mesh_cast_sources: dict[str, tuple] = {}  # admitted queue path -> (mesh, key, suffix)
        self._early_cast_keys: dict[str, tuple] = {}  # upload id -> (session key, name) of an early cast
        owner.on_load_failed = self._early_load_failed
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

    def _portal_run_async(self, work, done, failed) -> None:
        """Run a peer copy off the request; the daemon has no ``ui_async`` owner loop (#9318)."""
        def job(_scope) -> None:
            self._publish_portal_status()       # the page shows the copy while it runs
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001 - reported to the copy's receipt
                with self._lock:
                    failed(exc)
            else:
                with self._lock:
                    done(result)
            self._publish_portal_status()       # and its outcome: nothing else would

        runtime = task_runtime.shared()
        if runtime.spawn_daemon("portal-copy", runtime.scope(), job) is None:
            raise PortalRequestError(503, "The room is shutting down; the copy did not start.")

    # -- queue, backed by the shared RoomService ----------------------------
    @property
    def queue(self) -> list[str]:
        return [row["item"] for row in self.owner.room.snapshot()["queue"]["items"]]

    def held_items(self) -> list[str]:
        """Up Next plus whatever is on the TV, whoever controls it (guest upload tidy)."""
        room = self.owner.room.snapshot()
        items = [row["item"] for row in room["queue"]["items"]]
        state = room["playback"]
        return [*items, state["item"]] if state["item"] and state["status"] != "idle" else items

    def _queue_command(self, kind: str, **fields) -> bool:
        result = self.owner.room.command({"kind": kind, "key": secrets.token_hex(8), **fields})
        if result.get("reason") in QUEUE_NOT_SAVED:
            raise PortalRequestError(503, QUEUE_NOT_SAVED[result["reason"]])
        ok = bool(result["ok"])
        if ok:
            if kind in {"remove", "clear"}:
                self._forget_removed_mesh_copies()
            self.on_queue_change()
        return ok

    def _forget_removed_mesh_copies(self) -> None:
        """An explicit queue removal also removes the restart's copy-delivery intent."""
        import pending_copies

        queued = set(self.queue)
        pending = getattr(self, "_portal_fetching", set())
        for path, (mesh, key, _suffix) in tuple(self._mesh_cast_sources.items()):
            if path not in queued and key in pending:
                pending_copies.remove(mesh.cache_dir, key)

    def _rebuild_queue(self) -> None:
        # Bulk queue edits bypass _queue_command; preserve their removal intent too.
        self._forget_removed_mesh_copies()
        self._publish_portal_status()

    def _enqueue(self, paths: list[str], *, position: int | None = None,
                 expected_revision: int | None = None) -> None:
        at = position
        for path in paths:
            if at is None:
                self._queue_command("add", item=path)
            else:
                extra = {} if expected_revision is None else {"base_revision": expected_revision}
                self._queue_command("add", item=path, index=at, **extra)
                at += 1  # keep a batch contiguous in the intended order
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

    def _cast_path(self, path, start: float, *, expected_port=None) -> str | None:
        port = expected_port if expected_port is not None else self.owner.bound_port()
        if str(path) in self._mesh_cast_sources:
            self.bind_remote_sources(port)
        if native_youtube.video_id(path) and not getattr(port, "NATIVE_YOUTUBE", False):
            return "This video needs a compatible Cast TV. Choose one or open it in YouTube."
        if refusal := server_films.refusal(path, port, cfg=self.cfg):
            return refusal
        kwargs = {"expected_port": expected_port} if expected_port is not None else {}
        caster = getattr(self._casting, "caster", None)
        if caster is not None:  # who asked: a different person may wait as next up (#8818)
            kwargs["caster"] = caster
        reply = self.owner.handle("play", {"media": str(path), "start": start}, **kwargs)
        self._publish_portal_status()
        if reply.get("accepted"):
            return None
        if reply.get("reason") == "receiver_changed":
            return "The playback device changed. Confirm Play to Device again."
        return NO_RECEIVER_REASON if reply.get("reason") == "no_receiver_owner" else (
            "The receiver did not accept this media. Check the TV and try again.")

    def _step(self, offset: int) -> None:
        if offset > 0 and self.owner.just_advanced():
            return  # this Next meant the item the queue just left
        queue, current = self.queue, self.now_playing
        if current in queue:
            index = queue.index(current) + offset
        else:  # removed while playing: Next still knows what followed it (#5990)
            following = self.owner.room.successors.after(current, queue) if offset > 0 else None
            index = queue.index(following) if following else -1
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
        item = room["item"]
        self._youtube_metadata.sync(([item] if active and item not in self.queue else []) + self.queue)
        youtube = self._youtube_metadata.view(item) if active else {}
        if youtube.get("duration"):
            self.owner.note_length(item, youtube["duration"])
        confirmed = self.owner.playback_duration(item) if active else 0.0
        if confirmed > 0:  # the queue row shows the length Now Playing shows
            self.queue_durations[item] = confirmed
        queue = self._portal_queue_status()
        name = getattr(self, "_portal_queue_display_names", {}).get(item)
        loaded = self.owner.preview_media(item) if active else None
        title = youtube.get("title") or (up_next_title(item, loaded[1] if loaded else None, name) if item else "")
        display = self.owner.playback_display(item) if active else None
        position, rate, observed = display if display is not None else (room["position"], 1.0, None)
        session_id, revision, _owner = self.fence.snapshot()
        receiver = self.receivers.display_name()  # the port only knows an address
        # The room reads "playing" the moment a play is accepted, but the TV has nothing yet:
        # say so until the LOAD settles instead of showing "Playing" (never fake readiness).
        starting = active and room["status"] == "playing" and self.owner.loading()
        source_start = self.owner.source_start(item) if active else None
        if starting and source_start is not None:
            position = source_start  # pending target, never elapsed receiver time
        # #4000 rulings 1/3: until the LOAD reports a length, show the one we already
        # know (host probe first, the browser's provisional length last); never seekable.
        duration, provisional = (confirmed, False) if confirmed > 0 or not active else (
            cast_first_paint.known_duration(self, item))
        if active and confirmed <= 0 and youtube.get("duration"):
            duration, provisional = youtube["duration"], True
        duration, provisional = self._keep_length(item if active else None, duration, provisional)
        # The clock runs from the first starting frame of this LOAD, however the play
        # arrived (page, local socket, recovery); it is forgotten once the LOAD settles.
        load = (item, getattr(self.owner, "_load_generation", None))
        accepted = self._cast_accepted if starting else None
        if starting and (accepted is None or accepted[0] != load):
            accepted = (load, time.monotonic())
        self._cast_accepted = accepted
        starting_age_ms = int(max(0.0, time.monotonic() - accepted[1]) * 1000) if accepted else 0
        playing_state = "BUFFERING" if starting else room["status"].upper()
        if not starting and active and observed in {"PLAYING", "PAUSED", "BUFFERING"}:
            playing_state = observed
        pace = self.owner.encode_pace(item) if active else None
        offer = self.owner.recovery_offer(closing=self._closing)
        # Said only beside a live offer, so the page never asks for a Try again it lacks (#9047).
        unreachable = ({"receiver": receiver, "state": "unreachable", "message": UNREACHABLE}
                       if offer and self.owner.last_error == UNREACHABLE else None)
        doc = {"session_id": session_id, "revision": revision,
                # Now Playing names it as Media and Up Next do, like the desktop's display_title (#3568).
                "title": title,
                "state": playing_state,
                # #5549: an encode slower than playback is said in words, never a bare spinner.
                "state_label": encode_pace.starting(receiver, pace) if starting
                else encode_pace.label(playing_state.title(), pace),
                "active": active,
                "receiver": receiver,
                **self.owner.receiver_audio(),
                "busy": False, "last_error": self.owner.last_error,
                "cast_recovery": offer, "cast_feedback": unreachable,
                "cast_takeover": self.owner.takeover_view(),
                "cast_takeover_in": self.owner.takeover_in(),
                "position": position, "rate": rate, "duration": duration, "can_seek": confirmed > 0,
                "source_start": source_start,
                "duration_provisional": provisional, "starting": starting,
                "starting_age_ms": starting_age_ms,
                "can_play_pause": active, "can_toggle_subtitles": self.owner.youtube_captions() is not None,
                "can_set_captions": self.owner.youtube_captions() is not None,
                "queue": queue, "queue_total": len(queue),
                "queue_revision": self._portal_observe_queue(), **self.receivers.view(),
                "library_copies": self._portal_copy_status(),
                "queue_playing_id": playing_queue_id(self.queue, room["item"]) if active else None,
                "levels": self.owner.playback_levels(item) if active else None,
                "levels_note": self.owner.levels_note(item) if active else None,
                "ab_repeat": self.owner.ab_repeat_view(),
                "audio_revision": settings_catalog.audio_revision(self.cfg),  # open pages re-read on a change (#10336)
                "external": None, "loopback_notice": getattr(self, "loopback_notice", None)}
        external = self.receivers.relabel(self._external_status(active))
        doc["external_app_presence"] = (self.receivers.relabel(self.owner.external.app_presence())
                                        if not active and external is None else None)
        if external is not None:
            # Another app plays on our receiver (#3920): show it, never as our session
            # (``active`` stays False so uploads, the fence and recovery keep off it).
            doc.update(state="EXTERNAL", state_label=state_labels.present("EXTERNAL").label,
                       title=external["title"] or "", position=external["position"] or 0.0,
                       duration_provisional=False, starting=False, starting_age_ms=0,
                       duration=external["duration"] or 0.0, can_seek=external["can_seek"],
                       can_play_pause=external["can_pause"], external=external)
            if self.owner.bound_port() is None:  # a discovered receiver: its own volume
                doc.update(volume=external["volume"], muted=self.owner.external.muted())
        casting = external or doc["external_app_presence"]
        if casting and not casting.get("levels"):  # say why, never just empty bars
            doc["levels_note"] = session_meter.external_note(casting.get("app"), playing=external is not None)
        watch = getattr(self, "external_watch", None)
        if watch is not None:  # every observed receiver; the portal keeps these host-only
            doc["external_devices"] = watch.devices.snapshot(self._bound_display_name)
        if active and external is None:
            doc.update(self._subtitle_status(item))
            if loaded:
                import skip_segments  # first use: keep it off the start-up import path
                # chapter jumps and Skip intro, from the verified loaded file (#9330)
                doc.update(skip_segments.room_fields(
                    loaded[1].chapters, loaded[1].duration,
                    settings.PlaybackSettings.from_config(self.cfg).skip_intro_auto))
        self._publish_preview(doc, room["item"] if active else None)
        return doc

    def _keep_length(self, item: str | None, duration: float, provisional: bool) -> tuple[float, bool]:
        """A retry or restart of the same file must not lose its length while preparing:
        the last one shown stands in, provisional and never seekable, until the LOAD reports."""
        if item is None:
            if self.owner.recovery.pending is None:  # stopped or finished: forget it
                self._last_length = None
            return duration, provisional
        if duration > 0:
            self._last_length = (item, duration)
        elif self._last_length is not None and self._last_length[0] == item and self.owner.loading():
            return self._last_length[1], True
        return duration, provisional

    def _bound_display_name(self, key: str) -> str | None:
        port = self.owner.bound_port()
        return self.receivers.display_name() if key == str(getattr(port, "name", "") or "") else None

    def _publish_portal_status(self) -> None:
        self._crawl_sync()
        portal_transcript.watch(self)  # no page needs to be open for a Stop to be noticed
        import transcript_auto  # first use: not at daemon import (import budget)
        transcript_auto.watch(self)
        self._portal_status.publish(self.status())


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


def _open_command_ack():
    """Durable command journal (#5765); pending commands from a prior run resolve uncertain."""
    try:
        path = paths.state_dir() / "command-journal.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        return portal_command_ack.open_acker(str(path))
    except Exception:  # noqa: BLE001 - without a journal commands stay in-memory idempotent
        error_log.log("SmoothCast command journal unavailable; commands are not durable.")
        return None


class HostedPortal:
    """A running portal HTTP server plus its owner scheduler; ``close`` stops both."""

    def __init__(self, host: HeadlessPortalHost, address: tuple[str, int], pin: str,
                 *, pin_required: bool = True, match_path=None, sign_ins=None) -> None:
        self.host = host
        self.pin = pin
        self.pin_required = pin_required
        self.scheduler = portal_dispatch.BoundedOwnerScheduler()
        self.publish = host._publish_portal_status
        self.publish()
        uploads = portal_uploads.UploadManager(
            active_playback_path=lambda: host.now_playing)
        uploads.live_queue = host.held_items
        uploads.set_receiving(lambda event, path, title, size: (
            host._portal_queue_announce(path, title, size) if event == "add"
            else host._portal_queue_unannounce(path)))
        self.ack = _open_command_ack()
        self.server, self.port_fallback = portal.bind_room_server(
            address, pin, host.dispatch(self.scheduler),
            uploads=uploads, status_snapshot=host._portal_status.read, fence=host.fence,
            ack=self.ack,
            pin_required=pin_required, room_name=settings.RoomSettings.from_config(host.cfg).name)
        if sign_ins is not None:
            sign_ins.attach(self.server)
        if match_path is not None:
            from portal_external_memory import ConfirmedMatches
            self.server.external_matches = ConfirmedMatches(match_path)
        host.owner.external.sender_confirmed_lookup = self.server.external_matches.find_qualified
        host.owner.external.sender_confirmed_epoch = lambda: self.server.external_matches.epoch
        # http://localhost:PORT reaches this same room, unless another program holds it (#4075).
        self.loopback, self.loopback_notice = portal_loopback.open_mirrors(self.server)
        host.loopback_notice = self.loopback_notice
        # Browsers give the microphone to a page at this address, so /screen names it while it is served.
        local = any(str(bound.server_address[0]) == "127.0.0.1" for bound in (self.server, *self.loopback))
        self.server.local_url = f"http://127.0.0.1:{self.server.server_address[1]}/" if local else None
        if self.loopback_notice:
            print(f"SmoothCast: {self.loopback_notice}", file=sys.stderr, flush=True)
            error_log.log(self.loopback_notice)
        if host._save is save_config:
            from config_persistence import confirm_room_name
            self.server.confirm_room_name = confirm_room_name
        self.server.youtube_queue_enabled = host.youtube_queue_enabled
        self.server.youtube_metadata_seed = host._youtube_metadata.seed
        self.server.youtube_queue_image = host._youtube_metadata.image
        import find_lookup
        self.server.find_lookup = find_lookup.for_external(host.owner.external)
        self.server.title_lookup_enabled = lambda: settings.ExternalLookupSettings.from_config(host.cfg).title
        self.server.status_peek = host._portal_status.peek
        self.server.status_wait = host._portal_status.wait_newer
        self.server.survey_receivers = host.receivers.discovered  # passive catalogue (#710)
        self.sweeper = lan_sweep.Sweeper(
            network=lan_sweep.own_address_network(str(self.server.server_address[0])),
            busy=lambda: bool(host.receivers.scan_busy or host.owner.snapshot().get("busy")),
            enabled=settings.PortalSettings.from_config(host.cfg).survey_scan)
        self.server.survey_sweeper = self.sweeper
        self.server.survey_prefs_save = self._save_survey_scan
        self.server.after_command = host._after_portal_command
        # "Sign everyone out" issues a new PIN; keep ours (and the daemon's endpoint) in step.
        self.on_pin_rotated: Callable[[str], object] | None = None
        self.server.pin_rotated = self._pin_rotated
        self.server.preview_bridge = portal_preview.PreviewBridge(host._preview_submit, still_lookup=host._still_lookup)
        prepared = host._prepared_covers = portal_cover_cache.PreparedCoverCache()
        def resolve_cover(cover):
            def peer_art(c):
                from mesh_prepared_art import peer_artwork
                return peer_artwork(self.server.library_browser, c, lambda: host._closing)
            return prepared.resolve(cover, cancelled=lambda: host._closing, peer_art=peer_art)

        self.server.cover_bridge = portal_cover.CoverBridge(
            host._cover_submit, resolve=resolve_cover)
        host._portal = SimpleNamespace(server=self.server)
        host.enable_queue_crawl_from_env()
        self.publish()
        self.port = int(self.server.server_address[1])
        self.url = f"http://{self.server.server_address[0]}:{self.port}/"
        if self.port_fallback:
            print(f"SmoothCast: requested room port {address[1]} is unavailable; using {self.url}. "
                  "The preferred port will be retried on the next launch.", file=sys.stderr, flush=True)
        self.tv_apps = self.secure = None
        # Links, library, serve thread, presence, mesh and TV apps, in the desktop room's order.
        headless_portal_room.start(self, uploads.root)

    def publish_endpoint(self, write: Callable[[str, str | None], object] | None = None) -> None:
        """Publish ``core.json`` for launchers: the URL, plus the PIN only when one is required."""
        import daemon_launch
        pin = self.pin if self.pin_required else None
        if write is not None:
            write(self.url, pin)
        else:
            local_bound = (str(self.server.server_address[0]) == "127.0.0.1"
                           or any(str(m.server_address[0]) == "127.0.0.1" for m in self.loopback))
            local = f"http://127.0.0.1:{self.port}/" if local_bound else None
            daemon_launch.write_endpoint(self.url, pin, build=portal.page_build(), owner_url=local)

    def _pin_rotated(self, pin: str) -> None:
        self.pin = pin
        apps = self.tv_apps                     # read once: the host may be switching it off
        if apps is not None:                    # signing everyone out includes the TV apps
            apps.auth.revoke_all()
        listener = self.on_pin_rotated
        if listener is None:
            return
        try:
            try:
                listener(pin)
            except Exception:  # noqa: BLE001 - one retry covers a transient write failure
                listener(pin)
        except Exception:  # noqa: BLE001 - the new PIN is already in force for the room
            self._withdraw_stale_endpoint()
            error_log.log(error_log.site_tag("house_pin_republish") + "Could not republish the new House PIN",
                          exc_info=True,
                          code="runtime.background_job_failed")

    @staticmethod
    def _withdraw_stale_endpoint() -> None:
        """Never leave the superseded PIN in the launcher endpoint as if it were current."""
        import daemon_launch
        try:
            daemon_launch.clear_endpoint()
        except Exception:  # noqa: BLE001 - best effort; the republish failure is logged by the caller
            error_log.log(error_log.site_tag("house_pin_republish") + "Could not withdraw the stale launcher endpoint",
                          exc_info=True,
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
        if self.host._speech is not None:
            self.host._speech.close()
        if self.host._transcripts is not None:
            self.host._transcripts.close()
        self.host._closing = True
        self.host.close_queue_crawl()
        self.server.preview_bridge.publish(None, allow_decode=False)
        self.server.cover_bridge.publish(None)
        if self.host._preview_scope is not None:
            self.host._preview_scope.cancel()
        self.host.external_watch.close()
        self.host.receivers.close()
        self.sweeper.close()
        headless_portal_room.follow_tv_apps(self, {})
        self.mesh.close()  # before the entry name it may reuse, as the desktop stops the mesh first
        self.presence.close()
        self.host._entry_name = None
        self.server.stopping.set()
        self.links.close()
        self.library.close()
        portal_loopback.close_mirrors([*self.loopback, *([self.secure] if self.secure else [])])
        self.server.shutdown()
        self.server.server_close()
        if self.server.sign_ins is not None:
            self.server.sign_ins.save(self.server)  # "last running" is now
        self.scheduler.shutdown()
        if self.ack is not None:
            self.ack.close()
        flush_config()


def serve(owner: HeadlessOwner, env: Mapping[str, str],
          names: Mapping[str, str] | None = None) -> HostedPortal | None:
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
    host._portal_queue_display_names = dict(names or {})  # before the first publish (#9687)
    if not hermetic:
        from media_knowledge import MediaKnowledge
        import subtitle_engine  # first use: not at daemon import (import budget)
        subtitle_engine.sweep_captions()
        owner.external.remember_pauses(paths.state_dir() / "external-paused.json")
        owner.external.duration_cache = MediaKnowledge(
            paths.data_dir() / "media-knowledge" / "metadata.sqlite3")
    import portal_sign_ins  # with the room, not at daemon import (import budget)
    sign_ins = portal_sign_ins.SignIns(
        paths.state_dir() / "room-sign-ins" / "sign-ins.json", pin_required=required,
        new_pin=portal.new_pin, chosen_pin=env.get("SMOOTHCAST_PIN") or None)
    hosted = HostedPortal(host, address, sign_ins.pin, pin_required=required, sign_ins=sign_ins,
                          match_path=None if hermetic else paths.data_dir() / "room-matches" / "confirmed.json")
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
