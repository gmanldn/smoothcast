"""Small, PIN-protected shared-room dashboard hosted by the GTK application.

The portal uses Python's standard-library HTTP server so SmoothCast adds no
web framework or runtime dependency. GTK callbacks are supplied by the caller
and are dispatched onto the GTK main context by the application layer.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from functools import lru_cache, wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import guest_messages
import hashlib
import errno
import hmac
import ipaddress
import json
import math
import re
import secrets
import socket
import threading
import time
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit

import actions
import api_spec
import lan_guard
import latency_stats
import mesh_files
import library_replication
import portal_commands
from portal_errors import PortalError as PortalError, PortalRequestError as PortalRequestError
import command_trace
import demo_mode
import design_tokens
import ui_tokens
import smoothcast_assets
import error_log
import failure_boundary
import task_runtime
import peer_discovery
import portal_room
import portal_host_receivers
import portal_live_poster
import portal_room_access
import activity_feed
import room_activity
import room_event_replay
import portal_screen_page
import portal_media
import portal_mesh_http
import portal_update_http
import portal_mesh_panel
import portal_network_panel
import portal_pool
import portal_pool_panel
import portal_queue_http
import portal_browser_ranges
import portal_preview
from browser_range_transport import RangeRegistry
from growing_file import Stalled
import settings_catalog
import portal_routing
import portal_screens_http
import portal_uploads
import link_acquisition
import magnet_sources
import tracker_book
import shortcut_map
import version


PIN_DIGITS = "0123456789"
PIN_LENGTH = 6
FRIENDLY_NAME_MAX = 32
MAX_BODY = 2048
SESSION_SECONDS = 8 * 60 * 60
MAX_SESSIONS = 128
ATTEMPT_WINDOW_SECONDS = 60
MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
REQUEST_TIMEOUT = 5
UPLOAD_CHUNK_TIMEOUT = 30  # Larger chunks from slower Wi-Fi clients.
EVENT_STREAMS_TOTAL = 64
MAX_HTTP_CONNECTIONS = 64
EVENT_STREAMS_PER_PARTICIPANT = 4
EVENT_POLL_SECONDS = 0.25
EVENT_PING_SECONDS = 15.0
EVENT_RESEND_SECONDS = 10.0
QUEUE_COMMAND_TTL = 120.0
QUEUE_COMMAND_CAPACITY = 512
CLIENT_SCHEMA = 1
MIN_PORT = 49152
MAX_PORT = 65535


def preferred_room_port(value: int, *, pick=secrets.randbelow) -> int:
    """First install chooses a high-range port; later installs reuse saved port."""
    if type(value) is not int:
        raise ValueError("Room port must be an integer")
    if value == 0:
        return MIN_PORT + pick(MAX_PORT - MIN_PORT + 1)
    if not MIN_PORT <= value <= MAX_PORT:
        raise ValueError("Room port must be between 49152 and 65535")
    return value


# Windows reports a port held by another listener as WSAEACCES (10013) as well as
# WSAEADDRINUSE (10048). Python gives those OSErrors errno EACCES / EADDRINUSE and keeps
# the Windows code in ``winerror``, so check that field; elsewhere only EADDRINUSE counts.
_WINDOWS_PORT_TAKEN = frozenset({10013, 10048})


def _port_is_taken(exc: OSError) -> bool:
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in _WINDOWS_PORT_TAKEN


def bind_room_server(address, pin, dispatch, **kwargs):
    """Bind preferred port; fall back only on an actual port collision."""
    try:
        return _PortalHTTPServer(address, pin, dispatch, **kwargs), False
    except OSError as exc:
        if not _port_is_taken(exc):
            raise
        return _PortalHTTPServer((address[0], 0), pin, dispatch, **kwargs), True



@dataclass
class _Session:
    csrf: str
    expiry: float
    participant_id: str
    is_host: bool = False


def new_pin(*, choice=secrets.choice) -> str:
    """Return a six-digit PIN using a cryptographically secure chooser."""
    return "".join(choice(PIN_DIGITS) for _ in range(PIN_LENGTH))


def _dns_label(value: str) -> str:
    """Reduce arbitrary text to a short, lowercase DNS label."""
    label = re.sub(r"[^a-z0-9-]+", "-", value.strip().lower())
    label = re.sub(r"-{2,}", "-", label).strip("-")
    return label[:FRIENDLY_NAME_MAX].strip("-")


def friendly_name(hostname: str | None = None) -> str:
    """Return a short, human-friendly mDNS name for this machine.

    The system hostname is sanitised and prefixed with ``smoothcast`` so the
    name is memorable and unlikely to collide with another device. A caller may
    pass an explicit hostname to keep the helper deterministic in tests.
    """
    raw = hostname if hostname is not None else socket.gethostname()
    label = _dns_label((raw or "").split(".")[0])
    if not label:
        return "smoothcast"
    if label.startswith("smoothcast"):
        return label
    return _dns_label(f"smoothcast-{label}") or "smoothcast"


def valid_friendly_name(value: str) -> bool:
    """Return whether ``value`` is safe as a single mDNS hostname label."""
    return bool(value) and len(value) <= FRIENDLY_NAME_MAX and bool(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", value)
    )


@lru_cache(maxsize=1)
def page_build() -> str:
    """Version plus the served page's hash, never a duplicated release constant."""
    return version.__version__ + "-" + hashlib.sha256(
        (_HTML + portal_screen_page.panel_html() + portal_mesh_panel.panel_html()
         + portal_network_panel.panel_html() + portal_pool_panel.panel_html()
         + shortcut_map.browser_json()).encode("utf-8")
    ).hexdigest()[:12]


def _page(*, room_name: object = None, pin_required: bool | None = None) -> bytes:
    # Keep optional panels inside #dashboard: their grid placement and login
    # visibility must follow the rest of the authenticated room controls.
    dashboard_close = '</div>\n<dialog id="shortcutsHelp"'
    markup = _HTML.replace("<!--SC_MESH_DETAILS-->", portal_mesh_panel.panel_html(), 1)
    markup = markup.replace("<!--SC_NETWORK_PANEL-->", portal_network_panel.panel_html(), 1)
    markup = markup.replace(dashboard_close, portal_screen_page.panel_html()
                            + portal_pool_panel.panel_html() + dashboard_close, 1)
    markup = (markup.replace("__SC_BUILD__", page_build())
            .replace("__SC_VERSION__", version.identity_label())
            .replace("<!--SC_DEMO-->", _demo_badge())
            .replace("__SC_SCHEMA__", str(CLIENT_SCHEMA))
            .replace("__SC_SHORTCUTS__", shortcut_map.browser_json())
            .replace("__SC_ACCENTS__", json.dumps(json.dumps(design_tokens.web_accents(), separators=(",", ":"))))
            )
    if pin_required is not None:
        markup = markup.replace("__PIN_REQUIRED__", "1" if pin_required else "0")
    # Insert user text last, after build/PIN substitutions. It is text in HTML,
    # never script source, an attribute, or a DNS identity.
    from html import escape

    name = portal_room.clean_room_name(room_name)
    title = "Join the house" if name == portal_room.DEFAULT_ROOM_NAME else f"Join {name}"
    return markup.replace('<h2 id="joinTitle">Join the house</h2>',
                          f'<h2 id="joinTitle">{escape(title)}</h2>', 1).encode("utf-8")


class _PortalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = MAX_HTTP_CONNECTIONS

    def __init__(self, address, pin: str, dispatch: Callable, *, clock=time.monotonic,
                 pin_required: bool = True,
                 status_snapshot: Callable[[], dict | None] | None = None,
                 uploads: portal_uploads.UploadManager | None = None,
                 hostname: str | None = None,
                 commands: portal_commands.CommandDispatcher | None = None,
                 fence: portal_commands.CommandFence | None = None,
                 peer_directory: peer_discovery.PeerDirectory | None = None,
                 room: portal_room.PortalRoom | None = None) -> None:
        # Bound accepted sockets before ThreadingHTTPServer allocates a worker,
        # including clients that stall while sending request headers.
        self._connection_slots = threading.BoundedSemaphore(MAX_HTTP_CONNECTIONS)
        super().__init__(address, _Handler)
        self.pin = pin
        self.dispatch = dispatch
        self.uploads = uploads
        self.link_jobs = None
        self.mesh_acquisition_activity = None
        self.room = room or portal_room.PortalRoom(clock=clock)
        self.peer_directory = peer_directory
        self.clock = clock
        self.fence = fence or portal_commands.CommandFence(clock=clock)
        self.commands = commands or portal_commands.CommandDispatcher(
            self._apply_default_command, fence=self.fence, clock=clock)
        self.request_limiter = portal_commands.ParticipantRateLimiter(clock=clock)
        self.pin_required = bool(pin_required)
        self.status_snapshot = status_snapshot
        self.status_peek: Callable[[], tuple[int, dict] | None] | None = None
        self.stopping = threading.Event()
        self._early_cast_slot = threading.BoundedSemaphore(1)
        self.browser_ranges = RangeRegistry()
        self._upload_indexes: dict[str, str] = {}
        self._upload_index_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._event_streams: dict[str, int] = {}
        self.room_events = room_event_replay.RoomEventLedger()
        self.library_search: Callable | None = None
        self.library_search_stream: Callable | None = None
        self.library_browser = None
        self.library_replication = None
        self.mesh_files = None
        self.nodes_provider: Callable | None = None
        self.hostname_label = hostname or ""
        self._lock = threading.RLock()  # A PIN check and login must be atomic with revoke.
        self._queue_command_lock = threading.Lock()
        self._queue_command_cache: OrderedDict[tuple[str, str], tuple] = OrderedDict()
        self._sessions: OrderedDict[str, _Session] = OrderedDict()
        self.queue_ids: set[str] = set()
        portal_screens_http.attach(self)
        self.update_runner = None   # UpdateRunner, attached by the app (#711)
        self.update_allow_remote = False
        self.mesh_feed = None       # set by the app when the mesh runs (#402/#405)
        self._attempts: dict[str, deque[float]] = {}
        self._lockouts: dict[str, float] = {}
        self.failures = failure_boundary.Notifier()
        port = self.server_address[1]
        self._allowed_hosts = {
            f"{self.server_address[0]}:{port}".lower(),
            f"127.0.0.1:{port}",
            f"localhost:{port}",
        }
        if hostname:
            self._allowed_hosts.update({f"{hostname}.local:{port}", f"{hostname}.local"})
        self._allowed_hosts.update({f"{lan_guard.ENTRY_NAME}:{port}", lan_guard.ENTRY_NAME})

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # noqa: BLE001 - release admission if worker creation fails
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def _apply_default_command(self, envelope: portal_commands.MutationEnvelope):
        """Apply a command when the caller did not supply a GTK dispatcher."""
        self.fence.check(envelope.expected_session_id, envelope.expected_revision)
        try:
            result = self.dispatch(envelope.action, {"action": envelope.action, **envelope.payload})
        except PortalRequestError as exc:
            raise portal_commands.CommandError(exc.status, exc.message) from exc
        except Exception as exc:  # noqa: BLE001 - any dispatch failure becomes a 503 command error
            raise portal_commands.CommandError(
                503, "SmoothCast could not accept that command") from exc
        session_id, revision, _owner = self.fence.rotate()
        return portal_commands.CommandReceipt(
            envelope.command_id, session_id, revision, result or "Command received; checking receiver state.")

    def open_upload_index(self, owner: str, upload_id: str, size: int) -> str | None:
        """Ask the uploading browser to serve far-ahead ranges (container index) on demand.

        Returns the owner-bound source id the page polls, or None when the
        bounded registry is full or the upload no longer accepts one (#2303).
        """
        uploads = self.uploads
        if uploads is None:
            return None
        with self._upload_index_lock:
            existing = self._upload_indexes.get(upload_id)
            if existing is not None:
                return existing
            try:
                session = self.browser_ranges.create(self._session_key(owner), int(size))
            except (Stalled, ValueError):
                return None
            try:
                attached = uploads.attach_index(owner, upload_id, session)
            except portal_uploads.UploadError:
                attached = False
            if not attached:
                self.browser_ranges.remove(session.id)
                return None
            self._upload_indexes[upload_id] = session.id
            return session.id

    def close_upload_index(self, upload_id: str) -> None:
        with self._upload_index_lock:
            source_id = self._upload_indexes.pop(upload_id, None)
        if source_id is not None:
            self.browser_ranges.remove(source_id)

    def schedule_early_cast(self, owner: str, upload_id: str, result: dict) -> bool:
        """Dispatch a growing source independently of its chunk acknowledgement."""
        uploads = self.uploads
        if uploads is None:
            return False
        if self.stopping.is_set() or not self._early_cast_slot.acquire(blocking=False):
            uploads.mark_early_cast(upload_id, accepted=False, transient=True)
            return False
        key = self._session_key(owner)
        # Copy request data before the HTTP handler returns; never retain its socket.
        payload = {"path": result["cast_path"], "name": result["name"],
                   "upload_id": upload_id, "early": True,
                   "client": result.get("client", ""), "_portal_auth_key": key}

        def work(_scope):
            accepted = transient = False
            try:
                if not self.stopping.is_set() and self.session_key_active(key):
                    payload["cast_target"] = uploads.cast_target(owner, upload_id)
                    self.dispatch("cast_upload", payload)
                    accepted = True
            except Exception as exc:  # noqa: BLE001 - leave completion eligible
                transient = isinstance(exc, PortalRequestError) and exc.status in (409, 503)
            finally:
                try:
                    uploads.mark_early_cast(upload_id, accepted=accepted, transient=transient)
                finally:
                    self._early_cast_slot.release()

        # Run on the bounded task runtime, not a raw thread: a shutting-down or
        # unavailable runtime declines the early cast exactly like a failed start.
        runtime = task_runtime.shared()
        if runtime.submit("network", runtime.scope(), work) is None:
            uploads.mark_early_cast(upload_id, accepted=False, transient=True)
            self._early_cast_slot.release()
            return False
        return True

    def acquire_event_stream(self, participant_id: str) -> bool:
        """Admit one more room event stream: at most 64 in total and 4 per participant."""
        with self._event_lock:
            if (sum(self._event_streams.values()) >= EVENT_STREAMS_TOTAL
                    or self._event_streams.get(participant_id, 0) >= EVENT_STREAMS_PER_PARTICIPANT):
                return False
            self._event_streams[participant_id] = self._event_streams.get(participant_id, 0) + 1
            return True

    def release_event_stream(self, participant_id: str) -> None:
        with self._event_lock:
            left = self._event_streams.get(participant_id, 0) - 1
            if left > 0:
                self._event_streams[participant_id] = left
            else:
                self._event_streams.pop(participant_id, None)

    def server_close(self) -> None:
        # TCPServer.__init__ calls this when the bind fails, before the fields
        # below exist. Guard them all, or the AttributeError replaces the
        # EADDRINUSE that bind_room_server needs to fall back to a free port.
        stopping = getattr(self, "stopping", None)
        if stopping is not None:
            stopping.set()
        try:
            browser_ranges = getattr(self, "browser_ranges", None)
            if browser_ranges is not None:
                browser_ranges.close()
            jobs = getattr(self, "link_jobs", None)
            if jobs is not None:
                jobs.close()
            screens = getattr(self, "screens", None)
            if screens is not None:
                screens.close()
            commands = getattr(self, "commands", None)
            if commands is not None:
                commands.close()
        finally:
            super().server_close()

    def service_actions(self) -> None:
        """Expire sessions and stale presence on the server's regular poll."""
        with self._lock:
            self._expire_sessions(self.clock())
            live = frozenset(self._sessions)
        self.screens.retain_owner_keys(live.__contains__)
        self.browser_ranges.retain_owner_keys(live.__contains__)
        self.room.expire_inactive(self.clock())

    def host_allowed(self, host: str) -> bool:
        return bool(host) and (host.lower() in self._allowed_hosts or lan_guard.is_entry_host(host))

    def origin_allowed(self, origin: str, host: str) -> bool:
        try:
            parsed = urlsplit(origin)
            return (parsed.scheme == "http" and parsed.netloc.lower() == host.lower()
                    and not parsed.username and not parsed.password
                    and not parsed.path and not parsed.query and not parsed.fragment
                    and self.host_allowed(host))
        except ValueError:
            return False

    @staticmethod
    def _session_key(token: str) -> str:
        return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()

    def _expire_sessions(self, now: float) -> None:
        for key, session in list(self._sessions.items()):
            if session.expiry <= now:
                self._sessions.pop(key, None)
                self.room.leave(session.participant_id)
                self.room_events.forget(session.participant_id)

    def login(self, client: str, pin: str,
              name: object = "Guest") -> tuple[str, str, portal_room.Participant]:
        """Authenticate and create the session under one revocation lock.

        A PIN validated before a rotation must never mint a new cookie after it.
        """
        with self._lock:
            if self.pin_required and not self.pin_allowed(client, pin):
                raise PortalRequestError(401, "Incorrect PIN or too many attempts")
            token, csrf, participant = self.create_session(name)
            self._sessions[self._session_key(token)].is_host = self.is_host_client(client)
            return token, csrf, participant

    def is_host_client(self, client: str) -> bool:
        """Only a browser connecting from this host's bound address is the host."""
        try:
            remote = ipaddress.ip_address(client.split("%", 1)[0])
            bound = ipaddress.ip_address(str(self.server_address[0]).split("%", 1)[0])
            if isinstance(remote, ipaddress.IPv6Address) and remote.ipv4_mapped:
                remote = remote.ipv4_mapped
            if isinstance(bound, ipaddress.IPv6Address) and bound.ipv4_mapped:
                bound = bound.ipv4_mapped
            return not bound.is_unspecified and remote == bound
        except ValueError:
            return False

    def session_is_host(self, token: str | None) -> bool:
        """Whether this live session was authenticated by a browser on this host."""
        return self.session_key_is_host(self._session_key(token) if token else None)

    def session_key_is_host(self, key: str | None) -> bool:
        if not isinstance(key, str) or len(key) != 64:
            return False
        with self._lock:
            self._expire_sessions(self.clock())
            session = self._sessions.get(key)
            return bool(session and session.is_host)

    def revoke_participant(self, participant_id: str) -> int:
        """Host-only: drop every session for one room identity, not playback."""
        with self._queue_command_lock, self._lock:
            keys = [key for key, value in self._sessions.items()
                    if value.participant_id == participant_id]
            for key in keys:
                self._sessions.pop(key, None)
            if keys:
                self.room.leave(participant_id)
                self.room_events.forget(participant_id)
                for key in list(self._queue_command_cache):
                    if key[0] == participant_id:
                        self._queue_command_cache.pop(key, None)
                # Invalidate queued/late transport envelopes, never stop media.
                self.fence.rotate()
        if keys:
            self.screens.drop_owner_keys(set(keys))
            self.browser_ranges.retain_owner_keys(lambda key: key not in keys)
            if self.mesh_feed is not None:
                self.mesh_feed.close_keys(keys)
        if keys and self.uploads is not None:
            self.uploads.revoke_owner_keys(set(keys))
        if keys and self.link_jobs is not None:
            self.link_jobs.revoke(set(keys))
        return len(keys)

    def revoke_all(self) -> str:
        """Host-only: sign out everyone and rotate the room PIN atomically."""
        with self._queue_command_lock, self._lock:
            owner_keys = set(self._sessions)
            participants = {session.participant_id for session in self._sessions.values()}
            self._sessions.clear()
            self.room_events.clear()
            for participant_id in participants:
                self.room.leave(participant_id)
            # A new PIN starts a new room: previous participants and titles
            # must never appear in a new guest's activity feed.
            self.room.reset_history()
            self._queue_command_cache.clear()
            old_pin = self.pin
            new_pin_value = new_pin()
            while new_pin_value == old_pin:
                new_pin_value = new_pin()
            self.pin = new_pin_value
            self._attempts.clear()
            self._lockouts.clear()
            self.fence.rotate()
        self.screens.drop_owner_keys(owner_keys)
        self.browser_ranges.retain_owner_keys(lambda key: key not in owner_keys)
        if self.mesh_feed is not None:
            self.mesh_feed.close_keys(owner_keys)
        if owner_keys and self.uploads is not None:
            self.uploads.revoke_owner_keys(owner_keys)
        if self.link_jobs is not None:
            self.link_jobs.revoke(owner_keys)
        return new_pin_value

    def create_session(self, name: object = "Guest") -> tuple[str, str, portal_room.Participant]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        now = self.clock()
        with self._lock:
            self._expire_sessions(now)
            while len(self._sessions) >= MAX_SESSIONS:
                key, session = self._sessions.popitem(last=False)
                self.room.leave(session.participant_id)
                self.room_events.forget(session.participant_id)
            # Move stale clients to the dormant roster before checking capacity.
            self.room.expire_inactive(now)
            participant = self.room.join(name, now=now)
            self._sessions[self._session_key(token)] = _Session(
                csrf, now + SESSION_SECONDS, participant.id,
            )
        return token, csrf, participant

    def session_key_active(self, key: object) -> bool:
        """Verify an internal opaque hashed cookie at the execution boundary."""
        if not isinstance(key, str) or len(key) != 64:
            return False
        with self._lock:
            self._expire_sessions(self.clock())
            return key in self._sessions

    def session_display_name(self, key: object) -> str | None:
        """Resolve a contributor from an internal authenticated session key."""
        if not isinstance(key, str) or len(key) != 64:
            return None
        with self._lock:
            now = self.clock()
            self._expire_sessions(now)
            session = self._sessions.get(key)
            if session is None:
                return None
            try:
                return self.room.touch(session.participant_id, now=now).name
            except portal_room.RoomError:
                return None

    def session_csrf(self, token: str | None) -> str | None:
        if not token:
            return None
        key = self._session_key(token)
        now = self.clock()
        with self._lock:
            self._expire_sessions(now)
            session = self._sessions.get(key)
            return None if session is None else session.csrf

    def session_participant(self, token: str | None) -> str | None:
        if not token:
            return None
        key = self._session_key(token)
        now = self.clock()
        with self._lock:
            self._expire_sessions(now)
            session = self._sessions.get(key)
            if session is None:
                return None
            try:
                self.room.touch(session.participant_id, now=now)
            except portal_room.RoomError:
                self._sessions.pop(key, None)
                return None
            self._sessions.move_to_end(key)
            return session.participant_id

    def participant_capabilities(self, participant_id: str, *, host: bool = False) -> set[str]:
        """Every capability a participant holds.

        Authenticated room participants share room controls. Host management is
        restricted to sessions logged in from this server's bound address.
        """
        del participant_id  # Room roles are shared; host authority comes from the local connection.
        capabilities = {cap for cap in api_spec.ROUTE_CAPABILITIES.values()
                        if cap is not None and cap != "room:host"}
        if host:
            capabilities.add("room:host")
        return capabilities

    def resume_session(self, token: str | None) -> tuple[str, portal_room.Participant] | None:
        """Return the existing CSRF token and participant for a valid cookie."""
        if not token:
            return None
        key = self._session_key(token)
        now = self.clock()
        with self._lock:
            self._expire_sessions(now)
            session = self._sessions.get(key)
            if session is None:
                return None
            try:
                participant = self.room.touch(session.participant_id, now=now)
            except portal_room.RoomError:
                self._sessions.pop(key, None)
                return None
            self._sessions.move_to_end(key)
            return session.csrf, participant

    def execute_queue_command(self, participant_id: str, body: dict,
                              *, session_key: str | None = None) -> tuple[int, str]:
        """Serialize queue edits and replay the receipt for an identical request."""
        command_id = body.get("queue_command_id")
        revision = body.get("queue_revision")
        if (not isinstance(command_id, str)
                or re.fullmatch(r"[A-Za-z0-9:_.-]{1,128}", command_id) is None):
            return 400, "Queue command ID is invalid"
        if (isinstance(revision, bool) or not isinstance(revision, int)
                or not 0 <= revision < 2**63):
            return 400, "Queue revision is invalid"
        try:
            fingerprint = hashlib.sha256(json.dumps({
                "participant": participant_id,
                "body": {key: value for key, value in body.items()
                         if key != "queue_command_id"},
            }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        except (TypeError, ValueError):
            return 400, "Queue command is invalid"
        key = (participant_id, command_id)
        with self._queue_command_lock:
            now = self.clock()
            for old_key, entry in list(self._queue_command_cache.items()):
                if entry[0] <= now:
                    self._queue_command_cache.pop(old_key, None)
            cached = self._queue_command_cache.get(key)
            if cached is not None:
                with command_trace.scope("portal", str(body.get("action") or "queue"),
                                         command_id=command_id, client_id=participant_id):
                    self._queue_command_cache.move_to_end(key)
                    if cached[1] != fingerprint:
                        command_trace.stage("rejected", code=409)
                        return 409, "Queue command ID was already used with different data"
                    return cached[2], cached[3]
            action = body.get("action")
            with command_trace.scope("portal", str(action or "queue"),
                                     command_id=command_id, client_id=participant_id):
                command_trace.stage("dispatched")
                try:
                    payload = ({**body, "_portal_auth_key": session_key}
                               if session_key is not None else body)
                    message = self.dispatch(action, payload)
                    status, result = 202, str(message or "Queue updated")
                except PortalRequestError as exc:
                    status, result = exc.status, exc.message
                except Exception:  # noqa: BLE001 - any queue edit failure becomes a 503
                    status, result = 503, "SmoothCast could not accept that queue edit"
                if status >= 400:
                    command_trace.stage("rejected", code=status)
            self.room.record(participant_id, "action", {
                "action": action, "id": body.get("id"),
                "outcome": ("accepted" if status < 400 else
                            "uncertain" if status >= 500 else "rejected"),
                "reason": room_activity.reason_for_status(status),
            }, command_id=command_id)
            self._queue_command_cache[key] = (
                now + QUEUE_COMMAND_TTL, fingerprint, status, result,
            )
            self._queue_command_cache.move_to_end(key)
            while len(self._queue_command_cache) > QUEUE_COMMAND_CAPACITY:
                self._queue_command_cache.popitem(last=False)
            return status, result

    def pin_allowed(self, client: str, pin: str) -> bool:
        now = self.clock()
        with self._lock:
            for address, expiry in list(self._lockouts.items()):
                if expiry <= now:
                    self._lockouts.pop(address, None)
                    self._attempts.pop(address, None)
            if len(self._attempts) > 512:
                for address in list(self._attempts)[:len(self._attempts) - 512]:
                    self._attempts.pop(address, None)
            until = self._lockouts.get(client, 0.0)
            if until > now:
                return False
            attempts = self._attempts.setdefault(client, deque())
            while attempts and now - attempts[0] >= ATTEMPT_WINDOW_SECONDS:
                attempts.popleft()
            if len(attempts) >= MAX_ATTEMPTS:
                self._lockouts[client] = now + LOCKOUT_SECONDS
                return False
            if hmac.compare_digest(pin.encode("utf-8"), self.pin.encode("utf-8")):
                attempts.clear()
                self._lockouts.pop(client, None)
                return True
            attempts.append(now)
            return False


def _silent_wav(seconds: int = 1, rate: int = 8000) -> bytes:
    """One second of silence: the audio element phones need for lock-screen controls."""
    import struct
    data = bytes([128]) * (rate * seconds)
    header = (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
              + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate, 1, 8)
              + b"data" + struct.pack("<I", len(data)))
    return header + data


SILENT_WAV = _silent_wav()


def _guarded(method):
    """Turn anything escaping a request handler into one civil JSON error (#512).

    The traceback goes only to the private log, once per repeating fault; the
    client never sees an interpreter error page or a dropped connection.
    """
    @wraps(method)
    def wrapper(self):
        self._started = False
        try:
            return method(self)
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the peer went away; nobody to answer
            return None
        except PortalRequestError as exc:
            if not self._started:
                return self._exception_error(exc)
            return None
        except Exception as exc:  # noqa: BLE001 - described by failure_boundary and answered below
            failure = failure_boundary.describe(exc)
        route = "/".join(self._path().split("/")[:3])
        if self.server.failures.allow(failure):
            error_log.log(f"portal {self.command} {route} failed: {failure.detail}")
        self.close_connection = True
        if not self._started:
            try:
                self._error(500, failure.message, code=failure_boundary.CODE)
            except OSError:
                pass
        return None
    return wrapper


def _guard_handlers(cls):
    for name in ("do_GET", "do_POST", "do_PUT", "do_DELETE", "do_HEAD"):
        if name in cls.__dict__:
            setattr(cls, name, _guarded(cls.__dict__[name]))
    return cls


@_guard_handlers
class _Handler(BaseHTTPRequestHandler):
    server: _PortalHTTPServer
    _started = False
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT
    server_version = "SmoothCastPortal"
    sys_version = ""

    def send_response(self, code, message=None):
        self._started = True
        super().send_response(code, message)

    def parse_request(self) -> bool:
        # The trust boundary is the home LAN: refuse any non-LAN peer outright.
        if not super().parse_request():
            return False
        if not lan_guard.is_lan_address(self.client_address[0]):
            self.send_error(403)
            return False
        return True

    def handle_one_request(self) -> None:
        uploads = getattr(self.server, "uploads", None)
        if uploads is not None:
            try:
                uploads.sweep_stale()
            except Exception:  # noqa: BLE001 - retention never blocks a request
                pass
        t0 = time.monotonic()
        try:
            super().handle_one_request()
        finally:
            if getattr(self, "command", None):   # skip idle keep-alive timeouts; numbers only, no path/peer
                latency_stats.shared().record("portal.request", (time.monotonic() - t0) * 1000.0)

    def log_message(self, _format: str, *_args: object) -> None:
        # Request paths, cookies, PINs, and remote addresses can contain secrets
        # or private LAN details; the portal deliberately emits no access log.
        return

    def _send(self, status: int, payload: dict | bytes, *, content_type="application/json",
              cookie: str | None = None, extra_headers: dict[str, str] | None = None) -> None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            return
        self.close_connection = True

    def _error(self, status: int, message: str, **extra: object) -> None:
        payload = {"ok": False, "error": message}
        payload.update(extra)
        self._send(status, payload, extra_headers=(
            {"Retry-After": "1"} if status == 429 else None))

    def _exception_error(self, exc: object) -> None:
        """Preserve public wording; include a stable code only if known."""
        code = getattr(exc, "code", None)
        extra = {"code": code} if isinstance(code, str) and code else {}
        self._error(exc.status, exc.message, **extra)

    def _upload_storage_error(self, exc: OSError, stage: str) -> None:
        """Keep expected upload failures actionable and avoid disclosing paths."""
        self.close_connection = True
        if isinstance(exc, TimeoutError):
            return self._error(408, guest_messages.UPLOAD_TIMED_OUT)
        if exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}:
            return self._error(507, guest_messages.NO_SPACE,
                               code="upload.disk_full")
        error_log.log(f"portal upload {stage} storage error: {type(exc).__name__}, errno={exc.errno}")
        return self._error(503, f"Host could not {stage} the upload. Retry when storage is available.")

    def _safe_origin(self, *, required: bool) -> bool:
        host = self.headers.get("Host", "")
        if not self.server.host_allowed(host):
            return False
        origin = self.headers.get("Origin", "")
        return self.server.origin_allowed(origin, host) if required else (
            not origin or self.server.origin_allowed(origin, host)
        )

    def _mesh_library(self, path: str) -> None:
        """Replication pages for peers (docs/MESH_SEARCH.md section 2, #410)."""
        handler = getattr(self.server, "library_replication", None)
        if handler is None:
            return self._error(404, "Library sharing is not enabled")
        params = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        status, payload, extra = handler.handle(path, params, self.client_address[0])
        if status >= 400:
            return self._send(status, {"ok": False, **payload}, extra_headers=extra)
        body, headers = library_replication.encode(
            payload, "gzip" in self.headers.get("Accept-Encoding", ""))
        return self._send(status, body, extra_headers={**extra, **headers})

    def _nodes_page(self) -> None:
        """Fallback entry page: live SmoothCast computers, for networks without mDNS."""
        import html
        provider = getattr(self.server, "nodes_provider", None)
        try:
            nodes = list(provider()) if provider else []
        except Exception:  # noqa: BLE001 - an unavailable node provider shows no nodes
            nodes = []
        rows = "".join(
            f'<li><a href="{html.escape(str(n.get("url", "")), quote=True)}">'
            f'{html.escape(str(n.get("name", "SmoothCast")))}</a></li>'
            for n in nodes if isinstance(n, dict) and str(n.get("url", "")).startswith("http://"))
        mine = html.escape(self.server.hostname_label or "This computer")
        body = (_NODES_HTML.replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
                .replace("__MINE__", mine).replace("__ROWS__", rows)
                .replace("__SC_VERSION__", version.identity_label())
                .replace("<!--SC_DEMO-->", _demo_badge()))
        return self._send(200, body.encode("utf-8"), content_type="text/html; charset=utf-8")

    def _mesh_file(self, path: str, *, head: bool) -> None:
        """Ranged media bytes by content key, served locally or proxied (#422)."""
        files = getattr(self.server, "mesh_files", None)
        key = mesh_files.key_from_path(path)
        if files is None or key is None:
            return self._error(404, "That media is not available right now")

        def write_headers(status: int, headers: dict) -> None:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

        try:
            files.serve(self, key, head=head, write_headers=write_headers)
        except portal_media.MediaError as exc:
            return self._exception_error(exc)
        self.close_connection = True

    def _libraries(self) -> None:
        """Libraries on the network: nodes and their shared folders, browsable by path (#413)."""
        if not self._authorized(self.path, "GET"):
            return
        browser = getattr(self.server, "library_browser", None)
        if browser is None:
            return self._send(200, {"origins": []})
        parts = urlsplit(self.path)
        rest = parts.path[len("/api/libraries"):].strip("/")
        if not rest:
            return self._send(200, browser.libraries())
        origin, _, folder = rest.partition("/")
        query = parse_qs(parts.query)
        try:
            result = browser.browse(unquote(origin), unquote(folder),
                                    (query.get("path") or [""])[0],
                                    (query.get("cursor") or [None])[0])
        except ValueError:
            return self._error(400, "That folder path is not valid.")
        if result is None:
            return self._error(404, "That library isn't available right now.")
        return self._send(200, result)

    def _room_payload(self, participant_id: str, *, host: bool = False) -> dict:
        """The authenticated status document shared by /api/status and /api/events."""
        try:
            if self.server.status_snapshot is None:
                state = self.server.dispatch("status", {})
            else:
                state = self.server.status_snapshot()
                if state is None:
                    raise PortalRequestError(503, "Status snapshot is not ready")
        except Exception as exc:  # noqa: BLE001 - any status failure becomes a 503 not-ready
            raise PortalRequestError(503, "SmoothCast is not ready to report playback state") from exc
        queue = state.get("queue") if isinstance(state.get("queue"), list) else []
        live_ids: set[str] = set()
        merged = []
        for entry in queue:
            if not isinstance(entry, dict):
                continue
            item_id = entry.get("id")
            if not isinstance(item_id, str) or not item_id:
                continue
            live_ids.add(item_id)
            item = dict(entry)
            voters = self.server.room.votes.get(item_id, set())
            item["votes"] = len(voters)
            item["voted"] = participant_id in voters
            merged.append(item)
        self.server.queue_ids = live_ids
        self.server.room.remember({m["id"]: m.get("title") for m in merged})
        self.server.room.prune(live_ids)
        state["queue"] = merged
        uploads = self.server.uploads
        state["room_transfers"] = uploads.room_transfers() if uploads is not None else []
        state["room"] = self.server.room.snapshot(participant_id)
        state["room"]["can_rename"] = host
        feed = getattr(self.server, "activity_feed", None)
        if feed is None:
            feed = self.server.activity_feed = activity_feed.ActivityFeed()
        feed.observe({"title": state.get("title"), "state": state.get("state"),
                      "recovery": state.get("recovery"), "transfers": state["room_transfers"]})
        state["activity"] = feed.snapshot()[-25:]
        jobs = self.server.link_jobs
        state["link_capabilities"] = jobs.capabilities() if jobs is not None else {"youtube": False, "magnet": False}
        discovery = jobs if jobs is not None else getattr(self.server, "link_readiness_provider", None)
        state["link_search_available"] = (discovery.search_available() if discovery is not None
                                          and callable(getattr(discovery, "search_available", None))
                                          else bool(state["link_capabilities"].get("youtube")))
        state["magnet_search_available"] = bool(discovery is not None
            and callable(getattr(discovery, "magnet_search_available", None)) and discovery.magnet_search_available())
        state["link_storage_available"] = jobs.storage_available() if jobs is not None else None
        provider = getattr(self.server, "link_readiness_provider", None)
        if provider is not None:
            # Only fixed prerequisite flags, never executable paths or environment values.
            state["link_owner_enabled"] = {kind: kind in provider.kinds for kind in ("youtube", "magnet")}
            # Fixed prerequisite flags, not paths or environment values.
            state["link_local_prerequisites"] = {
                kind: {"engine": bool(provider.tools.get(kind)),
                       "probe": bool(provider.probe),
                       "isolation": bool(provider.launcher)}
                for kind in ("youtube", "magnet")
            }
        state["link_jobs"] = jobs.snapshot(self.server._session_key(self._cookie_token() or "")) if jobs is not None else []
        activity = getattr(self.server, "mesh_acquisition_activity", None)
        state["mesh_link_activity"] = (activity.snapshot() if activity is not None else
                                       {"available": False, "nodes": [], "omitted_jobs": 0})
        directory = self.server.peer_directory
        state["screens"] = self.server.screens.snapshot()
        state["peers"] = directory.snapshot() if directory is not None else []
        state["peer_discovery_available"] = directory is not None
        return {"ok": True, "state": state, "build": page_build(),
                "client_schema": CLIENT_SCHEMA, "stream_epoch": self.server.room_events.epoch}

    def _event_key(self) -> tuple | None:
        """Cheap change detector over the published snapshot; ignores the moving playhead."""
        peeked = self.server.status_peek() if self.server.status_peek is not None else None
        uploads = self.server.uploads
        transfers = tuple(tuple(row.values()) for row in uploads.room_transfers()) if uploads is not None else ()
        # PublishedStatus.peek returns a detached, immutable-by-contract tree.
        # Compare complete queue rows rather than re-projecting every item on
        # every client tick; contributor and media metadata changes matter too.
        state = peeked[1] if peeked is not None else {}
        items = state.get("queue")
        fields = tuple(state.get(k) for k in (
            "title", "state", "receiver", "duration", "volume", "can_seek", "active", "busy",
            "session_id", "revision", "queue_revision", "queue_total", "music_autogain",
            "preview_id", "can_preview",
            "can_delay_subtitles", "can_toggle_subtitles",
            "length_label", "media_size", "media_details", "media_kind",
            "preparing", "cast_feedback", "library_copies",
            "can_stop", "can_play_pause", "audio_tracks", "selected_audio_track",
            "can_select_audio_track", "subtitle_tracks", "selected_subtitle_track",
            "can_select_subtitle_track", "picture", "picture_bounds",
            "can_adjust_picture", "accent"))
        rec = state.get("recovery")
        recovery = (rec.get("stage"), rec.get("detail")) if isinstance(rec, dict) else None
        jobs = self.server.link_jobs
        activity = getattr(self.server, "mesh_acquisition_activity", None)
        return (fields, recovery, items, self.server.room.seq, jobs.revision() if jobs is not None else 0,
                activity.revision() if activity is not None else 0, transfers)

    def _events(self) -> None:
        """GET /api/events: server-sent room state, one event per change (#316 slice 1)."""
        if not self._authorized("/api/events", "GET"):
            return
        session_token = self._cookie_token()
        participant_id = self.server.session_participant(session_token)
        if participant_id is None:
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
        if not self.server.acquire_event_stream(participant_id):
            return self._send(429, {"ok": False, "error": "Too many room streams are open. Close one and retry.",
                                    "code": "room.rate_limited"}, extra_headers={"Retry-After": "5"})
        key = self._event_key()
        try:
            is_host = self.server.session_is_host(session_token)
            first = self._room_payload(participant_id, host=is_host)
        except PortalRequestError as exc:
            self.server.release_event_stream(participant_id)
            return self._error(exc.status, exc.message)
        # Last-Event-ID is an untrusted hint; authentication has already passed.
        # Replay is scoped to the participant, then a full current snapshot
        # reconciles any changes made during the disconnected interval.
        replay, resync = self.server.room_events.replay(
            participant_id, self.headers.get("Last-Event-ID"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        clock, server = self.server.clock, self.server
        last_write = last_state = clock()
        payload = first
        try:
            for frame in replay:
                self.wfile.write(frame)
            if replay:
                self.wfile.flush()
            while True:
                if payload is not None:
                    self.wfile.write(server.room_events.publish(
                        participant_id, payload, resync=resync))
                    resync = None
                    self.wfile.flush()
                    last_write = last_state = clock()
                    payload = None
                if server.stopping.wait(EVENT_POLL_SECONDS):
                    return
                if server.session_participant(self._cookie_token()) is None:
                    return
                now = clock()
                current = self._event_key()
                if current != key or now - last_state >= EVENT_RESEND_SECONDS:
                    try:
                        payload = self._room_payload(participant_id, host=is_host)
                        key = current
                    except PortalRequestError:
                        pass
                elif now - last_write >= EVENT_PING_SECONDS:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_write = now
        except (OSError, ValueError):
            pass
        finally:
            server.release_event_stream(participant_id)

    def _search_stream(self) -> None:
        """Server-sent events: cached results at once, late origins as they answer."""
        if not self._authorized("/api/search/stream", "GET"):
            return
        stream = getattr(self.server, "library_search_stream", None)
        text = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0]
        if not text.strip():
            return self._error(400, "Type something to search.")
        if stream is None:
            return self._error(404, "House search is not enabled")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for event, payload in stream(text, 50):
                self.wfile.write(f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (OSError, ValueError):
            pass
        self.close_connection = True

    def _search(self) -> None:
        """GET /api/search?q=&limit=&cursor= over the local library (#409)."""
        if not self._authorized("/api/search", "GET"):
            return
        if self._throttle("read"):
            return
        engine = getattr(self.server, "library_search", None)
        query = parse_qs(urlsplit(self.path).query)
        text = (query.get("q") or [""])[0]
        if not text.strip():
            return self._error(400, "Type something to search.")
        if engine is None:
            return self._send(200, {"q": text[:200], "partial": False, "groups": [], "next": None})
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except ValueError:
            limit = 50
        cursor = (query.get("cursor") or [None])[0]
        try:
            return self._send(200, engine(text, limit, cursor))
        except Exception:  # noqa: BLE001 - search failure becomes a 503
            return self._error(503, "Search is unavailable right now.")

    def _body(self, *, allow_queue_batch: bool = False) -> dict:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or "0")
        except ValueError as exc:
            raise PortalRequestError(400, "Request could not be read. Retry the action.") from exc
        if length < 0:
            raise PortalRequestError(400, "Request could not be read. Retry the action.")
        if length > (16_384 if allow_queue_batch else MAX_BODY):
            raise PortalRequestError(413, "Request is too large")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8") if length else "{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise PortalRequestError(400, "Request must be JSON") from exc
        if not isinstance(value, dict):
            raise PortalRequestError(400, "Request must be a JSON object")
        if length > MAX_BODY and not (
                allow_queue_batch and value.get("action") in ("queue_move", "queue_remove")
                and "ids" in value):
            raise PortalRequestError(413, "Request is too large")
        return value

    def _cookie_token(self) -> str | None:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "sc_portal_session":
                return value
        return None

    def _path(self) -> str:
        try:
            return urlsplit(self.path).path
        except ValueError:
            return ""

    def _authenticated(self, *, csrf: bool = False) -> bool:
        if not self._safe_origin(required=csrf):
            return False
        expected = self.server.session_csrf(self._cookie_token())
        if expected is None:
            return False
        # Any valid authenticated request is activity, including upload chunks
        # and media status reads from a client whose regular roster poll paused.
        if self.server.session_participant(self._cookie_token()) is None:
            return False
        if csrf:
            supplied = self.headers.get("X-CSRF-Token", "")
            return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
        return True

    def _authorized(self, path: str, method: str, *, csrf: bool = False) -> bool:
        """Authorize a request against the route's declared capability.

        Combines authentication (session cookie + CSRF when required) with the
        capability check from ``src/api_spec.py``. Every authenticated participant
        on the trusted home LAN holds every capability; the check is enforced at
        dispatch so a future role model can restrict per-participant access.
        Returns True when authorized; sends 401/403 and returns False otherwise.
        """
        if not self._authenticated(csrf=csrf):
            self._session_rejected(csrf)
            return False
        capability = api_spec.required_capability(path, method)
        if capability is not None:
            participant = self.server.session_participant(self._cookie_token())
            if participant is None:
                self._session_rejected(csrf)
                return False
            if capability not in self.server.participant_capabilities(
                    participant, host=self.server.session_is_host(self._cookie_token())):
                self._error(403, f"This action requires the {capability} capability",
                            code="portal.missing_capability")
                return False
        return True

    def _session_rejected(self, csrf: bool) -> None:
        # Reads keep 401; a rejected mutation tells the guest to rejoin (403),
        # as every route did before central authorization (#702).
        if csrf:
            self._error(403, guest_messages.SESSION_ENDED)
        else:
            self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)

    def _throttle(self, route_class: str) -> bool:
        """Bound authenticated traffic; internal desktop callbacks bypass HTTP."""
        participant = self.server.session_participant(self._cookie_token())
        if participant is None:
            self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            return True
        delay = self.server.request_limiter.retry_after(participant, route_class)
        if delay <= 0:
            return False
        self._send(
            429, {"ok": False, "error": "Too many room requests. Try again shortly.",
                  "code": "room.rate_limited"},
            extra_headers={"Retry-After": str(max(1, math.ceil(delay)))},
        )
        return True

    def _client_compatible(self) -> bool:
        """Reject stale browser writes before mutation or GTK dispatch."""
        schema = self.headers.get("X-SmoothCast-Client-Schema")
        build = self.headers.get("X-SmoothCast-Client-Build")
        # Older headless/CLI integrations omit Fetch Metadata. An old browser
        # tab, however, sends Sec-Fetch-Mode and must reload before mutating.
        browser_fetch = bool(self.headers.get("Sec-Fetch-Mode"))
        if schema is None and build is None and not browser_fetch:
            return True
        if schema == str(CLIENT_SCHEMA) and build == page_build():
            return True
        self._error(
            409, "SmoothCast was updated. Reload this page to continue.",
            code="client_reload_required",
            build=page_build(), client_schema=CLIENT_SCHEMA,
        )
        return False

    def _public_page(self) -> None:
        page = _page(room_name=self.server.room.name, pin_required=self.server.pin_required)
        return self._send(200, page, content_type="text/html; charset=utf-8")

    def _public_config(self) -> None:
        return self._send(200, {"pin_required": self.server.pin_required,
                                "name": self.server.hostname_label,
                                "build": page_build(), "client_schema": CLIENT_SCHEMA})

    _PUBLIC_GET = {
        "page": _public_page,
        "nodes_page": lambda self: self._nodes_page(),
        "openapi": lambda self: self._send(200, api_spec.spec()),
        "silence": lambda self: self._send(200, SILENT_WAV, content_type="audio/wav"),
        "config": _public_config,
    }

    def _get_session(self) -> None:
        resumed = self.server.resume_session(self._cookie_token())
        if resumed is None:
            # The stream epoch is new per server run, so a tab can tell a restart from an expiry (#2279).
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA,
                               stream_epoch=self.server.room_events.epoch)
        if self._throttle("read"):
            return
        csrf, participant = resumed
        return self._send(200, {
            "ok": True, "csrf": csrf,
            "participant": participant.public(self.server.clock()),
            "room": {"name": self.server.room.name,
                     "can_rename": self.server.session_is_host(self._cookie_token())},
            "build": page_build(), "client_schema": CLIENT_SCHEMA,
        })

    def _get_status(self) -> None:
        if not self._authorized("/api/status", "GET"):
            return
        if self._throttle("read"):
            return
        session_token = self._cookie_token()
        participant_id = self.server.session_participant(session_token)
        if participant_id is None:
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
        try:
            payload = self._room_payload(
                participant_id, host=self.server.session_is_host(session_token))
        except PortalRequestError as exc:
            return self._error(exc.status, exc.message)
        return self._send(200, payload)

    def _get_host_settings(self) -> None:
        if not self._authorized("/api/settings", "GET"):
            return
        if self._throttle("read"):
            return
        token = self._cookie_token()
        try:
            result = self.server.dispatch("settings_read", {
                "_portal_auth_key": self.server._session_key(token or ""),
            })
        except PortalRequestError as exc:
            return self._exception_error(exc)
        if not isinstance(result, dict):
            return self._error(503, "Host appearance settings are unavailable")
        uploads = getattr(self.server, "uploads", None)
        upload_root = getattr(uploads, "root", None)
        if upload_root is not None:
            result = {**result, "storage_folder": str(upload_root)}
        return self._send(200, {"ok": True, "settings": result})

    def _get_magnet_settings(self) -> None:
        if not self._authorized("/api/settings/magnets", "GET") or self._throttle("read"):
            return
        return self._send(200, {"ok": True, **magnet_sources.settings_snapshot()})

    _ROUTED_GET = {
        "libraries": lambda self, path: self._libraries(),
        "search_stream": lambda self, path: self._search_stream(),
        "search": lambda self, path: self._search(),
        "mesh_library": lambda self, path: self._mesh_library(path),
        "mesh_file": lambda self, path: self._mesh_file(path, head=False),
        "session": lambda self, path: self._get_session(),
        "settings": lambda self, path: self._get_host_settings(),
        "magnet_settings": lambda self, path: self._get_magnet_settings(),
        "status": lambda self, path: self._get_status(),
        "pool": lambda self, path: self._pool_read(path),
        "network": lambda self, path: self._pool_read(path),
    }

    def _pool_read(self, path: str) -> None:
        """Media pool and network facts for paired room members (#2093)."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        portal_pool.get(self, path)

    def do_GET(self) -> None:  # noqa: N802
        path = self._path()
        if not self._safe_origin(required=False):
            return self._error(400, "Invalid host")
        public = portal_routing.match("GET", path)
        if public is not None and not public.auth and not public.prefix:
            handler = self._PUBLIC_GET.get(public.handler)
            if handler is not None:
                return handler(self)
        if portal_browser_ranges.route(self, "GET", path):
            return
        if portal_screens_http.route(self, "GET", path):
            return
        if portal_update_http.route(self, "GET", path):
            return
        if portal_mesh_http.route(self, "GET", path):
            return
        route = portal_routing.match("GET", path)
        handler = self._ROUTED_GET.get(route.handler) if route is not None else None
        if handler is not None:
            return handler(self, path)
        if path == "/api/events":
            return self._events()
        upload_id = self._upload_route(path)
        if upload_id:
            if not self._authorized(path, "GET"):
                return
            if self._throttle("upload"):
                return
            if self.server.uploads is None:
                return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
            try:
                return self._send(200, {"ok": True, **self.server.uploads.status(
                    self._cookie_token() or "", upload_id)})
            except portal_uploads.UploadError as exc:
                return self._exception_error(exc)
        return self._error(404, "Not found")

    def do_POST(self) -> None:  # noqa: N802
        if not self._safe_origin(required=True):
            return self._error(403, guest_messages.WRONG_ORIGIN)
        path = self._path()
        route = portal_routing.match("POST", path)
        if route is None:
            return self._error(404, "Not found")
        handler_name = route.handler
        if handler_name == "preview":
            portal_preview.route(self, "POST", path)
            return
        if (handler_name in {"login", "action", "profile", "room_rename", "room_access", "host_receivers", "settings_update",
                             "link_jobs", "link_jobs_cancel", "link_jobs_retry", "magnet_settings_update",
                             "search_youtube", "search_magnets"}
                or path.startswith("/api/uploads")) and not self._client_compatible():
            return
        # The route declaration is the policy source for local POST handlers.
        # Delegated modules retain their own guard until they accept this boundary.
        delegated_guards = {"update_apply", "screen_create", "screen_command"}
        if route.auth and handler_name not in delegated_guards:
            if not self._authorized(path, "POST", csrf=route.csrf):
                return
        if route.throttle and self._throttle(route.throttle):
            return
        if handler_name == "update_apply" and portal_update_http.route(self, "POST", path):
            return
        if handler_name in {"screen_create", "screen_command"} and portal_screens_http.route(self, "POST", path):
            return  # parses its own body; must run before the generic parse
        if handler_name == "upload_target":
            try:
                self._body()
                target = self.server.dispatch("upload_target", {
                    "_portal_auth_key": self.server._session_key(self._cookie_token() or ""),
                })
                return self._send(200, {"ok": True, **target})
            except PortalRequestError as exc:
                return self._exception_error(exc)
        if handler_name == "upload_announce":
            try:
                if self.server.uploads is None:
                    return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
                body = self._body()
                count = self.server.uploads.announce(self._cookie_token() or "", body.get("files"))
                return self._send(200, {"ok": True, "announced": count})
            except (PortalRequestError, portal_uploads.UploadError) as exc:
                return self._exception_error(exc)
        if handler_name == "upload":
            try:
                if self.server.uploads is None:
                    return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
                body = self._body()
                token = self._cookie_token() or ""
                queue_only = bool(body.get("queue", True))
                cast_target = body.get("cast_target")
                if cast_target is not None and not queue_only:
                    if not isinstance(cast_target, str) or not re.fullmatch(r"[0-9a-f]{64}", cast_target):
                        raise PortalRequestError(400, "Invalid casting target confirmation")
                    target = self.server.dispatch("upload_target", {
                        "_portal_auth_key": self.server._session_key(token),
                    })
                    if target.get("target_id") != cast_target:
                        raise PortalRequestError(409, "Casting target changed. Confirm the current receiver again.")
                bi, bt = body.get("batch_index"), body.get("batch_total")
                batch = (bi, bt) if type(bi) is int and type(bt) is int else None
                created = self.server.uploads.create(
                    token, body.get("name"), body.get("size"),
                    self.client_address[0], queue_only=queue_only, cast_target=cast_target if not queue_only else None,
                    batch=batch, supersede_pending=bool(cast_target and not queue_only))
                key = self.server._session_key(token)
                if not self.server.session_key_active(key):
                    self.server.uploads.revoke_owner_keys({key})
                    return self._error(403, guest_messages.ACCESS_REMOVED)
                portal_pool.note_started(self.server, created.get("id"), token)
            except PortalRequestError as exc:
                return self._exception_error(exc)
            except portal_uploads.UploadError as exc:
                return self._exception_error(exc)
            except OSError as exc:
                return self._upload_storage_error(exc, "prepare")
            return self._send(201, {"ok": True, **created})
        upload_id = self._upload_complete_route(path) if handler_name == "upload_complete" else None
        if upload_id:
            try:
                if self.server.uploads is None:
                    return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
                body = self._body()
                try:
                    default_queue = self.server.uploads.is_queue_only(
                        self._cookie_token() or "", upload_id)
                except portal_uploads.UploadError:
                    default_queue = True
                queue_only = default_queue or bool(body.get("queue", default_queue))
                token = self._cookie_token() or ""
                key = self.server._session_key(token)
                media_path, name, dispatch = self.server.uploads.finalize(
                    token, upload_id, queue_only=queue_only)
                # A newer confirmation may have superseded the reservation
                # before finalize acquired the upload lock. After finalization
                # no further reservation change is permitted.
                queue_only = queue_only or self.server.uploads.is_queue_only(token, upload_id)
                if not self.server.session_key_active(key):
                    if dispatch:
                        self.server.uploads.finish_dispatch(token, upload_id, accepted=False)
                    self.server.uploads.revoke_owner_keys({key})
                    return self._error(403, guest_messages.ACCESS_REMOVED)
                if dispatch:
                    try:
                        self.server.dispatch("queue_add" if queue_only else "cast_upload", {
                            "path": str(media_path), "name": name,
                            "upload_id": upload_id, "early": False,
                            "cast_target": self.server.uploads.cast_target(token, upload_id),
                            "_portal_source": "upload",
                            "client": self.client_address[0],
                            "_portal_auth_key": key,
                        })
                    except PortalRequestError:
                        self.server.uploads.finish_dispatch(
                            self._cookie_token() or "", upload_id, accepted=False)
                        raise
                    except Exception as exc:  # noqa: BLE001 - undo the dispatch bookkeeping and answer 503
                        self.server.uploads.finish_dispatch(
                            self._cookie_token() or "", upload_id, accepted=False)
                        raise PortalRequestError(503, "SmoothCast could not start this upload") from exc
                    self.server.uploads.finish_dispatch(token, upload_id, accepted=True)
                portal_pool.note_finished(self.server, upload_id, complete=True)
                message = ("Added to the shared queue." if queue_only else
                           "Upload received; playback request accepted.")
                return self._send(202, {"ok": True, "message": message, "queue_only": queue_only})
            except PortalRequestError as exc:
                return self._exception_error(exc)
            except portal_uploads.UploadError as exc:
                return self._exception_error(exc)
            except OSError as exc:
                return self._upload_storage_error(exc, "finalise")
        if not self._safe_origin(required=True):
            return self._error(403, guest_messages.WRONG_ORIGIN)
        try:
            body = self._body(allow_queue_batch=handler_name == "action")
        except PortalRequestError as exc:
            return self._exception_error(exc)
        if handler_name == "pool_action":
            return portal_pool.post(self, body)
        if handler_name == "login":
            pin = body.get("pin")
            if not isinstance(pin, str):
                pin = ""
            client = self.client_address[0]
            name = body.get("name", "Guest")
            if not isinstance(name, str):
                return self._error(400, "Your name must be text")
            token = self._cookie_token()
            previous_token = token
            resumed = self.server.resume_session(token)
            try:
                if resumed is not None:
                    csrf, participant = resumed
                    assert token is not None
                else:
                    token, csrf, participant = self.server.login(client, pin, name)
                    # The old browser cookie proves ownership of queue-only
                    # checkpoints after a process restart, but only after this
                    # request has successfully authenticated a fresh session.
                    if previous_token and self.server.uploads is not None:
                        self.server.uploads.rebind_recovered_owner(previous_token, token)
            except (portal_room.RoomError, PortalRequestError) as exc:
                return self._exception_error(exc)
            cookie = (f"sc_portal_session={token}; Path=/; HttpOnly; SameSite=Strict; "
                      f"Max-Age={SESSION_SECONDS}")
            return self._send(200, {
                "ok": True, "csrf": csrf,
                "participant": participant.public(self.server.clock()),
                "room": {**self.server.room.snapshot(participant.id),
                         "can_rename": self.server.session_is_host(token)},
                "build": page_build(), "client_schema": CLIENT_SCHEMA,
            }, cookie=cookie)
        if handler_name == "room_rename":
            name = body.get("name")
            if not isinstance(name, str) or len(name) > portal_room.MAX_NAME:
                return self._error(400, "Room name must be 40 characters or fewer")
            token = self._cookie_token()
            participant_id = self.server.session_participant(token)
            if participant_id is None:
                return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            try:
                self.server.dispatch("room_rename", {
                    "name": name, "_portal_auth_key": self.server._session_key(token or ""),
                })
            except (PortalRequestError, portal_room.RoomError) as exc:
                return self._exception_error(exc)
            except OSError:
                return self._error(500, "Could not save the room name")
            room = self.server.room.snapshot(participant_id)
            room["can_rename"] = True
            return self._send(200, {"ok": True, "room": room})
        if handler_name == "host_receivers":
            return portal_host_receivers.respond(self, body)
        if handler_name == "room_access":
            return portal_room_access.respond(self, body)
        if handler_name == "magnet_settings_update":
            try:
                body = dict(body) if isinstance(body, dict) else body
                harvested = body.pop("use_harvested_trackers", None) if isinstance(body, dict) else None
                clean = magnet_sources.validate_policy(body)
                if harvested is not None and type(harvested) is not bool:
                    raise ValueError("Harvested trackers must be on or off.")
                magnet_sources.Policy().save(clean)
                if harvested is not None and not tracker_book.Book().set_enabled(harvested):
                    raise OSError("tracker book")
            except ValueError as exc:
                return self._error(400, str(exc))
            except OSError:
                return self._error(503, "Could not save magnet discovery settings.")
            return self._send(200, {"ok": True, **magnet_sources.settings_snapshot()})
        if handler_name == "settings_update":
            try:
                key, value = settings_catalog.validate_host_setting(
                    body.get("key"), body.get("value"))
            except ValueError as exc:
                return self._error(400, str(exc))
            token = self._cookie_token()
            try:
                values = self.server.dispatch("settings_update", {
                    "key": key, "value": value,
                    "_portal_auth_key": self.server._session_key(token or ""),
                })
            except PortalRequestError as exc:
                return self._exception_error(exc)
            if not isinstance(values, dict):
                return self._error(503, "Host appearance setting could not be saved")
            return self._send(200, {"ok": True, "settings": values})
        if handler_name in {"search_magnets", "search_youtube"}:
            jobs = self.server.link_jobs
            provider = getattr(self.server, "link_readiness_provider", None)
            owner = self.server._session_key(self._cookie_token() or "")
            target = jobs if jobs is not None else provider
            search = getattr(target, handler_name, None)
            unavailable = ("Magnet discovery is unavailable in this room."
                           if handler_name == "search_magnets" else guest_messages.YOUTUBE_OFF)
            if not callable(search):
                return self._error(503, unavailable)
            def cancelled():
                return not self.server.session_key_active(owner)
            try:
                if cancelled():
                    raise link_acquisition.LinkError(403, guest_messages.ACCESS_REMOVED)
                # Read-only discovery can use a qualified HTTPS provider even
                # if there is no peer-capable or storage-backed download worker.
                results = (search(owner, body.get("q")) if jobs is not None
                           else search(body.get("q"), cancelled))
                if cancelled():
                    raise link_acquisition.LinkError(403, guest_messages.ACCESS_REMOVED)
                return self._send(200, {"results": results})
            except link_acquisition.LinkError as exc:
                return self._error(exc.status, exc.message)
        if handler_name in {"link_jobs", "link_jobs_cancel", "link_jobs_retry"}:
            jobs = self.server.link_jobs
            if jobs is None:
                return self._error(503, guest_messages.LINK_DOWNLOADS_OFF)
            owner = self.server._session_key(self._cookie_token() or "")
            try:
                if handler_name == "link_jobs_cancel":
                    jobs.cancel(owner, body.get("id"))
                    return self._send(202, {"ok": True, "message": "Cancellation requested"})
                if handler_name == "link_jobs_retry":
                    job_id = jobs.retry(owner, body.get("id"))
                    return self._send(202, {"ok": True, "id": job_id,
                                            "message": "Retry accepted; Up Next updates when the media is ready"})
                if body.get("authorised") is not True:
                    return self._error(400, "Confirm that you are authorised to download this media")
                job_id = jobs.submit(owner, body.get("url"), body.get("request_id"))
                return self._send(202, {"ok": True, "id": job_id,
                                        "message": "Download accepted; Up Next updates when the media is ready"})
            except link_acquisition.LinkError as exc:
                return self._error(exc.status, exc.message)
        if handler_name == "profile":
            name = body.get("name")
            if not isinstance(name, str):
                return self._error(400, "Your name must be text")
            participant_id = self.server.session_participant(self._cookie_token())
            if participant_id is None:
                return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            try:
                participant = self.server.room.rename(participant_id, name)
            except portal_room.RoomError as exc:
                return self._exception_error(exc)
            return self._send(200, {"ok": True,
                                    "participant": participant.public(self.server.clock())})
        if handler_name == "action":
            action = body.get("action")
            envelope: portal_commands.MutationEnvelope | None = None
            participant_id: str | None = None
            try:
                envelope = portal_commands.parse_envelope(body)
                participant_id = self.server.session_participant(self._cookie_token())
                if participant_id is None:
                    return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
                if envelope is None:
                    if not isinstance(action, str) or action not in actions.WEB_ACTIONS:
                        return self._error(400, "Unsupported action")
                    if action == "queue_add_key" and not (
                            isinstance(body.get("key"), str)
                            and re.fullmatch(r"qh:[0-9a-f]{32}", body["key"])):
                        return self._error(400, "That search result is not valid")
                    participant_id = self.server.session_participant(self._cookie_token())
                    if participant_id is None:
                        return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
                    if action in {"queue_play", "queue_vote"}:
                        item_id = body.get("id")
                        if not isinstance(item_id, str) or item_id not in self.server.queue_ids:
                            return self._error(
                                404, "That queue item is no longer here", code="room.queue_item_gone")
                    if action == "queue_vote":
                        value = body.get("value")
                        if not isinstance(value, bool):
                            return self._error(400, "Vote must be true or false")
                        try:
                            with command_trace.scope("portal", "queue_vote"):
                                command_trace.stage("dispatched")
                                result = self.server.room.vote(participant_id, body["id"], value)
                        except portal_room.RoomError as exc:
                            return self._exception_error(exc)
                        return self._send(202, {"ok": True, "message": "Vote saved",
                                                "vote": result})
                    queue_reply = None
                    if action in {"queue_remove", "queue_move", "queue_next", "queue_clear",
                                  "queue_add_key"}:
                        queue_reply = portal_queue_http.dispatch_queue_edit(
                            self.server, participant_id, action, body,
                            session_key=self.server._session_key(self._cookie_token() or ""),
                        )
                    if queue_reply is not None:
                        if queue_reply.error_code:
                            return self._error(queue_reply.status, queue_reply.message,
                                               code=queue_reply.error_code)
                        if queue_reply.status >= 400:
                            return self._error(queue_reply.status, queue_reply.message, **(
                                {"conflict": True} if queue_reply.conflict else {}
                            ))
                        return self._send(queue_reply.status, {
                            "ok": True, "message": queue_reply.message,
                            "queue_command_id": queue_reply.queue_command_id,
                        })
                    if action in {"next", "previous", "queue_play"}:
                        try:
                            with command_trace.scope("portal", action):
                                command_trace.stage("dispatched")
                                result = self.server.dispatch(action, {
                                    **body, "_portal_auth_key": self.server._session_key(
                                        self._cookie_token() or ""),
                                })
                        except PortalRequestError as exc:
                            self.server.room.record(participant_id, "action", {
                                "action": action, "id": body.get("id"),
                                "outcome": "rejected" if exc.status < 500 else "uncertain",
                                "reason": room_activity.reason_for_status(exc.status),
                            })
                            return self._exception_error(exc)
                        except Exception:  # noqa: BLE001 - record an uncertain outcome and answer an error
                            self.server.room.record(participant_id, "action", {
                                "action": action, "outcome": "uncertain", "reason": "error",
                            })
                            return self._error(503, "SmoothCast could not accept that command")
                        self.server.room.record(participant_id, "action",
                                                {"action": action, "id": body.get("id"),
                                                 "outcome": "accepted"})
                        return self._send(202, {"ok": True, "message": result or "Command received; checking receiver state."})
                    if action == "seek":
                        value = body.get("value")
                        if isinstance(value, bool) or not isinstance(value, (float, int)):
                            return self._error(400, "Seek position must be a number")
                        if not math.isfinite(float(value)) or not 0 <= float(value) <= 24 * 60 * 60:
                            return self._error(400, guest_messages.SEEK_OUT_OF_RANGE)
                        body["value"] = float(value)
                    if action == "volume":
                        value = body.get("value")
                        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                            return self._error(400, "Volume must be from 0 to 100")
                    if action == "music_autogain" and type(body.get("value")) is not bool:
                        return self._error(400, "Music autogain must be on or off")
                    token = self._cookie_token() or ""
                    envelope = portal_commands.legacy_envelope(
                        body, self.server.fence,
                        client_id="legacy-" + self.server._session_key(token)[:40])
                receipt = self.server.commands.execute(envelope, participant_key=participant_id)
            except portal_commands.CommandError as exc:
                if envelope is not None and participant_id is not None:
                    self.server.room.record(participant_id, "action", {
                        "action": envelope.action,
                        "outcome": "uncertain" if exc.status >= 500 else "rejected",
                        "reason": room_activity.reason_for_status(exc.status),
                    }, command_id=envelope.command_id)
                extra = {}
                if exc.status == 409:
                    extra["conflict"] = True
                if exc.revision is not None:
                    extra["revision"] = exc.revision
                if exc.session_id is not None:
                    extra["session_id"] = exc.session_id
                if exc.code is not None:
                    extra["code"] = exc.code
                return self._error(exc.status, exc.message, **extra)
            if envelope is not None and participant_id is not None:
                self.server.room.record(participant_id, "action", {
                    "action": envelope.action, "outcome": "accepted",
                }, command_id=envelope.command_id)
            return self._send(202, {
                "ok": True, "message": receipt.message,
                "command_id": receipt.command_id,
                "session_id": receipt.session_id,
                "revision": receipt.revision,
            })
        return self._error(404, "Not found")

    @staticmethod
    def _upload_route(path: str) -> str | None:
        prefix = "/api/uploads/"
        if path.startswith(prefix) and "/" not in path[len(prefix):]:
            return path[len(prefix):]
        return None

    @staticmethod
    def _upload_complete_route(path: str) -> str | None:
        prefix, suffix = "/api/uploads/", "/complete"
        if path.startswith(prefix) and path.endswith(suffix):
            upload_id = path[len(prefix):-len(suffix)]
            if upload_id and "/" not in upload_id:
                return upload_id
        return None

    def do_PUT(self) -> None:  # noqa: N802
        path = self._path()
        if portal_browser_ranges.route(self, "PUT", path):
            return
        route = portal_routing.match("PUT", path)
        if route is None:
            return self._error(404, "Not found")
        if route.handler == "upload_chunk" and not self._client_compatible():
            return
        if not self._authorized(path, "PUT", csrf=route.csrf):
            return
        if route.throttle and self._throttle(route.throttle):
            return
        upload_id = self._upload_route(path) if route.handler == "upload_chunk" else None
        if not upload_id:
            return self._error(404, "Not found")
        if self.headers.get("Transfer-Encoding"):
            return self._error(400, "Chunked transfer encoding is not supported")
        raw_length = self.headers.get("Content-Length")
        if self.server.uploads is None:
            return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
        try:
            length = int(raw_length or "")
        except ValueError:
            return self._error(400, "Invalid upload chunk length")
        if length <= 0 or length > portal_uploads.CHUNK_SIZE:
            return self._error(413, f"Upload chunks must be at most {portal_uploads.CHUNK_SIZE // (1024 * 1024)} MiB")
        # A valid 8 MiB upload may take longer than an ordinary API request
        # on congested Wi-Fi; never extend the timeout for unrelated routes.
        self.connection.settimeout(UPLOAD_CHUNK_TIMEOUT)
        try:
            result = self.server.uploads.append(
                self._cookie_token() or "", upload_id,
                self.headers.get("Content-Range", ""), length, self.rfile)
            if result.get("ready_to_cast"):
                index_id = self.server.open_upload_index(
                    self._cookie_token() or "", upload_id, result["size"])
                if index_id is not None:
                    result["index_source"] = index_id
                result["early_cast_pending"] = self.server.schedule_early_cast(
                    self._cookie_token() or "", upload_id, result)
            if result.get("complete"):
                self.server.close_upload_index(upload_id)
            # The staged path is an internal dispatch detail, never part of
            # the browser's diagnostic or transfer receipt.
            result.pop("cast_path", None)
            return self._send(200, {"ok": True, **result})
        except portal_uploads.UploadError as exc:
            self.close_connection = True
            return self._exception_error(exc)
        except OSError as exc:
            return self._upload_storage_error(exc, "store")
        finally:
            self.connection.settimeout(REQUEST_TIMEOUT)

    def do_DELETE(self) -> None:  # noqa: N802
        path = self._path()
        route = portal_routing.match("DELETE", path)
        if route is None:
            return self._error(404, "Not found")
        if route.handler == "upload_cancel" and not self._client_compatible():
            return
        if route.handler == "screen_delete" and portal_screens_http.route(self, "DELETE", path):
            return
        if not self._authorized(path, "DELETE", csrf=route.csrf):
            return
        if route.throttle and self._throttle(route.throttle):
            return
        upload_id = self._upload_route(path) if route.handler == "upload_cancel" else None
        if not upload_id:
            return self._error(404, "Not found")
        if self.server.uploads is None:
            return self._error(503, guest_messages.UPLOAD_STORAGE_UNAVAILABLE)
        try:
            self.server.uploads.cancel(self._cookie_token() or "", upload_id)
            self.server.close_upload_index(upload_id)
            portal_pool.note_finished(self.server, upload_id, complete=False)
            return self._send(200, {"ok": True})
        except portal_uploads.UploadError as exc:
            return self._exception_error(exc)

    def _not_allowed(self) -> None:
        self._error(405, "Method not allowed")

    def do_HEAD(self) -> None:  # noqa: N802
        # Only authenticated media may answer HEAD; every other path stays 405.
        if not self._safe_origin(required=False):
            return self._error(400, "Invalid host")
        if self._path().startswith("/mesh/file/"):
            return self._mesh_file(self._path(), head=True)
        if not portal_screens_http.route(self, "HEAD", self._path()):
            self._not_allowed()

    do_PATCH = do_OPTIONS = _not_allowed  # noqa: N815


class Portal:
    """One-interface LAN portal with a per-run PIN and clean thread shutdown."""

    def __init__(self, bind_ip: str, dispatch: Callable, *, pin: str | None = None,
                 uploads: portal_uploads.UploadManager | None = None,
                 status_snapshot: Callable[[], dict | None] | None = None,
                 status_peek: Callable[[], tuple[int, dict] | None] | None = None,
                 name: str | None = None,
                 commands: portal_commands.CommandDispatcher | None = None,
                 fence: portal_commands.CommandFence | None = None,
                 pin_required: bool = True,
                 preferred_port: int = 0,
                 link_sources: tuple[str, ...] = ()) -> None:
        if not isinstance(bind_ip, str):
            raise PortalError("A private IPv4 address is required")
        try:
            address = ipaddress.IPv4Address(bind_ip)
        except ValueError as exc:
            raise PortalError("A private IPv4 address is required") from exc
        private_nets = (ipaddress.ip_network("10.0.0.0/8"),
                        ipaddress.ip_network("172.16.0.0/12"),
                        ipaddress.ip_network("192.168.0.0/16"))
        if not any(address in network for network in private_nets):
            raise PortalError("Refusing to host the LAN portal on a non-private interface")
        self.pin = pin or new_pin()
        if len(self.pin) != PIN_LENGTH or any(char not in PIN_DIGITS for char in self.pin):
            raise PortalError("PIN must contain six digits")
        self.name = name or friendly_name()
        if not valid_friendly_name(self.name):
            raise PortalError("Friendly name must be a short lowercase DNS label")
        self.bind_ip = str(address)
        self.uploads = uploads or portal_uploads.UploadManager()
        self.room = portal_room.PortalRoom()
        requested = preferred_room_port(preferred_port)
        self.server, self.port_fallback = bind_room_server(
            (self.bind_ip, requested), self.pin, dispatch,
            uploads=self.uploads, hostname=self.name,
            status_snapshot=status_snapshot,
            commands=commands, fence=fence,
            room=self.room, pin_required=pin_required,
        )
        self.port = int(self.server.server_address[1])
        self.server.pin_rotated = lambda value: setattr(self, "pin", value)
        self.server.status_peek = status_peek
        provider = link_acquisition.CommandProvider(link_sources)
        self.server.link_readiness_provider = provider
        if any(provider.capabilities().values()):
            def deliver(owner, path):
                # Existing authenticated GTK queue authority; never cast now.
                self.server.dispatch("queue_add", {"path": str(path), "name": path.name,
                                                   "_portal_source": "link",
                                                   "_portal_auth_key": owner})
            self.server.link_jobs = link_acquisition.LinkJobs(
                self.uploads.root / "link-acquisitions", provider, deliver,
                self.server.session_key_active)
        self.url = f"http://{self.bind_ip}:{self.port}/"
        self.friendly_url = f"http://{self.name}.local:{self.port}/"
        self._entry = None
        # Screens/QR read the live join URL so a claimed stable name is used.
        self.server.join_url = self.join_url
        self._zeroconf = None
        self._service_info = None
        self._advertise()
        self.peer_discovery_available = False
        try:
            self.peers = peer_discovery.PeerDirectory(
                self.bind_ip, self.name, self.port, zeroconf=self._zeroconf,
            )
            self.peer_discovery_available = True
        except Exception:  # noqa: BLE001 - peer discovery is optional; run without it
            self.peers = None
        self.server.peer_directory = self.peers
        self._runtime = task_runtime.shared()
        self._server_scope = self._runtime.scope()
        thread = self._runtime.spawn_daemon(
            "portal-server", self._server_scope,
            lambda _scope: self.server.serve_forever(poll_interval=0.1),
            thread_name="smoothcast-portal")
        if thread is None:
            self.server.server_close()
            if self.peers is not None:
                self.peers.close()
            self._unadvertise()
            raise RuntimeError("portal server runtime is closed")
        self.thread = thread

    def attach_entry(self, entry: object | None) -> None:
        """Point the join URL at a claimed stable entry name, or back at the numeric URL."""
        self._entry = entry

    def join_url(self) -> str:
        """The address a QR should encode: the stable entry name if claimed, else numeric."""
        entry = self._entry
        url = getattr(entry, "url", None) if entry is not None else None
        return url if isinstance(url, str) and url else self.url

    def revoke_guest(self, participant_id: str) -> int:
        """Host desktop operation: eject one participant without affecting playback."""
        return self.server.revoke_participant(participant_id)

    def end_guest_access(self) -> str:
        """Host desktop operation: invalidate every cookie and replace the PIN."""
        self.pin = self.server.revoke_all()
        return self.pin

    def _advertise(self) -> None:
        """Best-effort mDNS advertisement so the friendly name resolves."""
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            return
        zeroconf = None
        try:
            info = ServiceInfo(
                "_http._tcp.local.",
                f"SmoothCast on {self.name}._http._tcp.local.",
                addresses=[socket.inet_aton(self.bind_ip)],
                port=self.port,
                properties={"path": "/", "name": self.name},
                server=f"{self.name}.local.",
            )
            zeroconf = Zeroconf(interfaces=[self.bind_ip])
            zeroconf.register_service(info)
        except Exception:  # noqa: BLE001 - service registration is optional; close what opened
            if zeroconf is not None:
                try:
                    zeroconf.close()
                except Exception:  # noqa: BLE001 - best-effort close
                    pass
            return
        self._zeroconf = zeroconf
        self._service_info = info

    def _unadvertise(self) -> None:
        zeroconf, info = self._zeroconf, self._service_info
        self._zeroconf = self._service_info = None
        if zeroconf is None:
            return
        try:
            if info is not None:
                zeroconf.unregister_service(info)
        except Exception:  # noqa: BLE001 - best-effort unregister
            pass
        try:
            zeroconf.close()
        except Exception:  # noqa: BLE001 - best-effort close
            pass

    def stop(self) -> None:
        peers, self.peers = self.peers, None
        if peers is not None:
            peers.close()
        self._unadvertise()
        if self.thread.is_alive():
            self.server.shutdown()
        scope = getattr(self, "_server_scope", None)
        if scope is not None:
            scope.cancel()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        self.server.server_close()
        if self.server.uploads is not None:
            self.server.uploads.close()


# Fallback computer list (#591): same tokens and permanent Home control as the room.
def _demo_badge() -> str:
    """A visible DEMO marker on every page of an isolated demo host (#454), else nothing."""
    if not demo_mode.active():
        return ""
    return ('<span class="sc-demo" role="status" aria-label="Demo mode: no real receivers" '
            'style="font-size:.74rem;font-weight:700;letter-spacing:.06em;color:#fff;'
            'background:#b45309;border-radius:999px;padding:2px 9px;margin-left:6px">DEMO</span>')


_NODES_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><meta name="theme-color" content="#101722" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="#f4f7fb" media="(prefers-color-scheme: light)">
<meta name="color-scheme" content="light dark"><title>SmoothCast computers</title>
<style>/*TOKENS*/
:root{font:16px ui-rounded,"SF Pro Rounded","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}
.update-btn{margin-left:auto;min-height:44px;padding:0 16px;border-radius:999px;border:2px solid var(--accent);background:var(--bg);color:var(--accent);font-weight:750;cursor:pointer}.update-btn:disabled{opacity:.7;cursor:progress}
.app-bar{position:sticky;top:0;display:flex;align-items:center;gap:12px;height:64px;padding:0 16px;border-bottom:1px solid var(--line);background:var(--bg)}
.home-btn{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:0 18px 0 13px;border-radius:999px;background:var(--accent);color:var(--on-accent);font-weight:750;text-decoration:none}
.home-btn svg{width:22px;height:22px;fill:currentColor}
.app-bar strong{font-size:1.1rem;letter-spacing:-.02em}
.sc-version{font-size:.74rem;font-weight:650;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:2px 8px;white-space:normal;line-height:1.2;text-align:center}
main{max-width:640px;margin:auto;padding:24px 16px}
h1{font-size:clamp(1.5rem,5vw,2rem);letter-spacing:-.025em;margin:8px 0}p{color:var(--muted);line-height:1.5}
ul{list-style:none;padding:0;display:grid;gap:10px}
li a{display:flex;align-items:center;min-height:56px;padding:0 18px;border-radius:16px;border:1px solid var(--line);background:var(--card);color:var(--text);font-weight:650;text-decoration:none;overflow-wrap:anywhere}
li a:hover{border-color:var(--accent)}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
@media(max-width:560px){.app-bar{gap:8px;padding:0 12px}.home-btn{padding:0 15px 0 11px}.app-bar strong{display:none}}
@media(forced-colors:active){.home-btn{border:2px solid ButtonText}}
</style></head><body>
<header class="app-bar"><a class="home-btn" href="/" title="Back to this computer's room"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24"><path d="M12 3.2 2.6 11a1 1 0 0 0 1.3 1.5l.8-.7V20a1 1 0 0 0 1 1h4.3v-5.5h4v5.5h4.3a1 1 0 0 0 1-1v-8.2l.8.7a1 1 0 1 0 1.3-1.5z"/></svg><span>Home</span></a><strong>SmoothCast</strong><span class="sc-version" id="scVersion" aria-label="Host version __SC_VERSION__">__SC_VERSION__</span><!--SC_DEMO--></header>
<main><h1>SmoothCast in this house</h1><p>Open any computer to join its room.</p>
<ul><li><a href="/">__MINE__ (this one)</a></li>__ROWS__</ul></main></body></html>"""


_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><meta name="theme-color" content="#101722" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="#f4f7fb" media="(prefers-color-scheme: light)">
<meta name="color-scheme" content="light dark"><title>SmoothCast</title>
<style>
:root{font:16px system-ui,sans-serif;color-scheme:light dark}/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}main{max-width:760px;margin:auto;padding:20px}
h1{font-size:1.4rem;margin:.2rem 0}h2{font-size:1.05rem;margin:0 0 12px}p{color:var(--muted);margin:.35rem 0}
section{background:var(--card);border-radius:16px;padding:18px;margin:14px 0;box-shadow:0 8px 26px var(--shadow)}
label{display:block;margin:12px 0 6px}select{font:inherit;min-height:44px;max-width:100%;padding:0 10px;border-radius:10px;border:1px solid var(--border);background:var(--input);color:inherit}input,button{font:inherit;min-height:44px;border-radius:10px;border:1px solid var(--border);padding:8px 12px}
input{width:100%;color:inherit;background:var(--input)}button{background:var(--accent);color:white;border:0;font-weight:650;cursor:pointer}
#musicAutogain{width:auto;min-height:0;margin-right:8px}
dialog#shortcutsHelp{background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:14px;max-width:min(92vw,480px);width:100%;padding:20px}
dialog#shortcutsHelp::backdrop{background:var(--scrim)}
#shortcutsList{display:grid;gap:8px}
#shortcutsList li{display:flex;justify-content:space-between;gap:12px;align-items:center}
#shortcutsList kbd{border:1px solid var(--border);border-radius:6px;padding:4px 7px;white-space:nowrap}
button.secondary{background:var(--secondary);color:var(--on-secondary)}button:disabled,input:disabled{opacity:.55;cursor:default}.actions{display:flex;gap:8px;flex-wrap:wrap}
.actions button{flex:1 1 120px}.actions input{flex:1 1 160px;min-width:0}.muted{color:var(--muted)}.big{font-size:1.35rem;font-weight:700}.row{display:flex;justify-content:space-between;gap:12px}
progress{width:100%;height:10px}ul{padding-left:0;list-style:none}li{padding:4px 0;overflow-wrap:anywhere}#error{color:var(--danger);min-height:1.4em}
.participants{display:flex;flex-wrap:wrap;gap:7px;margin:4px 0 0}.person{display:flex;align-items:center;gap:6px;background:var(--input);border:1px solid var(--chip-line);border-radius:999px;padding:4px 9px 4px 4px;font-size:.82rem}.person.offline{opacity:.45}.avatar{width:24px;height:24px;border-radius:50%;display:grid;place-items:center;font-size:.68rem;font-weight:750;color:var(--avatar-text)}
.queue-item{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:center;border-top:1px solid var(--line);padding:8px 0}.queue-item:first-child{border-top:0}.queue-item strong{display:block;font-size:.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.queue-item .muted{font-size:.74rem}.queue-actions{display:flex;gap:4px;align-items:center;flex-wrap:wrap;justify-content:flex-end}.tiny{min-height:32px;padding:4px 8px;font-size:.76rem;border-radius:8px}.vote{background:var(--vote);border:1px solid var(--vote-line);color:var(--on-vote)}.vote.on{background:var(--vote-on);color:white}.activity{display:grid;gap:4px;font-size:.78rem;color:var(--muted);max-height:160px;overflow:auto}.activity .ev{display:flex;gap:7px}.activity time{color:var(--dim);white-space:nowrap}.empty{color:var(--muted);border:1px dashed var(--border);border-radius:10px;padding:12px;text-align:center}
header{padding:16px 0;border-bottom:1px solid var(--header-line)}header h1{font-size:clamp(1.6rem,5vw,2.2rem);letter-spacing:-.04em}
nav{display:flex;flex-wrap:wrap;gap:4px;margin:12px 0}nav a{display:inline-flex;align-items:center;min-height:44px;padding:0 12px;border-radius:10px;background:var(--nav);color:var(--on-nav);text-decoration:none}nav a:hover{background:var(--nav-hover)}
#login{max-width:30rem;margin:24px auto}#login button{width:100%}#pin{letter-spacing:.25em}button:not(.secondary):not(.vote){color:var(--on-accent)}
.chip{display:inline-block;margin-top:4px;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:600;background:var(--line);color:inherit;white-space:nowrap}
.queue-item.pinned{grid-template-columns:minmax(0,1fr) auto;position:relative}
.queue-item.pinned progress{grid-column:1/-1;width:100%;height:6px}
.queue-item.pinned .queue-actions{align-self:start}
.queue-item.now .chip,.queue-item.incoming[data-stage="receiving"] .chip{background:var(--accent);color:var(--on-accent)}
.queue-item.now{border-left:4px solid var(--accent);padding-left:10px}
@media(max-width:480px){.queue-item{grid-template-columns:minmax(0,1fr)}.queue-actions{justify-content:flex-start}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}@media(max-width:480px){main{padding:12px}section{padding:15px}}

/* Guest-first room layout: semantic tokens, progressive disclosure and touch-safe help. */
[hidden]{display:none!important}
main{max-width:1120px;padding:clamp(12px,3vw,28px)}
.site-mark{display:grid;place-items:center;flex:none;width:48px;height:48px;border-radius:14px;background:var(--accent);color:var(--on-accent);font-size:1.6rem;font-weight:800}
.eyebrow{font-size:.74rem;font-weight:800;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
#login{max-width:660px;margin:24px auto}
#login h2{font-size:clamp(1.4rem,4vw,1.85rem);letter-spacing:-.025em}
#login .steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;padding:0;margin:22px 0;list-style:none}
#login .steps li{background:var(--input);border:1px solid var(--line);border-radius:12px;padding:12px;min-width:0;font-size:.88rem}
.steps strong{display:block;margin-bottom:4px;color:var(--text)}
.field-hint,.section-desc{font-size:.88rem;line-height:1.5;color:var(--muted);margin:0 0 12px}
.field-hint{margin:6px 0}
#activityLog{list-style:none;margin:6px 0;padding:6px 10px;max-height:7.5em;overflow-y:auto;font:12px/1.5 ui-monospace,monospace;border:1px solid rgba(128,128,128,.35);border-radius:8px}#activityLog:empty{display:none}#activityLog li[data-level="warn"]{color:var(--warn)}#activityLog li[data-level="error"]{color:var(--danger)}#activityLog li[data-level="ok"]{color:var(--ok)}#recoveryBanner{margin:8px 0;padding:10px 12px;border-radius:10px;border:1px solid currentColor;font-weight:600}
#recoveryBanner[data-level="warn"]{color:var(--warn)}#recoveryBanner[data-level="info"]{color:var(--info)}#recoveryBanner[data-level="error"]{color:var(--danger)}
#dashboard{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
#dashboard>section,#dashboard>details,#dashboard>.welcome,#dashboard>p{margin:0;min-width:0}
#dashboard>nav,#dashboard>.welcome,#dashboard>#errorDash,#dashboard>#advancedPanel,#dashboard>#castEntry,#dashboard>#screensPanel,#dashboard>#meshPanel{grid-column:1/-1}
#dashboard nav{position:sticky;top:0;z-index:10;display:flex;flex-wrap:nowrap;overflow-x:auto;gap:6px;margin:0;padding:8px 0;background:var(--bg);scrollbar-width:thin}
#dashboard nav a{white-space:nowrap;flex:none}
.welcome{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 20px}
.welcome h2{font-size:1.2rem;margin:6px 0}
.quick-links{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.quick-links a{display:inline-flex;align-items:center;min-height:44px;padding:8px 14px;border-radius:10px;border:1px solid var(--border);text-decoration:none;color:var(--text);background:var(--input);font-weight:650}
.quick-links a:hover{background:var(--nav-hover)}
.room-link{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end;border-top:1px solid var(--line);padding-top:12px;margin-top:14px}
.room-link label{grid-column:1/-1;margin:0;font-weight:650}
.room-link input{min-width:0;margin:0;background:var(--input)}
.room-link button{white-space:nowrap;min-height:44px}
.room-link #roomLinkStatus{grid-column:1/-1;margin:0;min-height:1.2em}
@media(max-width:350px){.room-link{grid-template-columns:minmax(0,1fr)}.room-link button{width:100%}}
.room-heading{display:flex;gap:10px;justify-content:space-between;align-items:baseline;flex-wrap:wrap}
.room-heading h2{margin:0 0 9px}
#dashboard section{scroll-margin-top:78px}
#playback .actions button{min-height:52px}
#playback #title{overflow-wrap:anywhere}
#playback #volume{margin-top:5px}
#findPanel .find-intro{display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap}
#findPanel .find-intro h2{margin:0}
#findPanel .find-search{background:var(--input);border:1px solid var(--line);border-radius:16px;padding:clamp(12px,2.5vw,22px);margin:14px 0 18px;min-width:0}
#findPanel .find-field{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px;align-items:center}
#findPanel #findInput{min-width:0;margin:0;font-size:1.05rem;min-height:48px;background:var(--card)}
#findPanel #findClear,#findPanel #findSubmit{min-height:48px;padding-inline:12px}
#findPanel .find-sources{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:8px;margin-top:12px}
#findPanel .find-source{padding:12px;border:1px solid var(--line);border-radius:12px;background:var(--card);min-width:0}
#findPanel .find-source button{width:100%;min-height:44px}
#findPanel .find-source p{margin:6px 0 0}
#findChips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
#findPanel #findChips button{min-height:44px;padding:8px 13px}
#findPanel #findChips button[aria-pressed="true"]{background:var(--accent);color:var(--on-accent)}
#findPanel .find-results-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:18px}
#findPanel .find-results-head h3{margin:0;font-size:1.1rem}
#findPanel #findStatus{margin:6px 0 12px;overflow-wrap:anywhere}
#findPanel .find-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:8px;margin:8px 0 18px}
#findPanel .find-list .queue-item{display:flex;flex-direction:column;align-items:stretch;justify-content:space-between;gap:10px;border:1px solid var(--line);border-radius:12px;padding:12px;background:var(--input);min-width:0}
#findPanel .find-list .queue-item strong{font-size:1rem;white-space:normal;overflow-wrap:anywhere;line-height:1.35}
#findPanel .find-list .queue-item .muted{font-size:.85rem;line-height:1.45}
#findPanel .find-list .queue-actions{justify-content:flex-start}
#findPanel .find-list .queue-actions button{min-height:44px;padding:8px 12px;width:100%}
#findPanel .find-list .field-hint:empty{display:none}
#findPanel #youtubeResults,#findPanel #magnetResults{grid-template-columns:1fr;gap:0;border:1px solid var(--line);border-radius:12px;overflow:hidden}
#findPanel #youtubeResults .queue-item,#findPanel #magnetResults .queue-item{flex-direction:row;align-items:center;justify-content:space-between;gap:12px;border:0;border-radius:0;border-top:1px solid var(--line);padding:8px 12px}
#findPanel #youtubeResults .queue-item:first-child,#findPanel #magnetResults>:first-child{border-top:0}
#findPanel #youtubeResults .queue-item>div:first-child,#findPanel #magnetResults .queue-item>div:first-child{min-width:0;flex:1}
#findPanel #youtubeResults .queue-actions,#findPanel #magnetResults .queue-actions{flex:0 0 auto;flex-wrap:nowrap}
#findPanel #youtubeResults .queue-actions button,#findPanel #magnetResults .queue-actions button{width:auto;min-height:40px;white-space:nowrap}
@media(max-width:520px){#findPanel #youtubeResults .queue-item,#findPanel #magnetResults .queue-item{flex-wrap:wrap}#findPanel #youtubeResults .queue-actions,#findPanel #magnetResults .queue-actions{width:100%}}
#findPanel .find-list .find-group-head{grid-column:1/-1;list-style:none;margin:8px 0 0;font-weight:700;font-size:.9rem;letter-spacing:.02em;color:var(--muted)}
#findPanel .find-availability{font-weight:650}
#findPanel #youtubeResultsPanel{box-shadow:none;margin-top:12px}
#findPanel #libraries{margin-top:16px}
#findPanel #findEmpty{padding:18px;text-align:left}
#findPanel #findEmpty p{margin:5px 0}
@media(max-width:360px){#findPanel .find-field{grid-template-columns:minmax(0,1fr)}#findPanel #findClear{width:100%}}
#findChips button[aria-pressed="true"]{outline:2px solid var(--focus);outline-offset:1px}
#queuePanel{border-top:3px solid var(--accent)}
#queuePanel .contribute{margin:0 0 16px;padding:12px;border:1px solid var(--line);border-radius:14px;background:var(--input)}
#queuePanel .contribute h3{margin:0;font-size:1.1rem}
#queuePanel .queue-add-links{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr));gap:8px;margin-top:10px}
#queuePanel .queue-add-links a{display:flex;flex-direction:column;justify-content:center;gap:3px;min-height:64px;padding:12px;border:1px solid var(--border);border-radius:12px;background:var(--card);color:var(--text);text-decoration:none;overflow-wrap:anywhere}
#queuePanel .queue-add-links a:first-child{border-color:var(--accent)}
#queuePanel .queue-add-links a:hover{background:var(--nav-hover)}
#queuePanel .queue-add-links a:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
#queuePanel .queue-add-links span{font-size:.82rem;color:var(--muted);line-height:1.4}
#queuePanel #linkAcquisition{margin-top:12px;min-width:0;box-shadow:none;border:1px solid var(--line);padding:12px}
#linkAcquisition>summary{font-weight:750;cursor:pointer;min-height:44px;align-content:center}
#linkForm{display:grid;gap:8px}#linkForm label{margin:0}#linkForm input[type="text"]{min-width:0}#linkForm button{justify-self:start;max-width:100%}
#linkForm .toggle{border-top:1px solid var(--line);padding-top:10px}#linkAvailability{margin:8px 0;overflow-wrap:anywhere}
#libraryCopiesPanel,#linkJobPanel{margin:12px 0 0;padding:10px;border:1px solid var(--line);border-radius:12px;box-shadow:none}
#libraryCopiesPanel h3,#linkJobPanel h4{margin:0 0 8px;font-size:.95rem}
#queuePanel #clearQueue{margin:8px 0 4px}
#queuePanel #queue{margin:12px 0 0}
#queuePanel .queue-actions button{min-height:44px;min-width:44px}
#queuePanel #clearQueue,#findChips .tiny{min-height:44px}
.toggle{display:flex;align-items:flex-start;gap:10px;min-height:44px;padding:8px 0}
.toggle input[type="checkbox"]{width:20px;min-height:20px;height:20px;flex:none;margin:1px 0 0;accent-color:var(--accent)}
.toggle span{flex:1;min-width:0}
.help{border-top:1px solid var(--line);margin-top:14px;padding-top:11px}
.help summary{font-weight:650;cursor:pointer;min-height:44px;display:flex;align-items:center;gap:7px;color:var(--text)}
.help summary::marker{color:var(--accent)}
.help .help-body{background:var(--input);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-top:7px;font-size:.87rem;line-height:1.55}
.help .help-body p{margin:.4rem 0}.help .help-body p:first-child{margin-top:0}.help .help-body p:last-child{margin-bottom:0}
#advancedPanel{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 20px;scroll-margin-top:78px}
#advancedPanel>h2,#localLivePanel>h2{margin:0 0 8px}
#advancedPanel>p{font-size:.88rem;margin:6px 0}
.advanced-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;margin-top:14px}
.advanced-grid>section{margin:0;box-shadow:none;border:1px solid var(--line);min-width:0}
.advanced-grid h3{font-size:1rem;margin:0 0 8px}
#dashboard #errorDash:not(:empty){background:var(--input);padding:12px;border-radius:10px}
#queuePanel #uploadCard{min-width:0;margin-top:12px;padding:12px;border:1px solid var(--line);border-radius:14px;background:var(--input);box-shadow:none}
#uploadCard #videoFile{max-width:100%}
.transfer-journey{margin:14px 0;padding:14px;border:1px solid var(--line);border-radius:14px;background:var(--input);min-width:0}
.transfer-steps{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:5px;padding:0;margin:0 0 14px;list-style:none}
.transfer-steps li{display:grid;justify-items:center;text-align:center;align-content:start;gap:6px;font-size:.69rem;line-height:1.25;color:var(--muted);min-width:0}
.stage-dot{display:grid;place-items:center;width:27px;height:27px;border:1px solid var(--line);border-radius:50%;font-weight:700;background:var(--card);color:var(--text)}
.transfer-steps li.done .stage-dot{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.transfer-steps li.active{font-weight:750;color:var(--text)}.transfer-steps li.active .stage-dot{outline:2px solid var(--focus);outline-offset:2px}
.transfer-route{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:7px;font-size:.78rem;padding:10px 6px;border-radius:10px;border:1px dashed var(--line);overflow-wrap:anywhere}
.transfer-route strong{color:var(--text)}
.transfer-meter,.transfer-stats{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.transfer-meter{margin:13px 0 7px}.transfer-stats{margin:8px 0 0;font-variant-numeric:tabular-nums;color:var(--muted);font-size:.8rem}
#uploadStatus{overflow-wrap:anywhere;min-height:1.3em}
.tech-details{margin-top:12px;border-top:1px solid var(--line);padding-top:6px}
.tech-details>summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:650;color:var(--muted)}
.transfer-live{border-top:0;margin-top:6px;padding-top:0;min-width:0}
.transfer-live h3{font-size:.95rem;margin:0 0 8px}
.transfer-live-file{font-weight:650;overflow-wrap:anywhere;margin:0 0 8px}
.transfer-live-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,145px),1fr));gap:8px;margin:0}
.transfer-live-grid div{border:1px solid var(--line);border-radius:9px;padding:8px;min-width:0}
.transfer-live-grid dt{font-size:.72rem;color:var(--muted);margin-bottom:4px}
.transfer-live-grid dd{margin:0;font-size:.84rem;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.transfer-live #transferEvents{white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto;margin:8px 0 0;font-size:.76rem;line-height:1.55;font-family:inherit;color:var(--text)}
.transfer-live details{margin-top:10px}
.transfer-live summary{cursor:pointer;font-weight:650;min-height:44px;align-content:center}
#uploadCard.drop-active{outline:3px dashed var(--focus);outline-offset:3px}
#uploadCard .upload-view-queue{display:inline-flex;align-items:center;min-height:44px;padding:9px 10px;font-weight:650;color:var(--accent);text-decoration:underline;text-underline-offset:3px}
#uploadCard .actions{align-items:center}
#queuePanel .queue-position{display:inline-block;margin-right:8px;padding:2px 7px;border-radius:7px;background:var(--input);color:var(--muted);font-variant-numeric:tabular-nums}
#queuePanel .queue-actions button[data-queue-action="play"]{background:var(--accent);color:var(--on-accent)}
#queuePanel .queue-actions button[data-queue-action="remove"]{border:1px solid var(--line)}
#queuePanel .queue-actions{justify-content:flex-start;row-gap:6px}
#queuePanel .queue-actions button{min-height:44px;padding:7px 11px;white-space:nowrap}
#queuePanel .queue-select{width:20px;height:20px;vertical-align:middle;margin:0 8px 0 0;accent-color:var(--accent)}
#queueFeedback{min-height:1.4em;padding:7px 10px;border-radius:8px;background:var(--input)}
#queuePanel #queue{display:grid;gap:8px;padding:0;list-style:none}
#queuePanel #queue > .queue-item{box-sizing:border-box;min-width:0;padding:12px;gap:10px;border:1px solid var(--border);border-radius:10px;background:var(--input)}
#queuePanel #queue > .queue-item:first-child{border-top:1px solid var(--border)}
#queuePanel #queue > .queue-item.now{border-left:4px solid var(--accent)}
#queuePanel #queue > .queue-item.incoming{border-style:dashed}
#queuePanel #queue > .queue-item strong{white-space:normal;overflow-wrap:anywhere;line-height:1.35}
#queuePanel #queue > .queue-item:not(.pinned) .queue-actions{border-top:1px solid var(--line);padding-top:8px}
#queuePanel #queue > .queue-item:not(.pinned) .chip{font-variant-numeric:tabular-nums}
@media(min-width:560px){#queuePanel .queue-item{grid-template-columns:minmax(0,1fr)}#queuePanel .queue-actions{justify-content:flex-start}}
@media(max-width:380px){.transfer-journey{padding:10px}.transfer-steps{gap:2px}.transfer-steps li{font-size:.62rem}.stage-dot{width:23px;height:23px}}

@media(min-width:820px){
  #dashboard{grid-template-columns:minmax(0,1.1fr) minmax(0,.9fr)}
  #dashboard>nav,#dashboard>.welcome,#dashboard>#errorDash,#dashboard>#advancedPanel,#dashboard>#castEntry,#dashboard>#screensPanel,#dashboard>#meshPanel{grid-column:1/-1}
  #dashboard>#playback{grid-column:1}
  #dashboard>#findPanel{grid-column:2}
  #dashboard>#queuePanel{grid-column:1/-1}
  #peoplePanel{grid-column:1/-1}
  .advanced-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:560px){
  #login .steps{grid-template-columns:1fr}
  #login .steps li{padding:9px 12px}
  .site-mark{width:42px;height:42px}
  .welcome{padding:14px}
  .actions button{flex:1 1 42%}
  #dashboard nav{margin-inline:-4px}
}

/* Ticket 591 refresh: sticky app bar with a permanent Home control, rounded system
   type, a clear surface hierarchy and Now Playing as the room's focal "screen".
   Colours come only from the tested tokens above. */
:root{--font:var(--sc-font-family);--bar-h:64px;--r-lg:var(--sc-radius-lg);--r-md:var(--sc-radius-md);--r-sm:var(--sc-radius-sm);font-family:var(--font)}
body{font-family:var(--font);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
  background:var(--bg);background-image:radial-gradient(120% 60% at 50% -10%,color-mix(in srgb,var(--accent) 14%,transparent),transparent 60%);background-attachment:fixed}
h1,h2,h3{color:var(--text);letter-spacing:-.018em;font-weight:720}
h2{font-size:1.18rem}
#elapsed,#duration,#volumeText,.transfer-stats,time{font-variant-numeric:tabular-nums}
header.app-bar{position:sticky;top:0;z-index:30;display:flex;align-items:center;gap:12px;height:var(--bar-h);
  padding:0 max(14px,env(safe-area-inset-right)) 0 max(14px,env(safe-area-inset-left));border-bottom:1px solid var(--line);
  background:var(--bg);background:color-mix(in srgb,var(--bg) 84%,transparent);-webkit-backdrop-filter:saturate(1.5) blur(16px);backdrop-filter:saturate(1.5) blur(16px)}
.home-btn{display:inline-flex;align-items:center;gap:8px;flex:none;min-height:44px;padding:0 18px 0 13px;border-radius:999px;
  background:var(--accent);color:var(--on-accent);font-weight:750;font-size:.98rem;text-decoration:none;box-shadow:0 6px 18px var(--shadow)}
.home-btn svg{width:22px;height:22px;fill:currentColor}
.home-btn:hover{filter:brightness(1.08)}.home-btn:active{transform:scale(.97)}
.brand{display:flex;align-items:center;gap:10px;flex:none}
.brand h1{margin:0;font-size:1.12rem;letter-spacing:-.02em;white-space:nowrap}
.sc-version{flex:none;font-size:.74rem;font-weight:650;font-variant-numeric:tabular-nums;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:2px 8px;white-space:normal;line-height:1.2;text-align:center}
.brand .site-mark{width:44px;height:44px;border-radius:13px;font-size:1.2rem;text-decoration:none;background:linear-gradient(135deg,var(--accent),var(--vote-on));transition:transform .12s ease,box-shadow .12s ease}
.brand .site-mark{background:var(--boot-bg)}.brand .site-mark svg{width:30px;height:30px;display:block}
@media(forced-colors:active){.brand .site-mark{border:1px solid ButtonText;background:Canvas}.brand .site-mark svg g{stroke:ButtonText}}
.brand .site-mark:hover{transform:translateY(-1px);box-shadow:0 6px 16px var(--shadow)}
.bar-now{margin-left:auto;flex:0 1 auto;display:flex;align-items:center;gap:9px;min-width:0;max-width:min(44vw,360px);min-height:44px;padding:0 15px;
  border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--text);text-decoration:none;font-size:.88rem}
.bar-now:hover{border-color:var(--accent)}
.bar-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 25%,transparent)}
.bar-now.paused .bar-dot{background:var(--dim);box-shadow:none}
.bar-now-text{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-now-label{color:var(--muted)}
#barNowTitle{font-weight:680}
main{padding-top:6px}
.site-intro:focus{outline:none}
.site-intro{scroll-margin-top:var(--bar-h)}
.site-intro{margin:14px 2px 4px;font-size:.95rem}
.site-tagline{margin:10px 2px 4px;color:var(--muted);font-size:.8rem;font-weight:600;line-height:1.4;overflow-wrap:break-word}
#dashboard nav{top:calc(var(--bar-h) + 6px);z-index:20;margin-inline:-10px;padding:8px 10px;border-radius:20px;background:var(--bg);background:color-mix(in srgb,var(--bg) 90%,transparent);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px)}
#dashboard nav a{min-height:40px;padding:0 15px;border-radius:999px;font-size:.9rem;font-weight:620;border:1px solid var(--line);background:var(--card);color:var(--on-nav)}
#dashboard nav a:hover{background:var(--nav-hover)}
#dashboard[data-room-blade="homePanel"]>:not(nav):not(#errorDash):not(#homePanel),
#dashboard[data-room-blade="queuePanel"]>:not(nav):not(#errorDash):not(#queuePanel),
#dashboard[data-room-blade="peoplePanel"]>:not(nav):not(#errorDash):not(#peoplePanel),
#dashboard[data-room-blade="screensPanel"]>:not(nav):not(#errorDash):not(#screensPanel),
#dashboard[data-room-blade="meshPanel"]>:not(nav):not(#errorDash):not(#meshPanel),
#dashboard[data-room-blade="findPanel"]>:not(nav):not(#errorDash):not(#findPanel),
#dashboard[data-room-blade="mediaPanel"]>:not(nav):not(#errorDash):not(#mediaPanel),
#dashboard[data-room-blade="advancedPanel"]>:not(nav):not(#errorDash):not(#advancedPanel){display:none}
#dashboard:not([data-room-blade])>:not(nav):not(#errorDash):not(#homePanel){display:none}
#dashboard[data-room-blade]>#findPanel,#dashboard[data-room-blade]>#advancedPanel{grid-column:1/-1}
#dashboard[data-room-blade]>#queuePanel{grid-column:1/-1}
#dashboard[data-room-blade]>#homePanel,#dashboard[data-room-blade]>#peoplePanel,#dashboard[data-room-blade]>#screensPanel,#dashboard[data-room-blade]>#meshPanel{grid-column:1/-1}
#dashboard>#mediaPanel{grid-column:1/-1}
#dashboard nav a[aria-current="page"]{border-color:var(--accent);font-weight:750}
#dashboard section,#advancedPanel{scroll-margin-top:calc(var(--bar-h) + 70px)}
section,.welcome,#advancedPanel{border-radius:var(--r-lg);border:1px solid var(--line);box-shadow:0 1px 0 color-mix(in srgb,var(--text) 6%,transparent) inset,0 14px 34px var(--shadow)}
.advanced-grid>section,.transfer-journey,.help .help-body,#login .steps li{border-radius:var(--r-md)}
input,select{border-radius:var(--r-sm)}
input:focus-visible{border-color:var(--accent)}
button{border-radius:12px;transition:filter .15s ease,transform .1s ease}
button:hover:not(:disabled){filter:brightness(1.07)}button:active:not(:disabled){transform:scale(.98)}
.tiny{border-radius:999px}
.welcome h2{font-size:1.45rem}
.quick-links a{border-radius:999px;border-color:var(--line);background:var(--card)}
.quick-links a:hover{border-color:var(--accent);background:var(--nav-hover)}
#login{border-radius:var(--r-lg)}
#login h2{font-size:clamp(1.6rem,5vw,2.1rem)}
/* The focal screen: Now Playing glows like the TV it controls. */
#playback{position:relative;overflow:hidden;padding:22px;background:var(--card);
  background-image:radial-gradient(90% 70% at 50% -20%,color-mix(in srgb,var(--accent) 26%,transparent),transparent 70%)}
#playback::before{content:"";position:absolute;inset:0 18% auto;height:2px;border-radius:2px;background:var(--accent);opacity:.85;box-shadow:0 0 22px 4px color-mix(in srgb,var(--accent) 45%,transparent)}
#playback #title{font-size:clamp(1.45rem,4.5vw,2rem);line-height:1.15;letter-spacing:-.025em;color:var(--text);margin:.4rem 0 .2rem}
#playback #receiver{font-size:.9rem}
progress{-webkit-appearance:none;appearance:none;height:8px;border:0;border-radius:999px;background:var(--input);overflow:hidden;margin-top:14px}
progress::-webkit-progress-bar{background:var(--input);border-radius:999px}
progress::-webkit-progress-value{background:var(--accent);border-radius:999px}
progress::-moz-progress-bar{background:var(--accent);border-radius:999px}
input[type="range"]{accent-color:var(--accent);background:transparent;border:0;padding:0}
#playback .actions button[data-action="play_pause"]{flex-basis:100%;min-height:56px;font-size:1.05rem;border-radius:16px}
@media(min-width:520px){#playback .actions button[data-action="play_pause"]{flex-basis:auto;flex-grow:2}}
.invite{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;align-items:center;max-width:660px;margin:0 auto 14px;padding:18px 20px}
#login:not([hidden])~.invite{margin-top:4px}
body:has(#dashboard:not([hidden])) .invite{max-width:none}
.invite h2{margin:0 0 4px;font-size:1.15rem}
.invite-how{margin:0 0 4px;color:var(--text)}
.invite .room-link{border-top:0;margin-top:10px;padding-top:0}
.invite #roomLinkStatus:empty{display:none}
.invite #roomLinkHint{margin-bottom:0}
.invite .room-link label{font-weight:600;color:var(--muted);font-size:.88rem}
.invite-qr{margin:0;display:grid;justify-items:center}
.invite-qr img{display:block;width:144px;height:144px;padding:8px;border-radius:14px;background:white;box-shadow:0 0 0 1px var(--line);image-rendering:pixelated}
.invite-qr figcaption{max-width:12rem;font-size:.85rem;color:var(--muted);text-align:center}
@media(max-width:560px){.invite{gap:12px;padding:14px}.invite-qr img{width:112px;height:112px;padding:6px}.invite #roomLinkHint{display:none}.invite .room-link{grid-template-columns:minmax(0,1fr)}.invite .room-link button{width:100%}}
@media(max-width:360px){.invite{grid-template-columns:minmax(0,1fr)}.invite-qr{justify-items:start}}
@media(max-width:560px){:root{--bar-h:60px}header.app-bar{gap:8px}.home-btn{padding:0 15px 0 11px}.brand{gap:7px;flex:1 1 auto;min-width:0}.brand h1{display:none}.sc-version{flex:0 1 auto;min-width:0;overflow-wrap:anywhere;text-align:left}.bar-now{max-width:none;padding:0 12px}.bar-now-label{display:none}}
@media(max-width:340px){.brand .site-mark{display:none}}
@media(forced-colors:active){header.app-bar{background:Canvas;backdrop-filter:none}.home-btn{border:2px solid ButtonText}#playback::before{display:none}}
@media(prefers-reduced-transparency:reduce){header.app-bar,#dashboard nav{background:var(--bg);backdrop-filter:none;-webkit-backdrop-filter:none}}
/* Ticket 624: a concise Home landing pane. It is the default room view: pick a
   device, add media, and see the queue and who is here without the full wall of
   panels. Every action is a plain anchor or button so keyboard and screen
   readers work without custom widgets. */
#homePanel{grid-column:1/-1;background:var(--card);border:1px solid var(--line);border-radius:var(--r-lg);padding:22px}
#homePanel h2{font-size:clamp(1.45rem,4.5vw,1.95rem);margin:4px 0}
#homePanel .home-lead{color:var(--text);font-size:.98rem}
.home-actions{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,215px),1fr));gap:10px;margin:16px 0 6px}
.home-action{display:flex;flex-direction:column;gap:4px;min-height:92px;padding:14px 15px;border:1px solid var(--border);border-radius:var(--r-md);background:var(--input);color:var(--text);text-decoration:none;transition:border-color .15s ease,background .15s ease,transform .1s ease}
.home-action:hover{border-color:var(--accent);background:var(--nav-hover);transform:translateY(-1px)}
.home-action:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
.home-action:active{transform:scale(.99)}
.home-icon{font-size:1.3rem;line-height:1}
.home-action strong{font-size:.98rem}
.home-action span{font-size:.8rem;color:var(--muted);line-height:1.35}
.home-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;margin-top:14px}
@media(min-width:720px){.home-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
.home-card{border:1px solid var(--line);border-radius:var(--r-md);padding:14px;background:var(--bg);min-width:0}
.home-card h3{margin:0 0 8px;font-size:1rem}
.home-device{font-size:1.08rem;font-weight:700;margin:0;overflow-wrap:anywhere}
#homePanel #castEntry{border-radius:var(--r-md);margin-top:14px;box-shadow:none;background:var(--input)}
#homePanel #playback{border-radius:var(--r-md);margin:0 0 14px;box-shadow:none;background:var(--input)}
#homePanel #quickCastCard{border-radius:var(--r-md);margin:0 0 14px;box-shadow:none;background:var(--input)}
/* Flat, compact Home: one focal player, one quick cast action and a short queue. */
#dashboard nav{backdrop-filter:none;-webkit-backdrop-filter:none;background:var(--bg);border-radius:0;gap:4px}
#dashboard nav a{min-height:44px;border-color:transparent;background:transparent;padding:0 12px}
#dashboard nav a[aria-current="page"]{background:var(--input);border-color:var(--accent)}
#homePanel{background:transparent;border:0;box-shadow:none;padding:0;min-width:0}
#homePanel>.room-heading{margin:0 0 12px;flex-wrap:wrap;gap:6px}
.home-room-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.home-room-title h2{margin:0}
#homePanel .home-lead{font-size:.84rem;color:var(--muted);margin:0}
#homePanel #quickCastCard{padding:14px 16px}
#homePanel #quickCastHeading{font-size:1rem;margin:0 0 8px}
#homePanel #playback{padding:16px;background:var(--card)}
#homePanel #playback::before{display:none}
#homePanel #playbackHeading{font-size:1rem}
#homePanel #playback .actions button[data-action="play_pause"]{min-height:44px;flex-basis:auto;flex-grow:2}
#homePanel .home-actions{grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));gap:6px;margin:10px 0}
#homePanel #quickCastCard .primary-action{min-height:52px;font-size:1rem;font-weight:750}
#homePanel #quickCastCard #homeChooseScreen{display:inline-flex;align-items:center;min-height:44px;padding:0 12px;border:1px solid var(--border);border-radius:var(--r-md);color:var(--text);font-weight:650;text-decoration:none}
#advancedPanel .settings-scope-list{display:grid;gap:6px;padding:12px 12px 12px 30px;border:1px solid var(--line);border-radius:var(--r-md);background:var(--input);color:var(--text)}
#advancedPanel .settings-scope-list li{line-height:1.45}
.preference-map{margin:10px 0;padding:12px 14px;border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card)}
.preference-map h4{margin:0 0 8px;font-size:1rem}
.preference-map h5{margin:10px 0 6px;font-size:.95rem}
.preference-map ul{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.preference-map li{display:grid;gap:2px;line-height:1.4}
.preference-map li span{color:var(--muted);font-size:.92em}
.host-setting-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.host-setting{display:grid;gap:6px;align-content:start}
.host-setting select{width:100%;min-height:40px}
#homePanel .home-action{min-height:44px;flex-direction:row;align-items:center;gap:8px;padding:9px 10px;border-color:var(--line);background:transparent;transition:none}
#homePanel .home-action:hover,#homePanel .home-action:active{transform:none}
#homePanel .home-action span:not(.home-icon){display:none}
#homePanel .home-action strong{font-size:.85rem}
#homePanel .home-icon{font-size:1rem}
#homePanel .home-grid{grid-template-columns:minmax(0,1fr);gap:8px;margin-top:10px}
#homePanel .home-card{padding:12px;background:var(--card)}
#homePanel .home-card summary{cursor:pointer;min-height:32px;font-weight:650}
#homePanel #castEntry{padding:0;margin-top:0;background:transparent;border:0}
body:has(#dashboard:not([hidden])[data-room-blade]:not([data-room-blade="homePanel"])) #roomInvite{display:none}
@media(min-width:720px){#homePanel .home-actions{grid-template-columns:repeat(4,minmax(0,1fr))}}
/* GTK parity (ticket 708): the Now Playing card is the same hero card as the desktop app. */
#playback{padding:22px;background-image:linear-gradient(160deg,color-mix(in srgb,var(--accent) 10%,transparent),transparent 48%)}
#playback #playbackHeading{color:var(--accent);font-size:.8rem;font-weight:800;letter-spacing:1px;text-transform:uppercase}
#playback #state{font-size:.85rem;font-weight:700;border-radius:99px;padding:4px 10px;background:color-mix(in srgb,currentColor 9%,transparent)}
#playback #title.big{font-size:var(--sc-type-hero);font-weight:800;line-height:1.2;overflow-wrap:anywhere}
#playback #receiver,#playback #nowDetails{font-size:.95rem}
.update-status{margin:0 0 var(--sc-space-sm);padding:6px 10px;border:1px solid var(--line);border-radius:var(--sc-radius-md);font-size:.9rem}
.update-status[data-tone=good]{border-color:var(--ok)}
.update-status[data-tone=warn]{border-color:var(--warn)}
.update-status[data-tone=bad]{border-color:var(--danger)}
.glance{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:var(--sc-space-sm);margin:0 0 var(--sc-space-md)}
.glance-tile{background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-md);min-width:0}
.glance-label{display:block;color:var(--accent);font-size:.75rem;font-weight:800;letter-spacing:1px;text-transform:uppercase;margin-bottom:4px}
.glance-tile strong{display:block;font-size:1.05rem;overflow-wrap:anywhere}
#homePanel .glance{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-bottom:10px}
#homePanel .glance-tile{padding:10px 12px}
#homePanel .glance-label{letter-spacing:.04em;margin-bottom:2px}
#homePanel .glance-tile strong,#homePanel .glance-tile a{font-size:.92rem;overflow-wrap:anywhere}
.home-workspace,.home-player-column{display:grid;gap:10px;min-width:0;align-content:start}
.home-workspace>section,.home-player-column>section{min-width:0;margin:0;box-shadow:none}
#homePanel #quickCastCard,#homePanel #playback{margin:0;padding:14px}
#homePanel #playback{background-image:none}
#homePanel #playback .actions button{min-height:44px}
/* Now Playing: one timeline, compact metadata, distinct transport and audio. */
#homePanel #playback{padding:clamp(14px,2.5vw,24px);background:var(--card);border:1px solid var(--line)}
#playback .room-heading{align-items:center;margin-bottom:14px}
#playback .room-heading h2{margin:0}
#playback #title.big{font-size:clamp(1.15rem,2.4vw,1.75rem);font-weight:750;line-height:1.25;margin:0 0 6px;letter-spacing:-.02em;overflow-wrap:anywhere}
#playback #receiver,#playback #nowDetails{font-size:.84rem;margin:4px 0}
#playback .np-timeline{margin:18px 0 14px;padding:12px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
#playback .np-time-labels{font-size:.85rem;font-variant-numeric:tabular-nums;color:var(--muted);align-items:center}
#playback #elapsed{color:var(--text);font-weight:650}
#playback #progress{margin:12px 0 6px;height:6px;display:block}
#playback #progress[hidden],#playback #seek[hidden],#playback #seekHelp[hidden]{display:none}
#playback #seek{display:block;margin:2px 0 0;min-height:44px}
#playback #seekHelp{font-size:.78rem;margin:8px 0 0}
#playback .np-transport{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
#homePanel #playback .np-transport button{min-width:0;padding:8px 4px;min-height:44px;border-radius:10px;font-size:.85rem;white-space:normal}
#homePanel #playback .np-transport button[data-action="play_pause"]{min-height:44px;font-size:.95rem;border-radius:10px}
#playback .np-secondary{margin-top:8px;display:grid;grid-template-columns:repeat(auto-fit,minmax(86px,1fr));gap:8px}
#playback .np-secondary button{min-width:0;font-size:.8rem;padding:8px 4px}
#playback .np-audio{margin-top:16px;padding-top:12px;border-top:1px solid var(--line)}
#playback .np-audio label{margin:0;font-size:.85rem;color:var(--muted)}
#playback .np-audio #volumeText{margin:0;font-size:.85rem;color:var(--text)}
#playback .np-audio #volume{margin:0}
#playback .np-diagnostics{margin-top:12px;font-size:.85rem}
#playback .np-diagnostics #activityLog{margin-top:10px}
@media(max-width:400px){#playback .np-transport{grid-template-columns:repeat(2,minmax(0,1fr))}}

#queuePanel{padding:14px;border:1px solid var(--border);border-top:3px solid var(--accent);background:var(--card)}
#queuePanel .queue-toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:8px;margin:8px 0;border:1px solid var(--line);border-radius:10px;background:var(--input)}
#queuePanel .queue-toolbar button{min-height:44px}
#queuePanel [data-queue-drag]{cursor:grab}
#queuePanel [data-queue-drag]:active{cursor:grabbing}
#queuePanel .queue-item.drag-target{outline:2px dashed var(--accent);outline-offset:-2px}
#queuePanel.drop-active{outline:3px dashed var(--accent);outline-offset:-4px}
#queuePanel .queue-transfer-summary{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px;border:1px solid var(--line);border-radius:10px;margin:8px 0}
#queuePanel .queue-transfer-summary a{display:inline-flex;align-items:center;min-height:44px}
#queuePanel #queueSelectionCount{flex:1 1 100%;font-size:.85rem;color:var(--muted)}
#queuePanel [data-queue-id]>div:first-child{display:grid;grid-template-columns:24px minmax(0,1fr);column-gap:8px;align-items:start}
#queuePanel [data-queue-id]>div:first-child>strong,#queuePanel [data-queue-id]>div:first-child>.muted,#queuePanel [data-queue-id]>div:first-child>.chip{grid-column:2}
#queuePanel [data-queue-id] .queue-select{grid-column:1;grid-row:1;margin:0;cursor:pointer}
#queuePanel #queue>.queue-item:has(.queue-select:checked){border-color:var(--accent);background:color-mix(in srgb,var(--accent) 9%,var(--input))}
#queuePanel [data-queue-id]>div:first-child>.chip{justify-self:start}
#homePanel .home-actions{grid-template-columns:repeat(2,minmax(0,1fr));margin:0;gap:6px}
#homePanel .home-action{overflow-wrap:anywhere}
#queuePanel .contribute{padding:10px;margin-bottom:10px}
#queuePanel .queue-add-links{grid-template-columns:repeat(auto-fit,minmax(min(100%,100px),1fr));margin-top:6px;gap:6px}
#queuePanel .queue-add-links a{padding:8px;min-height:44px}
#queuePanel .queue-add-links span{font-size:.75rem}
#queuePanel .section-desc{margin-bottom:6px}
/* Joined room: one compact, scan-safe invitation strip beneath its name. */
#homeInviteSlot:empty{display:none}
#homeInviteSlot .invite{max-width:none;margin:0 0 10px;padding:8px 12px;gap:12px;box-shadow:none;background:var(--input);border-radius:var(--r-md)}
#homeInviteSlot .invite h2{font-size:.9rem;margin:0 0 3px}
#homeInviteSlot .invite-how{font-size:.8rem;color:var(--muted);margin:0}
#homeInviteSlot .room-link{grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:6px;margin:4px 0 0}
#homeInviteSlot .room-link label,#homeInviteSlot #roomLinkHint{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#homeInviteSlot .room-link input{min-height:44px;font-size:.85rem}
#homeInviteSlot .room-link button{width:auto;padding-inline:12px;font-size:.85rem}
#homeInviteSlot .invite-qr img{width:88px;height:88px;padding:6px;border-radius:10px}
#homeInviteSlot .invite-qr figcaption{max-width:6rem;font-size:.75rem}
@media(max-width:360px){#homeInviteSlot .invite{grid-template-columns:minmax(0,1fr) auto;gap:8px;padding:8px}#homeInviteSlot .room-link{grid-template-columns:minmax(0,1fr)}#homeInviteSlot .room-link button{width:100%}#homeInviteSlot .invite-qr img{width:80px;height:80px}}
@media(min-width:820px){#homePanel .glance{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media(max-width:360px){#homePanel .home-actions{grid-template-columns:minmax(0,1fr)}}
/* Ticket 2088 refresh: one visual system for every pane, carrying the splash
   brand (deep navy, blue glow, gradient mark) into the room. This layer is last
   on purpose: it settles the surface, radius, button and disclosure rules that
   the earlier per-ticket layers each set differently. Colours are tokens only. */
:root{--hair:1px solid var(--line);--tint:color-mix(in srgb,var(--text) 6%,transparent);--glow-a:34%;--glow-b:26%}
@media(prefers-color-scheme:light){:root{--glow-a:10%;--glow-b:7%}}
@media(prefers-contrast:more){:root{--glow-a:0%;--glow-b:0%}}
body{background-image:radial-gradient(ellipse 75% 55% at 0% 0%,color-mix(in srgb,var(--boot-glow-from) var(--glow-a),transparent),transparent 70%),radial-gradient(ellipse 65% 50% at 100% 100%,color-mix(in srgb,var(--boot-glow-to) var(--glow-b),transparent),transparent 70%)}
/* App bar: brand first, then where playback is, then Home. */
header.app-bar{gap:10px;border-bottom:0;background:color-mix(in srgb,var(--bg) 76%,transparent)}
header.app-bar::after{content:"";position:absolute;inset:auto 0 0;height:1px;background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--accent) 60%,transparent),transparent)}
.brand{order:1;gap:11px;flex:0 1 auto;min-width:0;margin-right:auto}
.brand .site-mark{width:40px;height:40px;border-radius:12px;box-shadow:0 0 0 1px var(--line),0 6px 20px color-mix(in srgb,var(--boot-glow-to) 45%,transparent)}
.brand .site-mark svg{width:26px;height:26px}
.brand-text{display:grid;min-width:0;line-height:1.15}
.brand h1{font-size:1.16rem;font-weight:800;letter-spacing:-.045em}
.brand .sc-version{border:0;border-radius:0;padding:0;font-size:.66rem;font-weight:600;color:var(--dim);text-align:left}
.bar-now{order:2;margin-left:0;min-height:40px;background:color-mix(in srgb,var(--card) 80%,transparent)}
.home-btn{order:3;min-height:40px;padding:0 14px 0 11px;background:transparent;color:var(--text);border:var(--hair);box-shadow:none;font-size:.88rem;font-weight:650}
.home-btn svg{width:18px;height:18px}
.home-btn:hover{filter:none;border-color:var(--accent);background:var(--tint)}
/* Now Playing is already on screen in the Live pane; the chip is the way back from the others. */
body:has(#dashboard:not([data-room-blade])) #barNow,body:has(#dashboard[data-room-blade="homePanel"]) #barNow{display:none}
body:has(#dashboard:not([hidden])) .site-intro{position:absolute;width:1px;height:1px;margin:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(max-width:560px){.brand h1{display:block;font-size:1.02rem}.brand .sc-version{font-size:.58rem;overflow-wrap:normal}.home-btn{min-height:44px;width:44px;padding:0;justify-content:center}.home-btn span{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}.bar-now{max-width:34vw;min-height:44px}}
/* Section tabs: one segmented control. */
#dashboard nav{justify-self:start;max-width:100%;margin:8px 0 2px;padding:5px;gap:2px;border:var(--hair);border-radius:999px;background:color-mix(in srgb,var(--card) 86%,transparent);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);scrollbar-width:none}
#dashboard nav a{min-height:44px;padding:0 17px;border:0;border-radius:999px;font-size:.9rem;font-weight:620;color:var(--muted)}
#dashboard nav a:hover{background:var(--tint);color:var(--text)}
#dashboard nav a[aria-current="page"]{background:var(--accent);color:var(--on-accent);font-weight:720}
@media(max-width:560px){#dashboard nav{margin-inline:0;border-radius:18px}#dashboard nav a{padding:0 13px}}
@media(prefers-reduced-transparency:reduce){#dashboard nav,.bar-now{background:var(--card);backdrop-filter:none;-webkit-backdrop-filter:none}header.app-bar{background:var(--bg)}}
/* Surfaces: a pane is a card; anything inside a pane is a flat inset. */
#dashboard>section,#login,.invite{border:var(--hair);border-radius:var(--r-lg);background-color:var(--card);padding:clamp(16px,2.6vw,26px);box-shadow:0 1px 0 color-mix(in srgb,var(--text) 5%,transparent) inset,0 18px 40px var(--shadow)}
#dashboard>#queuePanel{border-top:var(--hair)}
#dashboard>#homePanel{display:grid;gap:14px;padding:0;border:0;background:transparent;box-shadow:none}
#dashboard>section section,#dashboard>section section section,#queuePanel .contribute,#queuePanel #uploadCard,#queuePanel #linkAcquisition,#findPanel .find-source,#findPanel #findEmpty,.transfer-journey,.preference-map,#advancedPanel .settings-scope-list,#queuePanel .queue-transfer-summary{border:var(--hair);border-radius:var(--r-md);background:var(--input);box-shadow:none}
#dashboard>section section{padding:14px 16px;margin:12px 0 0}
#dashboard>section section section,#dashboard #meshPanel>section,#findPanel .find-search{border:0;border-radius:0;background:transparent;padding:0}
#dashboard>section section section{border-top:var(--hair);margin-top:12px;padding-top:12px}
#dashboard>section>h2,#dashboard .room-heading h2,#findPanel .find-intro h2{font-size:1.4rem;font-weight:780;letter-spacing:-.03em}
#dashboard section h3{font-size:1rem;font-weight:720}
.empty{border:1px dashed var(--border);border-radius:var(--r-md);padding:18px}
/* Buttons: accent for the one primary action, tonal for the rest. */
button{border-radius:12px;font-weight:680}
button.secondary{background:var(--tint);color:var(--text);border:var(--hair)}
.tiny{border-radius:10px}
#findPanel #findChips button{border-radius:999px}
.quick-links a{min-height:44px;border:var(--hair);border-radius:12px;background:var(--tint);font-size:.9rem}
input[type="file"]{padding:6px}
input[type="file"]::file-selector-button{font:inherit;font-weight:650;min-height:32px;margin-right:12px;padding:6px 14px;border:0;border-radius:9px;background:var(--secondary);color:var(--on-secondary);cursor:pointer}
/* Disclosures: every "more" row looks and behaves the same. */
#dashboard details>summary,#login details>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:44px;list-style:none;cursor:pointer;font-size:.92rem;font-weight:650;color:var(--text)}
#dashboard details>summary::-webkit-details-marker,#login details>summary::-webkit-details-marker{display:none}
#dashboard details>summary::after,#login details>summary::after{content:"";flex:none;width:8px;height:8px;margin:0 6px 3px;border-right:2px solid var(--dim);border-bottom:2px solid var(--dim);transform:rotate(45deg);transition:transform .15s ease}
#dashboard details[open]>summary::after,#login details[open]>summary::after{transform:rotate(-135deg);margin-bottom:-3px}
.help{margin-top:14px;padding-top:4px;border-top:var(--hair)}
/* Live pane. */
#homePanel>*{margin:0}
#homePanel>.room-heading{margin:10px 2px 0;align-items:baseline}
#dashboard #homePanel #homeHeading{font-size:clamp(1.6rem,4vw,2.1rem);font-weight:800;letter-spacing:-.04em}
#dashboard #homePanel #glance{grid-template-columns:repeat(2,minmax(0,1fr));gap:0;margin:0;overflow:hidden;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel #glance .glance-tile{margin:-1px 0 0 -1px;padding:12px 16px;border:0;border-top:var(--hair);border-left:var(--hair);border-radius:0;background:transparent}
#homePanel .glance-label{font-size:.68rem;letter-spacing:.08em;color:var(--dim)}
@media(min-width:820px){#dashboard #homePanel #glance{grid-template-columns:repeat(4,minmax(0,1fr))}}
#homePanel .home-player-column{gap:14px}
@media(min-width:900px){#homePanel .home-player-column{grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);grid-template-rows:auto 1fr;align-items:start}#homePanel #playback{grid-row:1/3}}
#dashboard #homePanel #playback{padding:clamp(18px,3vw,30px);border:var(--hair);border-radius:var(--r-lg)}
#playback .np-timeline{margin:18px 0 12px;padding:0;border:0}
#playback #scrubPreview{margin:8px 0;font-size:.85rem}
#playback #scrubPreview[hidden],#playback #scrubFrame[hidden]{display:none}
#playback #scrubFrame{display:block;width:min(100%,320px);height:auto;max-height:180px;object-fit:contain;background:var(--input);border-radius:8px;margin:8px 0}
#playback #scrubPreviewStatus{font-size:.78rem;margin:4px 0;color:var(--muted)}
#dashboard #homePanel #playback .np-transport button{display:inline-flex;align-items:center;justify-content:center;gap:9px;min-height:52px;border-radius:14px;font-size:.9rem}
#playback .np-transport button::before{content:"";flex:none;width:13px;height:13px;background:currentColor;clip-path:polygon(12% 4%,96% 50%,12% 96%)}
#playback .np-transport button[data-action="play_pause"][title^="Pause"]::before{clip-path:polygon(8% 4%,38% 4%,38% 96%,8% 96%,8% 4%,62% 4%,92% 4%,92% 96%,62% 96%,62% 4%)}
#playback .np-transport button[data-action="stop"]::before{clip-path:inset(10% round 2px)}
#playback .np-transport button[data-action="next"]::before,#playback .np-transport button[data-action="previous"]::before{clip-path:polygon(4% 4%,66% 50%,4% 96%,4% 4%,76% 4%,96% 4%,96% 96%,76% 96%,76% 4%)}
#playback .np-transport button[data-action="previous"]::before{transform:scaleX(-1)}
#playback .np-secondary button{min-height:44px;background:transparent;font-size:.84rem}
#playback .np-audio{border-top:var(--hair)}
#dashboard #homePanel #quickCastCard{padding:16px 18px;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel #quickCastCard .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
#dashboard #homePanel #quickCastCard .primary-action{grid-column:1/-1}
#dashboard #homePanel #quickCastCard .actions a{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:6px 10px;border:var(--hair);border-radius:12px;background:var(--tint);color:var(--text);font-size:.86rem;font-weight:650;text-align:center;text-decoration:none}
#dashboard #homePanel #quickCastCard .actions a:hover{border-color:var(--accent)}
#dashboard #homePanel .home-actions .home-action{gap:10px;min-height:54px;padding:10px 12px;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel .home-actions .home-action:hover{border-color:var(--accent);background:var(--card)}
#homePanel .home-icon{display:grid;place-items:center;flex:none;width:30px;height:30px;border-radius:9px;background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
#homePanel .home-icon svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#homePanel .home-grid{margin:0}
#dashboard #homePanel>details,#dashboard #homePanel .home-card{margin:0;padding:2px 16px;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel>details[open],#dashboard #homePanel .home-card[open]{padding-bottom:14px}
#homeInviteSlot .invite{margin:0;padding:14px 16px;border:var(--hair);background:var(--card)}
/* Queue pane. */
#queuePanel .contribute{padding:14px 16px}
#queuePanel .queue-add-links a{border:var(--hair);border-radius:12px}
#queuePanel .queue-add-links a:first-child{border-color:var(--accent)}
#queuePanel #queueFeedback{padding:0;background:transparent;font-size:.84rem}
#queuePanel .queue-toolbar{padding:0;margin:12px 0;border:0;background:transparent}
#queuePanel #queueSelectionCount{flex:1 1 auto}
#queuePanel .queue-toolbar button:disabled:not(#selectVisibleQueue):not(#clearQueue){display:none}
#queuePanel #clearQueue{margin:0}
#queuePanel .queue-transfer-summary{padding:10px 16px}
#queuePanel #queue>.queue-item{padding:14px 16px;border:var(--hair);border-radius:var(--r-md)}
#queuePanel #queue>.queue-item:first-child{border-top:var(--hair)}
#queuePanel #queue>.queue-item.now{border-left:3px solid var(--accent)}
#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{border-top:0;padding-top:2px}
#queuePanel .queue-actions button{border-radius:10px}
#queuePanel .queue-actions button[data-queue-action="remove"]{margin-left:auto;background:transparent;color:var(--danger)}
#queuePanel #uploadCard,#queuePanel #linkAcquisition{padding:14px 16px}
#queuePanel #linkAcquisition{padding-block:2px}
#queuePanel #linkAcquisition[open]{padding-bottom:14px}
/* Find, Mesh and Settings. */
#findPanel .find-search{margin:14px 0 18px}
#findPanel #findInput{background:var(--input)}
#findPanel #findEmpty{border-style:solid}
#dashboard #meshPanel>section{margin-top:16px;box-shadow:none}
#dashboard #meshPanel>section>h2{font-size:1.1rem}
#advancedPanel .advanced-grid{margin:14px 0}
#advancedPanel .settings-scope-list{padding:12px 16px;list-style:none;font-size:.9rem}
.preference-map{padding:14px 16px}
/* The player below already shows the title; keep the strip to what it does not say. */
#dashboard #homePanel #glance .glance-tile:has(#glanceTitle){display:none}
@media(min-width:820px){#dashboard #homePanel #glance{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:480px){#dashboard #homePanel #glance .glance-tile:has(#glanceWhere){grid-column:1/-1}}
#dashboard #homePanel .home-card summary{min-height:44px}
.advanced-grid>section:last-child:nth-child(odd){grid-column:1/-1}
.toggle #musicAutogain{width:20px;height:20px;min-height:20px;margin:1px 0 0}
#dashboard #meshPanel .advanced-grid>section{margin:0;padding:14px 16px;border:var(--hair);border-radius:var(--r-md);background:var(--input)}
#dashboard #meshPanel .advanced-grid h3{margin:0 0 8px!important}
/* Ticket 2113: queue first with one add area and transfers last; compact power-user Settings. */
#queuePanel #queueFeedback{margin:0 0 6px}
#queuePanel #queue{margin-bottom:14px}
#queuePanel .contribute{display:grid;grid-template-columns:minmax(0,1fr);gap:8px;margin:0 0 10px;padding:12px 14px}
#queuePanel .contribute>.field-hint{display:none}
#queuePanel .contribute h3{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#queuePanel .queue-add-links{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:0;gap:8px}
#queuePanel .queue-add-links a{min-height:48px;padding:8px 12px}
#queuePanel .queue-add-links span{font-size:.74rem;line-height:1.3}
@media(max-width:560px){#queuePanel .queue-add-links span{display:none}#queuePanel .queue-add-links a{align-items:center;text-align:center;padding:8px 6px}}
/* The chooser above is the one way in; the card is the detail of that choice, not a second picker. */
#queuePanel #uploadCard{padding:12px 14px;margin:0 0 10px}
#queuePanel #uploadCard>h3,#queuePanel #uploadCard>.section-desc,#queuePanel #uploadCard>label[for="videoFile"]{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#queuePanel #uploadCard{position:relative}
#queuePanel #uploadCard #videoFile{min-height:44px;margin:0;font-size:.9rem}
#queuePanel #uploadCard #uploadSelectionHint{font-size:.76rem;line-height:1.4;margin:6px 0 0;color:var(--dim)}
#queuePanel #uploadCard #uploadSelectionSummary{margin:4px 0 0}
#queuePanel #uploadCard .toggle{margin:8px 0}
#queuePanel #uploadCard .toggle .field-hint{font-size:.76rem;line-height:1.4}
#queuePanel .transfer-journey{display:grid;grid-template-columns:minmax(0,1fr);gap:8px;padding:10px 12px;margin:8px 0}
#queuePanel .transfer-steps{display:flex;flex-wrap:wrap;gap:4px 6px;margin:0}
#queuePanel .transfer-steps li{display:inline-flex;align-items:center;gap:6px;padding:3px 10px 3px 3px;border:var(--hair);border-radius:999px;font-size:.72rem;white-space:nowrap}
#queuePanel .transfer-steps li:not(:last-child)::after{content:"";display:none}
#queuePanel .stage-dot{width:20px;height:20px;font-size:.68rem}
#queuePanel .transfer-route{justify-content:flex-start;padding:0;border:0;font-size:.76rem;color:var(--muted)}
#queuePanel .transfer-meter{margin:0}
#queuePanel .transfer-stats{margin:0}
#queuePanel .transfer-journey progress{margin:0}
#queuePanel #transferTech{margin:0}
@media(min-width:900px){
  #queuePanel .transfer-journey{grid-template-columns:minmax(0,1fr) auto;align-items:center}
  #queuePanel .transfer-journey>.transfer-meter,#queuePanel .transfer-journey>progress,#queuePanel .transfer-journey>.transfer-stats,#queuePanel .transfer-journey>#transferTech,#queuePanel .transfer-journey>#transferExplanation{grid-column:1/-1}
}
#queuePanel #uploadCard .actions{margin-top:8px}
#queuePanel #linkAcquisition{margin:0 0 10px}
#queuePanel .queue-transfer-summary{margin:0 0 4px;padding:8px 14px;gap:4px 12px}
#queuePanel .queue-transfer-summary>div{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}
#queuePanel .queue-transfer-summary strong{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#queuePanel .queue-transfer-summary p{margin:0}
/* Settings */
#advancedPanel .advanced-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:10px}
#advancedPanel .advanced-grid>section{padding:12px 14px}
#advancedPanel .advanced-grid .field-hint{font-size:.78rem;line-height:1.4}
#advancedPanel .advanced-grid .toggle{margin:6px 0}
#advancedPanel .preference-note{font-size:.8rem;color:var(--muted);margin:12px 0 6px}
#advancedPanel .preference-catalog{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:10px;align-items:start}
#advancedPanel .preference-catalog>*{margin:0;min-width:0}
#advancedPanel .preference-catalog>#hostSettingsControls,#advancedPanel .preference-catalog>#hostLocalSettings,#advancedPanel .preference-catalog>:not(.preference-map){grid-column:1/-1}
#advancedPanel .preference-map{padding:12px 14px}
#advancedPanel .preference-map>h4{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:0 0 8px}
#advancedPanel .preference-map li{font-size:.84rem}
#advancedPanel .preference-map li span{font-size:.76rem;line-height:1.4}
/* The host has the real controls, so the read-only map of the same pages would only repeat them. */
#advancedPanel .preference-catalog:has(#hostSettingsControls:not([hidden]))>section[aria-label$=" preferences"],
#advancedPanel:has(#hostSettingsControls:not([hidden])) .preference-note{display:none}
#hostSettingsControls{order:-1}
#hostSettingsControls>p:not([id]){display:none}
#hostSettingsControls>section{margin-top:14px;padding-top:12px;border-top:var(--hair)}
#hostSettingsControls>section>h4{font-size:1.02rem;font-weight:720;margin:0 0 4px;color:var(--text)}
#hostSettingsControls h5{font-size:.7rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:12px 0 4px}
#hostSettingsControls .host-setting-grid{grid-template-columns:repeat(auto-fill,minmax(min(100%,340px),1fr));gap:0 22px}
#hostSettingsControls .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,170px);gap:1px 12px;align-items:center;padding:7px 0;border-top:var(--hair);min-height:44px}
#hostSettingsControls .host-setting>strong{font-size:.88rem;font-weight:650;line-height:1.3}
#hostSettingsControls .host-setting>select,#hostSettingsControls .host-setting>input{grid-column:2;grid-row:1/3;justify-self:end;width:100%;min-height:36px;margin:0;padding:4px 8px;font-size:.86rem}
#hostSettingsControls .host-setting>input[type="checkbox"]{width:20px;height:20px;min-height:20px;padding:0;accent-color:var(--accent)}
#hostSettingsControls .host-setting>.field-hint{grid-column:1;font-size:.72rem;line-height:1.35;color:var(--dim);margin:0;display:-webkit-box;-webkit-line-clamp:1;-webkit-box-orient:vertical;overflow:hidden}
#hostSettingsControls .host-setting:hover>.field-hint,#hostSettingsControls .host-setting:focus-within>.field-hint{-webkit-line-clamp:unset;color:var(--muted)}
#queuePanel #uploadCard #videoFile::file-selector-button{display:none}
#queuePanel #uploadCard #videoFile{padding:10px 12px;cursor:pointer}
#queuePanel>.quick-links{margin:0 0 6px}
@media(min-width:1000px){#advancedPanel .advanced-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1.5fr)}#advancedPanel .advanced-grid>section{grid-column:auto!important}}
#advancedPanel #nameForm .actions,#advancedPanel #roomNameForm .actions{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px}
#advancedPanel #nameForm button,#advancedPanel #roomNameForm button{white-space:nowrap;min-height:44px;padding:0 14px}
#advancedPanel #hostStorageReadout{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;padding:10px 14px;margin:10px 0}
#advancedPanel #hostStorageReadout h3{margin:0;font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#advancedPanel #hostStorageReadout p{margin:0;font-size:.86rem;overflow-wrap:anywhere}
#hostSettingsControls .host-setting:has(>input[type="checkbox"]){grid-template-columns:minmax(0,1fr) auto}
@media(max-width:480px){#hostSettingsControls .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,140px)}}
#hostLocalSettings ul{grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:6px 22px}
/* Refresh-only first paint; no external asset or animation. */
#scBoot[hidden]{display:none}
#scBoot{position:fixed;inset:0;z-index:2147483647;display:grid;place-content:center;text-align:center;color:var(--boot-title);background:radial-gradient(ellipse at top left,var(--boot-glow-from),transparent 45%),radial-gradient(ellipse at bottom right,var(--boot-glow-to),transparent 40%),var(--boot-bg);font-family:system-ui,sans-serif}
#scBoot svg{width:clamp(76px,18vw,132px);height:auto;margin:0 auto 12px}
#scBoot strong{font-size:clamp(2rem,7vw,4rem);letter-spacing:-.045em}
#scBoot span{color:var(--boot-text);font-size:clamp(1rem,3vw,1.45rem);max-width:min(90vw,42rem);margin-inline:auto;text-wrap:balance}
html.sc-boot body>:not(#scBoot):not(script){visibility:hidden}
html.sc-boot #scBoot{visibility:visible}
</style><script id="scBootInit">
(function(){
  const nav=typeof performance.getEntriesByType==="function"?performance.getEntriesByType("navigation")[0]:null;
  if(!nav||nav.type!=="reload")return;
  document.documentElement.classList.add("sc-boot");
  const start=performance.now();
  let done=false,timer;
  window.scBootPending=()=>!done;
  window.scBootReady=()=>{
    if(done||timer)return;
    timer=setTimeout(reveal,Math.max(0,1000-(performance.now()-start)));
  };
  function reveal(){
    if(done)return;
    done=true;clearTimeout(timer);clearTimeout(watchdog);
    const splash=document.getElementById("scBoot");
    if(splash)splash.hidden=true;
    document.documentElement.classList.remove("sc-boot");
    if(window.scBootRoute)window.scBootRoute();
  }
  const watchdog=setTimeout(()=>{
    const login=document.getElementById("login"),dash=document.getElementById("dashboard"),error=document.getElementById("error");
    if(login&&dash&&dash.hidden){login.hidden=false;if(error&&!error.textContent)error.textContent="Room is taking longer than expected. Reload to retry or join again.";}
    reveal();
  },8000);
})();
</script></head><body><div id="scBoot" hidden role="status" aria-label="Loading SmoothCast">__SC_BOOT_BRAND__<strong>SmoothCast</strong><span>__SC_TAGLINE__</span></div><script id="scBootPaint">if(window.scBootPending&&window.scBootPending())document.getElementById("scBoot").hidden=false;</script><noscript><p style="margin:0;padding:14px 16px;text-align:center;font:16px/1.4 system-ui,sans-serif">SmoothCast needs JavaScript to work. Turn it on in your browser settings, then reload this page.</p></noscript><header class="app-bar" id="appBar"><a class="home-btn" id="homeButton" href="#roomTop" title="Back to the top of the room"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24"><path d="M12 3.2 2.6 11a1 1 0 0 0 1.3 1.5l.8-.7V20a1 1 0 0 0 1 1h4.3v-5.5h4v5.5h4.3a1 1 0 0 0 1-1v-8.2l.8.7a1 1 0 1 0 1.3-1.5z"/></svg><span>Home</span></a><div class="brand"><a class="site-mark" id="homeLogo" href="#roomTop" aria-label="SmoothCast home" title="SmoothCast home">__SC_HEADER_BRAND__</a><div class="brand-text"><h1>SmoothCast</h1><span class="sc-version" id="scVersion" aria-label="Host version __SC_VERSION__">__SC_VERSION__</span></div><!--SC_DEMO--></div><button type="button" class="update-btn" id="updateBtn" hidden></button><a class="bar-now" id="barNow" href="#playback" hidden><span class="bar-dot" aria-hidden="true"></span><span class="bar-now-text"><span class="bar-now-label">Now playing</span> <span id="barNowTitle"></span></span></a></header><main><p class="update-status" id="updateStatus" role="status" hidden></p><p class="site-tagline">__SC_TAGLINE__</p><p class="site-intro" id="roomTop" tabindex="-1">Watch, listen and build the queue together, on your own Wi-Fi.</p>
<div id="updateNotice" role="alert" hidden><strong>SmoothCast was updated</strong><p>Reload to reconnect safely.</p><button id="reloadNow" type="button">Reload page</button></div>
<section id="login" aria-labelledby="joinTitle"><p class="eyebrow">Welcome to the shared room</p><h2 id="joinTitle">Join the house</h2>
<p>Use your phone or computer as a remote, add your own music or films, and help choose what's next. No app, account or cloud connection needed.</p>
<ol class="steps" aria-label="How SmoothCast works"><li><strong>1. Join</strong>Enter a name so everyone knows who's here.</li><li><strong>2. Add or find</strong>Choose something from the house or upload a file.</li><li><strong>3. Share the queue</strong>Vote, move items and control the room together.</li></ol>
<form id="loginForm"><label for="name">Your display name</label><p class="field-hint" id="nameHint">Shown to others in this room. You can change it later.</p>
<input id="name" name="name" maxlength="40" autocomplete="nickname" placeholder="e.g. Sam" aria-describedby="nameHint" required>
<div id="pinRow"><label for="pin">House PIN</label><p class="field-hint" id="pinHint">Ask whoever runs SmoothCast for the six-digit House PIN shown on their computer.</p>
<input id="pin" name="pin" minlength="6" maxlength="6" inputmode="numeric" pattern="[0-9]{6}" autocomplete="one-time-code" aria-describedby="pinHint" required></div>
<p id="loginHint" class="field-hint">Your device must be on the same Wi-Fi. You only need a House PIN if one has been set.</p>
<p id="error" role="alert" aria-live="polite"></p><button type="submit">Join</button></form>
<details class="help"><summary>Room privacy and what guests can do</summary><div class="help-body"><p>Everyone who joins can control playback and contribute to the same Up Next queue. Playback actions affect the selected TV or speaker, not just your phone.</p><p>The room runs on a computer in this home, not in the cloud. Only join rooms you trust, and ask the person who runs SmoothCast if you are unsure.</p></div></details>
</section>
<section id="roomInvite" class="invite" aria-labelledby="inviteHeading"><div class="invite-text"><h2 id="inviteHeading">Invite someone</h2><p class="invite-how" id="inviteHow">Scan to join · same Wi-Fi only.</p><div class="room-link"><label for="roomLinkText">Room link</label><input id="roomLinkText" type="text" readonly aria-describedby="roomLinkHint" title="Local address guests can open in their browser"><button id="roomLinkCopy" type="button">Copy link</button><p id="roomLinkHint" class="field-hint">The link contains no PIN or account information.</p><p id="roomLinkStatus" role="status" aria-live="polite"></p></div></div><figure class="invite-qr"><img id="inviteQr" width="144" height="144" alt="QR code that opens this SmoothCast room" hidden><figcaption id="inviteQrFallback" hidden>The code isn't available right now. Send the link instead.</figcaption></figure></section>
<div id="dashboard" hidden>
__SC_ROOM_NAV__
<section id="homePanel" aria-labelledby="homeHeading">
<div class="room-heading"><div class="home-room-title"><h2 id="homeHeading" tabindex="-1">Your room</h2><a id="roomRenameLink" href="#roomNameForm" hidden>Rename</a></div><span class="home-lead"><span id="joinedAs" aria-live="polite"></span> · <a href="#nameForm">Change my display name</a></span></div>
__SC_ROOM_GLANCE__
<dialog id="subtitlesDialog" aria-labelledby="subtitlesHeading">
<h2 id="subtitlesHeading">Subtitles</h2>
<div class="actions"><button id="subtitlesToggle" type="button" disabled>Toggle captions</button></div>
<p>Adjust subtitle timing in 100 ms steps.</p>
<div class="actions"><button type="button" data-subtitle-delay="-1" disabled>Earlier</button><button type="button" data-subtitle-delay="1" disabled>Later</button><button type="button" data-subtitle-delay="0" disabled>Reset timing</button></div>
<p id="subtitleFeedback" role="status"></p>
<form method="dialog"><button type="submit" class="secondary">Done</button></form>
</dialog>
<dialog id="pictureDialog" aria-labelledby="pictureHeading">
<h2 id="pictureHeading">Picture</h2>
<p>Colour adjustments for the current film.</p>
<label for="pictureBrightness">Brightness</label><input id="pictureBrightness" type="range" step="0.05" data-picture-key="picture_brightness" disabled>
<label for="pictureContrast">Contrast</label><input id="pictureContrast" type="range" step="0.05" data-picture-key="picture_contrast" disabled>
<label for="pictureSaturation">Saturation</label><input id="pictureSaturation" type="range" step="0.05" data-picture-key="picture_saturation" disabled>
<label for="pictureHue">Hue</label><input id="pictureHue" type="range" step="5" data-picture-key="picture_hue" disabled>
<p id="pictureFeedback" role="status"></p>
<form method="dialog"><button type="submit" class="secondary">Done</button></form>
</dialog>
<div class="home-workspace"><div class="home-player-column">
<section id="playback" aria-labelledby="playbackHeading">
<div class="room-heading"><h2 id="playbackHeading" tabindex="-1">Now Playing</h2><span id="state" class="muted">—</span></div>
<p id="recoveryBanner" role="status" aria-live="polite" hidden></p><p id="title" class="big">Nothing playing</p><p id="idleHint" class="field-hint">Nothing is playing yet. Choose something under Find something to play.</p><p id="nowDetails" class="muted" hidden></p><p id="receiver">Playing on: —</p>
<figure id="livePoster" hidden></figure>__SC_LIVE_POSTER__
<div class="np-timeline">
<div class="row np-time-labels"><span id="elapsed">0:00</span><span id="duration">—</span></div>
<progress id="progress" max="1" value="0" aria-label="Playback progress"></progress>
<input id="seek" type="range" min="0" max="1" step="any" value="0" aria-label="Playback position" aria-describedby="seekHelp" title="Seek within the current film or track" disabled hidden>
<p id="seekHelp" class="field-hint">Seeking needs a connected TV or speaker and a known length.</p>
<details id="scrubPreview" hidden><summary>Frame preview</summary><canvas id="scrubFrame" width="320" height="180" role="img" aria-label="Preview of the current video" hidden></canvas><p id="scrubPreviewStatus" role="status" aria-live="polite">Move the playback position to preview a frame.</p></details>
</div>
<div class="actions np-transport" role="group" aria-label="Playback controls"><button data-action="play_pause" title="Play or pause for everyone watching this TV or speaker">Play / pause</button><button class="secondary" data-action="stop" title="Stop playing on the TV or speaker">Stop</button><button class="secondary" data-action="previous" title="Go to the previous item for everyone">Previous</button><button class="secondary" data-action="next" title="Skip to the next item for everyone">Next</button></div>
<div id="chapterRow" hidden><label for="chapterJump">Chapter</label><select id="chapterJump" disabled title="Jump to a chapter of the current film"></select></div><div id="audioTrackRow" hidden><label for="audioTrackJump">Soundtrack</label><select id="audioTrackJump" disabled title="Change the soundtrack on the current TV or speaker"></select></div><div id="subtitleTrackRow" hidden><label for="subtitleTrackJump">Subtitles</label><select id="subtitleTrackJump" disabled title="Choose an embedded subtitle track for the current film"></select></div><div class="actions np-secondary" role="group" aria-label="Fine playback controls"><button id="seekBackTen" type="button" class="secondary" disabled aria-label="Seek back 10 seconds">−10 s</button><button id="seekForwardTen" type="button" class="secondary" disabled aria-label="Seek forward 10 seconds">+10 s</button><button id="toggleMute" type="button" class="secondary" disabled>Toggle mute</button><button id="subtitlesOpen" type="button" class="secondary">Subtitles</button><button id="pictureOpen" type="button" class="secondary" disabled>Picture</button></div>
<div class="np-audio"><div class="row"><label for="volume">TV or speaker volume</label><p id="volumeText" class="muted">—</p></div><span class="field-hint" id="volumeHelp" hidden>Changes the volume on the TV or speaker, not this device.</span>
<input id="volume" type="range" min="0" max="100" value="0" aria-describedby="volumeHelp" title="Change the TV or speaker volume" disabled></div>
<details class="help np-diagnostics"><summary>Playback activity</summary><ol id="activityLog" aria-label="Activity" aria-live="off"></ol></details>
<details class="help np-diagnostics"><summary>Explain playback controls</summary><div class="help-body"><p><strong>Play / pause</strong> resumes or pauses the TV or speaker. <strong>Stop</strong> ends its current playback. <strong>Previous</strong> and <strong>Next</strong> change what everybody hears or sees.</p><p><strong>Seek</strong> changes the current position without changing the shared queue. If a control is dimmed, the TV or speaker is not ready or cannot do that.</p></div></details>
</section>
<section id="quickCastCard" aria-labelledby="quickCastHeading">
<h2 id="quickCastHeading">Cast or add media</h2>
<div class="actions"><button id="uploadCastNow" class="primary-action" type="button" aria-describedby="quickCastStatus">Choose a file to cast</button><a href="#screensPanel" id="homeChooseScreen">Choose a TV or speaker</a><a href="#uploadCard" id="quickQueueUpload">Add media to Up Next</a></div>
<p id="quickCastStatus" class="field-hint" role="status" aria-live="polite">Choose a file first. SmoothCast asks you to confirm a screen before sending it.</p>
</section>
<div class="home-actions" role="group" aria-label="Quick actions">
<a class="home-action" id="homeUpload" href="#uploadCard" title="Send a file from this phone or computer to the room"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16"/></svg></span><strong>Upload or transfer</strong><span>Send a file from this device</span></a>
<a class="home-action" id="homeYoutube" href="#queuePanel" data-home-link="youtube" title="Open the add-link box to paste a YouTube video URL"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><rect x="3" y="5" width="18" height="14" rx="4"/><path d="m10 9 5 3-5 3z"/></svg></span><strong>Cast a YouTube link</strong><span>Paste a YouTube video URL</span></a>
<a class="home-action" id="homeMagnet" href="#queuePanel" data-home-link="magnet" title="Open the add-link box to paste a magnet link"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><path d="M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1"/></svg></span><strong>Cast a magnet link</strong><span>Paste a torrent magnet link</span></a>
<a class="home-action" id="homeFind" href="#findPanel" title="Search the house libraries and YouTube"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg></span><strong>Find something</strong><span>Search the house and YouTube</span></a>
</div></div>
</div>
<div id="homeInviteSlot"></div>
<div class="home-grid">
<details class="home-card"><summary>In the room</summary><div id="homePeople" class="participants"></div><div class="quick-links"><a href="#peoplePanel">See everyone</a></div></details>
</div>
<details class="help"><summary>How the room works</summary><div class="help-body"><p><strong>1. Pick a device.</strong> SmoothCast plays on the TV or speaker selected above; use the playback controls to move it.</p><p><strong>2. Add media.</strong> Upload a file, paste a YouTube or magnet link, or find something already in the house. New items go to <strong>Up Next</strong> without interrupting what is playing.</p><p><strong>3. Share the room.</strong> Everyone here sees the same queue and can vote, reorder or remove waiting items. See who is here under <strong>In the room</strong>.</p></div></details>
<details id="castEntry" class="help"><summary id="castEntryHeading">Casting compatibility</summary><div class="help-body"><p>Use SmoothCast room controls to send media to the selected TV or speaker. Chrome’s own Cast button is not yet supported. If simultaneous Play now requests overlap, the first takes priority; other files go to Up Next.</p></div></details>
</section>

<section id="queuePanel" aria-labelledby="queueHeading"><div class="room-heading"><h2 id="queueHeading" tabindex="-1">Shared Up Next</h2><span id="queueCount" class="muted"></span></div>
<div class="quick-links"><a href="#meshPanel" id="queueMeshLink" hidden>Mesh targets</a></div>
<p id="queueFeedback" class="field-hint" role="status" aria-live="polite">Queue changes appear here once the SmoothCast computer accepts them.</p>
<div class="queue-toolbar" role="group" aria-label="Manage shared queue selection">
<span id="queueSelectionCount" role="status" aria-live="polite">No items selected</span>
<button id="selectVisibleQueue" class="secondary tiny" type="button" disabled>Select all shown</button>
<button id="clearQueueSelection" class="secondary tiny" type="button" disabled>Clear selection</button>
<button id="moveSelectedEarlier" class="secondary tiny" type="button" disabled>↑ Move selected</button>
<button id="moveSelectedLater" class="secondary tiny" type="button" disabled>↓ Move selected</button>
<button id="removeSelectedQueue" class="secondary tiny" type="button" disabled>Remove selected (0)</button>
<button id="clearQueue" class="secondary tiny" type="button" title="Remove waiting items without stopping what is playing" disabled>Clear Up Next</button>
</div>
<ul id="queue" aria-label="Shared Up Next queue" tabindex="-1"><li class="empty">Up Next is empty. Find something to play and add it; everyone in the room will see it.</li></ul>
<section id="queueIncomingPanel" aria-labelledby="queueIncomingHeading" hidden><h3 id="queueIncomingHeading">Incoming media</h3><ul id="queueIncomingRows" aria-label="Files arriving before queue acceptance"></ul><p class="field-hint">Files appear here immediately, then move into playback or Up Next when accepted.</p></section>
<section id="libraryCopiesPanel" aria-labelledby="libraryCopiesHeading" hidden><h3 id="libraryCopiesHeading">Shared-library transfers</h3><ul id="libraryCopyRows" aria-label="Shared library transfer activity"></ul></section>
<div class="contribute" aria-labelledby="contributeHeading"><h3 id="contributeHeading">Add something to play</h3><p class="field-hint">Choose a file, paste a link or find media. Up Next keeps current playback uninterrupted.</p><div class="queue-add-links"><a href="#uploadCard" id="openUploadEntry"><strong>Choose files</strong><span>From your phone or computer</span></a><a href="#linkAcquisition" id="openLinkAcquisition"><strong>Paste a video link</strong><span>YouTube or magnet</span></a><a href="#findPanel" id="openFindEntry"><strong>Find media</strong><span>Shared libraries and YouTube</span></a></div></div>
<section id="uploadCard" aria-labelledby="uploadHeading" hidden><h3 id="uploadHeading" tabindex="-1">Add files from this device</h3>
<p class="section-desc">Choose music or video stored on your phone or computer; SmoothCast sends it to the SmoothCast computer over your Wi-Fi.</p>
<label for="videoFile">Audio or video files</label><input id="videoFile" type="file" accept=".mp4,.m4v,.mkv,.mov,.avi,.webm,.ts,.mpeg,.mpg,.wmv,.mp3,.aac,.m4a,.flac,.ogg,.opus,.wav,.aiff,.aif" multiple title="Choose media stored on this device">
<p id="uploadSelectionHint" class="field-hint">Choose files, or drop them anywhere in this panel. Submitted filenames and transfer progress are visible to everyone in this room. Audio always goes to Up Next. You can pause safely and resume while this browser still has the file.</p>
<p id="uploadSelectionSummary" class="field-hint" aria-live="polite">No files selected. Choose a video or audio file to begin.</p>
<label class="toggle" for="uploadQueue"><input id="uploadQueue" type="checkbox" checked><span><strong>Add to Up Next</strong><span class="field-hint" style="display:block">Default. Files transfer with smart buffering and join Up Next without interrupting what's playing. Untick to request Play now for video.</span></span></label>
<div id="transferJourney" class="transfer-journey" aria-label="File transfer stages">
<ol id="transferSteps" class="transfer-steps" aria-label="Transfer stages">
<li data-stage="choose" class="done"><span class="stage-dot">1</span><span>Choose file</span></li>
<li data-stage="prepare"><span class="stage-dot">2</span><span>Prepare</span></li>
<li data-stage="transfer"><span class="stage-dot">3</span><span>Transfer</span></li>
<li data-stage="verify"><span class="stage-dot">4</span><span>Check media</span></li>
<li data-stage="deliver"><span class="stage-dot">5</span><span>Queue / play</span></li>
</ol>
<div class="transfer-route" aria-label="Current file route"><span>Your device</span><span aria-hidden="true">→</span><strong id="transferHost">SmoothCast computer</strong><span aria-hidden="true">→</span><strong id="transferDestination">Up Next</strong></div>
<div class="transfer-meter"><strong id="transferStage" aria-live="polite">Ready to choose</strong><span id="transferPercent">0%</span></div>
<progress id="uploadProgress" max="1" value="0" aria-label="File transfer bytes received"></progress>
<div class="transfer-stats"><span id="transferBytes">0 B of 0 B</span><span id="transferRate">—</span><span id="transferEta">—</span></div>
<details class="tech-details" id="transferTech"><summary>Technical details</summary><div class="transfer-live" aria-labelledby="transferLiveHeading">
<h3 id="transferLiveHeading">Live transfer monitor</h3>
<p id="transferFileName" class="transfer-live-file">No active file</p>
<dl class="transfer-live-grid">
<div><dt>Current operation</dt><dd id="transferOperation">Idle</dd></div>
<div><dt>Time in operation</dt><dd id="transferElapsed">—</dd></div>
<div><dt>Current chunk sent by browser</dt><dd id="transferInFlight">—</dd></div>
<div><dt>Last host response</dt><dd id="transferResponse">—</dd></div>
<div><dt>Room action</dt><dd id="transferDelivery">Not submitted</dd></div>
<div><dt>Last confirmed offset</dt><dd id="transferAck">—</dd></div>
<div><dt>Current room receiver (independent of upload)</dt><dd id="transferRoomState">Awaiting room status</dd></div>
</dl>
<details open><summary>Transfer activity · newest first</summary><pre id="transferEvents" aria-label="Recent transfer activity" tabindex="0">Choose a file to begin. Events appear here as they happen.</pre></details>
</div>
<p id="transferExplanation" class="field-hint">A percentage measures bytes received by this host. Bytes sent by the browser are not yet confirmed on disk. Media checks and queue or playback confirmation follow afterwards. Cross-node routing will appear only when a mesh transfer session confirms it.</p></details>
</div><p id="uploadStatus" role="status" aria-live="polite"></p>
<div class="actions"><button id="uploadButton" type="button" title="Transfer the selected files to the room" aria-describedby="uploadSelectionHint" disabled>Upload and add</button><button id="pauseUpload" class="secondary" type="button" hidden>Pause transfer</button><button id="cancelUpload" class="secondary" type="button" hidden>Cancel upload</button><a class="upload-view-queue" href="#queuePanel">View shared Up Next</a></div>
<details class="help"><summary>How uploads and Play now work</summary><div class="help-body"><p><strong>With Add to Up Next selected:</strong> media goes into the shared waiting queue when it is ready; current playback is not replaced.</p><p><strong>With it unticked:</strong> compatible video may start playing on the TV or speaker as it transfers. <strong>Audio always goes into Up Next</strong>, even when this option is unticked.</p><p>Transfers happen on the local network and may resume after a brief interruption. Keep this page open until the transfer has finished.</p></div></details>
</section>
<details id="linkAcquisition"><summary id="linkHeading">Add a YouTube or magnet link</summary>
<p id="linkAvailability" class="field-hint" role="status" aria-live="polite">Checking whether downloads are available…</p>
<form id="linkForm">
<label for="linkInput">YouTube video or magnet link</label>
<input id="linkInput" type="text" inputmode="url" maxlength="1500" autocomplete="off" spellcheck="false" placeholder="https://youtu.be/… or magnet:…" aria-describedby="linkAvailability" required>
<label class="toggle" for="linkAuthorised"><input id="linkAuthorised" type="checkbox" required><span>I have permission to download this media.</span></label>
<button id="linkSubmit" type="submit" disabled>Download and add to Up Next</button>
</form>
<p id="linkFeedback" class="field-hint" role="status" aria-live="polite"></p>
<section id="linkJobPanel" aria-labelledby="linkJobsHeading" hidden><h4 id="linkJobsHeading">Downloads</h4><ul id="linkJobs" aria-label="Room downloads"></ul></section>
</details>
<div class="queue-transfer-summary" aria-label="Room file transfers">
<div><strong>File transfers</strong><p id="queueTransferSummary" class="field-hint" role="status" aria-live="polite">No active uploads</p></div><a href="#uploadCard">Upload controls</a></div>
<details class="help"><summary>What do the queue buttons mean?</summary><div class="help-body"><p><strong>Vote</strong> shows you want this item played; it does not automatically reorder the queue. <strong>Play now</strong> starts the item on the TV or speaker; <strong>Next</strong> moves it to be played after the current item.</p><p><strong>↑ / ↓</strong> move a waiting item earlier or later. <strong>×</strong> removes it from Up Next. <strong>Clear Up Next</strong> empties waiting items without stopping the currently playing item.</p><p>Drag a queued title to reorder it, and drop media files anywhere in this pane to choose them for upload. Everyone here can reorder or remove waiting items.</p><p>If someone else edits the queue at the same time, SmoothCast refreshes before letting you retry.</p></div></details>
</section>
<p id="errorDash" role="status" aria-live="polite"></p>
<section id="findPanel" aria-labelledby="findHeading"><div class="find-intro"><h2 id="findHeading" tabindex="-1">Find something to play</h2><a href="#queuePanel">View Up Next</a></div>
<p class="section-desc">Search your house instantly, then discover YouTube or openly licensed torrent media.</p>
<div class="find-search">
<form id="findForm" role="search" aria-label="Search shared libraries">
<label for="findInput">Search films, shows, music and online sources</label><div class="find-field"><input id="findInput" type="search" placeholder="Title, artist, album or keyword" autocomplete="off" maxlength="200" enterkeyhint="search"><button type="submit" id="findSubmit">Find</button><button id="findClear" type="button" class="secondary">Clear</button></div>
<div class="find-sources"><div class="find-source"><p class="field-hint">Searches your house first, then YouTube, then magnets if enabled. Press Find or Enter to search external providers; typing stays local.</p></div><div class="find-source"><button id="youtubeSearch" type="button" aria-describedby="youtubeAvailability">Search YouTube</button><p id="youtubeAvailability" class="field-hint">Checking YouTube search availability…</p></div><div class="find-source"><button id="magnetSearch" type="button" aria-describedby="magnetAvailability">Magnet search</button><p id="magnetAvailability" class="field-hint">Checking magnet search availability…</p><label class="toggle"><input id="magnetAuto" type="checkbox" checked><span>Magnet auto: if local and YouTube searches have no available match (sends search terms to external providers)</span></label></div></div>
</form>
<div id="findChips" role="group" aria-label="Filter search results"><button type="button" class="tiny secondary" data-kind="film" aria-pressed="false">Films</button><button type="button" class="tiny secondary" data-kind="show" aria-pressed="false">Shows</button><button type="button" class="tiny secondary" data-kind="music" aria-pressed="false">Music</button><button type="button" class="tiny secondary" data-kind="video" aria-pressed="false">Videos</button><button type="button" class="tiny secondary" data-available="1" aria-pressed="false">Available now</button></div>
</div>
<div class="find-results-head"><h3>Shared library results</h3><button id="findReset" class="tiny secondary" type="button" hidden>Reset filters</button></div>
<p id="findStatus" class="muted" role="status" aria-live="polite"></p><div id="findEmpty" class="empty"><strong>Find something you want to play</strong><p class="field-hint">Search by title or artist, select a media type, or browse the shared folders below.</p><div class="quick-links"><a href="#libraries" id="findBrowse">Browse shared libraries</a><a href="#uploadCard">Add your own files</a><a href="#linkAcquisition">Paste a video link</a></div></div><div id="findResults" aria-label="House search results"></div>
<section id="youtubeResultsPanel" aria-labelledby="youtubeResultsHeading" hidden><h3 id="youtubeResultsHeading">YouTube results</h3>
<p id="youtubeSearchStatus" role="status" aria-live="polite"></p><label class="toggle" for="youtubeAuthorised"><input id="youtubeAuthorised" type="checkbox"><span>I am authorised to download the selected media.</span></label>
<ul id="youtubeResults" class="find-list" aria-label="YouTube videos"></ul></section>
<section id="magnetResultsPanel" aria-labelledby="magnetResultsHeading" hidden><h3 id="magnetResultsHeading">Magnet search results</h3><p id="magnetSearchStatus" role="status" aria-live="polite"></p><label class="toggle"><input id="magnetAuthorised" type="checkbox"><span>I am authorised to download the selected media.</span></label><ul id="magnetResults" class="find-list" aria-label="Open torrent results"></ul></section>
<details id="libraries" class="help"><summary>Browse libraries on the network</summary><button id="libRefresh" type="button" class="tiny secondary">Refresh shared libraries</button><p id="libStatus" class="field-hint" role="status" aria-live="polite"></p><div id="libBody" class="muted">Loading libraries...</div></details>
<details class="help"><summary>How search and availability work</summary><div class="help-body"><p>Search finds films and music on the SmoothCast computers in your home. <strong>Available now</strong> limits results to items that can currently be reached; a computer that is switched off may come back later.</p><p>Use a house result to add it to Up Next, or select <strong>Search YouTube</strong> to send your query to YouTube. YouTube results are downloaded and checked before they enter Up Next. If you have a file on your own device, use <a href="#uploadCard">Add files in Queue</a> instead.</p></div></details>
</section>
<section id="peoplePanel" aria-labelledby="peopleHeading"><h2 id="peopleHeading">People in the room</h2>
<p class="section-desc">See who is connected. <a href="#advancedPanel">Change your name in Settings</a> or <a href="#localLivePanel">follow room activity</a>.</p>
<div id="people" class="participants"></div>
<details class="help"><summary>Who can see my name and actions?</summary><div class="help-body"><p>Your display name and activity such as joining, voting and queue changes can be seen by people in this shared room. Only you can change your display name.</p></div></details>
</section>
<section id="advancedPanel" aria-labelledby="roomSettingsHeading"><h2 id="roomSettingsHeading" tabindex="-1">Settings</h2><div class="advanced-grid">
<section aria-labelledby="profileHeading"><h3 id="profileHeading">Your profile</h3><p class="field-hint">Your display name is shown to people in this room. Changing it does not change the room name.</p><form id="nameForm"><label for="displayName">Your display name</label><div class="actions"><input id="displayName" maxlength="40" autocomplete="nickname" aria-describedby="profileStatus" required><button id="saveDisplayName" class="secondary" type="submit">Update name</button></div><p id="profileStatus" class="field-hint" role="status" aria-live="polite"></p></form></section>
<section aria-labelledby="phoneHeading"><h3 id="phoneHeading">This browser only</h3>
<label class="toggle"><input id="lockControls" type="checkbox" checked><span><strong>Lock-screen controls</strong><span class="field-hint" style="display:block">Use play, pause and skip from your phone's lock screen or headphones while this page is open.</span></span></label>
<label class="toggle"><input id="keepScreenOn" type="checkbox"><span><strong>Keep screen on</strong><span class="field-hint" style="display:block">Ask your browser to keep the display awake while you use this remote. Your device may not support it.</span></span></label>
<p id="remoteDimHint" role="status" hidden>Your browser may still dim the screen. For an iPad on a stand, turn on Guided Access in its Settings to keep it awake.</p>
</section>
<section aria-labelledby="roomNameHeading"><h3 id="roomNameHeading">Shared room</h3>
<form id="roomNameForm" hidden><label for="roomNameInput">Room name</label><p class="field-hint">This name appears to everyone in the room. Rename is available only in a browser on the computer running SmoothCast.</p><div class="actions"><input id="roomNameInput" maxlength="40" autocomplete="off" aria-describedby="roomNameStatus" required><button id="saveRoomName" class="secondary" type="submit">Save room name</button></div><p id="roomNameStatus" class="field-hint" role="status" aria-live="polite"></p></form>
<section aria-labelledby="musicHeading"><h3 id="musicHeading">Shared room audio</h3>
<label class="toggle"><input id="musicAutogain" type="checkbox"><span><strong>Normalise audio-only tracks</strong><span class="field-hint" style="display:block">Reduce big volume differences between tracks. Existing programme or album normalisation takes precedence.</span></span></label>
<details class="help"><summary>Audio normalisation details</summary><div class="help-body"><p>Targets -16 LUFS with a -1.5 dBTP true-peak ceiling. This applies to music and other audio-only playback when the SmoothCast computer supports it.</p></div></details>
</section>
</section></div>
<section id="hostStorageReadout" aria-labelledby="hostStorageHeading" hidden><h3 id="hostStorageHeading">Upload storage on this computer</h3><p>New room uploads are saved in <code id="hostStoragePath"></code>.</p></section><p class="preference-note">Every desktop Preference is available to the room host; guests see this read-only map. Host file locations stay on the computer.</p><div class="preference-catalog">__SC_SETTINGS_CATALOG__</div></section>
<section id="meshPanel" aria-labelledby="meshTitle"><h2 id="meshTitle" tabindex="-1">Mesh</h2><p class="section-desc">Live room and network activity, transfers, playback targets, connected computers and mesh health in one place.</p><p id="meshAvailability" class="field-hint" role="status">Checking mesh availability…</p><!--SC_NETWORK_PANEL--><section id="localLivePanel" aria-labelledby="localLiveHeading"><h2 id="localLiveHeading" tabindex="-1">This room · live activity</h2><p class="section-desc">Local activity remains available even when the mesh service is offline.</p><div class="advanced-grid"><section aria-labelledby="livePlaybackHeading"><h3 id="livePlaybackHeading">Current playback</h3><p id="liveRoomTarget">TV or speaker status unavailable</p><p id="liveRoomPlayback">Playback state unavailable</p><div class="quick-links"><a href="#playback">Playback controls</a><a href="#queuePanel">Shared queue</a><a href="#uploadCard">Transfer monitor</a></div></section><section aria-label="Recent room activity"><h3 style="margin:18px 0 8px;font-size:1rem">Recent activity</h3><label for="activityFilter" class="muted">Show</label> <select id="activityFilter" aria-controls="activity"><option value="all">Everything</option><option value="playback">Playback</option><option value="queue">Up Next</option><option value="people">People</option><option value="problems">Problems</option></select><p id="activityEmpty" class="muted" hidden>Nothing here yet for this filter.</p><div id="activity" class="activity" role="log" aria-live="polite" aria-relevant="additions" aria-label="Room activity"></div></section><section aria-labelledby="peerHeading"><h3 id="peerHeading">Other SmoothCast computers</h3><p class="section-desc">Open another SmoothCast computer's room to switch to it. It has its own House PIN and settings; seeing it here does not give you access.</p><ul id="peers"><li class="empty">No other SmoothCast computers found</li></ul></section>
<section id="networkActivity" aria-labelledby="networkHeading"><h3 id="networkHeading">On your network</h3><p class="section-desc">Shows what is playing on other TVs and speakers in your home, updated every 15 seconds. Nothing here controls them.</p><p id="networkActivitySummary" class="muted" role="status" aria-live="polite">Looking for other TVs and speakers…</p><ul id="networkActivityRows"><li>Nothing is playing on other TVs or speakers</li></ul></section>
</div></section><!--SC_MESH_DETAILS--></section></div>
<dialog id="shortcutsHelp" aria-labelledby="shortcutsHeading"><h2 id="shortcutsHeading">Keyboard shortcuts</h2><p>Available when you are not typing in a field.</p><ul id="shortcutsList"></ul><button id="shortcutsClose" type="button">Close</button></dialog></main>
<script>
const PAGE_BUILD="__SC_BUILD__",CLIENT_SCHEMA=Number("__SC_SCHEMA__");
const SHORTCUTS=typeof __SC_SHORTCUTS__==="undefined"?[]:__SC_SHORTCUTS__,shortcutMap=new Map(SHORTCUTS.map(entry=>[entry.key,entry]));
let stalePage=false,shortcutState=null,rejoining=false;
function showUpdateNotice(){
  if(stalePage)return;
  stalePage=true;
  stopPlayhead();
  roomEvents.stop();
  void syncRemoteWakeLock();
  document.getElementById("updateNotice").hidden=false;
  document.getElementById("dashboard").hidden=true;
  document.getElementById("uploadCard").hidden=true;
  document.getElementById("login").hidden=true;
  document.getElementById("reloadNow").focus?.({preventScroll:true});
  // Never destroy an active upload or a local file selection on automatic reload.
  if(!uploading&&!casting&&!document.getElementById("videoFile")?.files?.length){
    location.reload();return;
  }
  if(window.scBootReady)window.scBootReady();
}
document.getElementById("reloadNow").addEventListener("click",()=>location.reload());
function reloadForChangedBuild(data){
  // Error responses without build metadata (including older hosts) are not
  // proof of a version change. A same-build expiry must still require login.
  if(typeof data?.build!=="string"||!data.build||!Number.isInteger(data.client_schema))return false;
  if(data.build===PAGE_BUILD&&data.client_schema===CLIENT_SCHEMA)return false;
  showUpdateNotice();return true;
}
function matchingBuild(data){
  if(data?.build===PAGE_BUILD&&data.client_schema===CLIENT_SCHEMA)return true;
  showUpdateNotice();return false;
}
const clientHeaders={"X-SmoothCast-Client-Schema":String(CLIENT_SCHEMA),"X-SmoothCast-Client-Build":PAGE_BUILD};
let rateDelayUntil=0;
const pendingControls=new Map(),editingControls=new Set();
let csrf="",busy=false,uploading=false,cancelUpload=false,casting=false,pendingUpload=null,batchFiles=null,batchIndex=0,batchAdded=0,batchTotal=0,batchQueueOnly=true,activeUploadController=null,queueRevision=0,queueCommandSeq=0;const $=id=>document.getElementById(id),showError=(id,msg)=>$(id).textContent=msg;

const roomInviteLink=location.origin+"/";
$("roomLinkText").value=roomInviteLink;
$("roomLinkCopy").addEventListener("click",async()=>{
  try{
    if(!navigator.clipboard?.writeText)throw Error("Clipboard unavailable");
    await navigator.clipboard.writeText(roomInviteLink);
    $("roomLinkStatus").textContent="Room link copied. Share it with someone on the same Wi-Fi.";
  }catch(_){
    $("roomLinkText").focus();
    $("roomLinkText").select();
    $("roomLinkStatus").textContent="Link selected. Copy it manually and share it on the same Wi-Fi.";
  }
});

async function post(path,body){
  if(stalePage)throw Error("Reload required");
  // A missing action response must not indefinitely block every room control.
  const controller=["/api/action","/api/profile","/api/room/rename","/api/settings"].includes(path)?new AbortController():null;
  const deadline=controller?setTimeout(()=>controller.abort(),10000):null;
  try{
    const r=await fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},body:JSON.stringify(body),...(controller?{signal:controller.signal}:{})});
    const d=await r.json();
    if(d.code==="client_reload_required"){showUpdateNotice();throw Error(d.error||"Reload required")}
    if(r.status===429){const retryAfter=Math.max(1,Number(r.headers.get("Retry-After"))||1);rateDelayUntil=Date.now()+retryAfter*1000;throw Object.assign(Error("Too many controls at once. Try again shortly."),{status:429,retryAfter})}
    if(!r.ok)throw Error(d.error||"Request failed");
    return d;
  }catch(error){
    if(controller?.signal.aborted)throw Error(path==="/api/profile"?"Name update timed out; check your current name and retry.":path==="/api/room/rename"?"Room rename timed out; check the displayed room name before retrying.":path==="/api/settings"?"Setting update timed out; reload Preferences to confirm its value.":"Command response timed out; playback may have changed. Check Now Playing before retrying.");
    throw error;
  }finally{if(deadline!==null)clearTimeout(deadline)}
}
const keepScreenOn=$("keepScreenOn");
let remoteWakeLock=null,requestingWakeLock=false,remoteDimHintSeen=false;
try{
  keepScreenOn.checked=localStorage.getItem("sc_keep_screen_on")==="1";
  remoteDimHintSeen=localStorage.getItem("sc_remote_dim_hint")==="1";
}catch(_){}
function wantsRemoteWakeLock(){
  return keepScreenOn.checked&&!!csrf&&!stalePage&&!document.hidden;
}
async function syncRemoteWakeLock(){
  if(!wantsRemoteWakeLock()){
    const lock=remoteWakeLock;
    remoteWakeLock=null;
    if(lock&&!lock.released){try{await lock.release()}catch(_){}}
    return;
  }
  if(requestingWakeLock||(remoteWakeLock&&!remoteWakeLock.released))return;
  requestingWakeLock=true;
  try{
    const lock=await navigator.wakeLock.request("screen");
    if(!wantsRemoteWakeLock()){await lock.release();return}
    remoteWakeLock=lock;
    lock.addEventListener("release",()=>{
      if(remoteWakeLock===lock)remoteWakeLock=null;
    });
  }catch(_){
    if(wantsRemoteWakeLock()&&!remoteDimHintSeen){
      remoteDimHintSeen=true;
      $("remoteDimHint").hidden=false;
      try{localStorage.setItem("sc_remote_dim_hint","1")}catch(_){}
    }
  }finally{requestingWakeLock=false}
}
keepScreenOn.addEventListener("change",()=>{
  try{localStorage.setItem("sc_keep_screen_on",keepScreenOn.checked?"1":"0")}catch(_){}
  if(!keepScreenOn.checked)$("remoteDimHint").hidden=true;
  return syncRemoteWakeLock();
});
const PIN_REQUIRED="__PIN_REQUIRED__"!=="0";
const loginButton=$("loginForm").querySelector("button");
function showJoinedName(value){
  const name=typeof value==="string"&&value.trim()?value.trim():"Guest";
  $("joinedAs").textContent="Joined as "+name;
}
function configureOpenJoin(){
  // This is presentation only; the host still decides whether a PIN is required.
  $("pinRow").hidden=true;
  $("pin").required=false;
  $("pin").value="";
  $("loginHint").textContent="Enter your name to join the house.";
  loginButton.textContent="Join";
}
if(!PIN_REQUIRED)configureOpenJoin();
function enterRoom(d){
  csrf=d.csrf;
  try{localStorage.setItem("sc_name",d.participant.name)}catch(_){}
  $("displayName").value=d.participant.name;
  showJoinedName(d.participant.name);
  $("login").hidden=true;
  void syncRemoteWakeLock();
  void restoreUpload();
  refresh();
}
$("loginForm").addEventListener("submit",async e=>{
  e.preventDefault();
  if(loginButton.disabled)return;
  loginButton.disabled=true;
  showError("error","");
  try{
    const d=await post("/api/login",{pin:$("pin").value.trim(),name:$("name").value.trim()});
    if(!matchingBuild(d))return;
    $("pin").value="";
    enterRoom(d);
  }catch(err){showError("error",err.message);if(window.scBootReady)window.scBootReady()}
  finally{loginButton.disabled=false}
});
// A fresh load that lands while an update restarts the portal retries behind the splash
// (bounded, ~6.5s, inside the 8s splash watchdog) instead of showing the join panel (#2279).
const SESSION_RESTORE_RETRY_MS=[500,1000,2000,3000];
(()=>{
  async function restoreSession(){
    for(let attempt=0;;attempt++){
      let response=null,data=null;
      try{
        response=await fetch("/api/session",{credentials:"same-origin",cache:"no-store"});
        if(response.status<500)data=await response.json();
      }catch(_){if(response&&response.status<500)return false}
      if(!data){
        if(attempt>=SESSION_RESTORE_RETRY_MS.length)return false;
        await new Promise(resolve=>setTimeout(resolve,SESSION_RESTORE_RETRY_MS[attempt]));
        continue;
      }
      if(reloadForChangedBuild(data))return true;
      if(!response.ok)return false;
      if(!data.ok||!data.csrf||!data.participant)return false;
      if(!matchingBuild(data))return true;
      enterRoom(data);
      return true;
    }
  }
  restoreSession().then(restored=>{
    if(restored)return;
    let saved="";try{saved=localStorage.getItem("sc_name")||""}catch(_){}
    if(!PIN_REQUIRED&&saved){$("name").value=saved;loginButton.click()}
    else if(window.scBootReady)window.scBootReady();
  });
})();
// An update restarts the portal and drops every session. A tab that was already joined to an
// open room rejoins with its saved name instead of asking again; an expiry or host revoke
// (same server run) still needs a fresh login (#2279, #317).
function rejoinName(){
  let saved="";try{saved=localStorage.getItem("sc_name")||""}catch(_){}
  return PIN_REQUIRED||!roomSnapshotEpoch||rejoining?"":saved;
}
async function rejoinAfterRestart(saved){
  rejoining=true;
  const held=csrf;csrf="";
  try{
    const probe=await fetch("/api/session",{credentials:"same-origin",cache:"no-store"});
    const info=await probe.json();
    if(probe.ok||typeof info.stream_epoch!=="string"||info.stream_epoch===roomSnapshotEpoch){csrf=held;return false}
    const d=await post("/api/login",{pin:"",name:saved});
    if(!matchingBuild(d))return true;
    enterRoom(d);
    return true;
  }catch(_){csrf=held;return false}
  finally{rejoining=false}
}
function expireSession(){
  stopPlayhead();playhead=null;
  csrf="";
  resetProfileEdit();
  resetRoomNameEdit();
  roomEvents.stop();
  void syncRemoteWakeLock();
  shortcutState=null;
  pendingControls.clear();
  statusFailures=0;
  $("dashboard").hidden=true;
  $("uploadCard").hidden=true;
  $("login").hidden=false;
  loginButton.disabled=uploading;
  if(activeUploadController)activeUploadController.abort();
  if(!uploading)resetUploadBatch();
  showError("errorDash","");
  showError("error",PIN_REQUIRED
    ?"Room access expired. Enter the current PIN to reconnect."
    :"Room access expired. Enter your name to rejoin.");
  $(PIN_REQUIRED?"pin":"name").focus();
  if(window.scBootReady)window.scBootReady();
}
function clock(s){if(s==null||!Number.isFinite(s))return "--:--";s=Math.floor(Math.max(0,s));const h=Math.floor(s/3600),m=Math.floor((s%3600)/60),sec=s%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(sec).padStart(2,"0")}`:`${m}:${String(sec).padStart(2,"0")}`}
// Format only recognisable dot-separated episode release names; preserve original in tooltip.
function nowPlayingTitle(title){const text=String(title||"");const match=/^(.+?)\.S(\d{2,3})E(\d{2,3})\.(?:\d{3,4}p|WEB(?:Rip|-DL)|HDTV|BluRay|DVDRip)(?:[.\s-]|$)/i.exec(text);return match&&match[1].includes(".")?match[1].replace(/\./g," ")+" · S"+match[2]+" E"+match[3]:text}
function projectPosition(s,ageMs,sinceMs){const p=Number(s.position),d=Number(s.duration),dur=Number.isFinite(d)&&d>0?d:0;if(!Number.isFinite(p)||p<0)return 0;if(s.state!=="PLAYING")return dur?Math.min(p,dur):p;const rate=s.rate,speed=typeof rate==="number"&&Number.isFinite(rate)&&rate>=0.05&&rate<=4?rate:1;const lead=Math.min(Math.max(0,Number(ageMs)||0)+Math.max(0,Number(sinceMs)||0),21600000)/1000,v=p+lead*speed;return dur?Math.min(v,dur):v}
let playhead=null,paintedAt=-1,playheadTimer=null;
function stopPlayhead(){if(playheadTimer!==null){clearTimeout(playheadTimer);playheadTimer=null}}
function schedulePlayhead(){
  if(playheadTimer!==null||!playhead||document.hidden||!csrf||stalePage||playhead.s.state!=="PLAYING")return;
  const duration=Number(playhead.s.duration)||0;
  if(duration>0&&paintedAt>=duration)return;
  playheadTimer=setTimeout(()=>{playheadTimer=null;if(document.hidden||!csrf||stalePage)return;paintPlayhead();schedulePlayhead()},duration>0?33:250);
}
function trackPlayhead(s){
  // Refresh the authoritative anchor, not the timer. Frequent SSE snapshots
  // must not continually postpone the next local projection tick.
  playhead={s,age:Number(s.snapshot_age_ms)||0,at:performance.now()};
  paintedAt=-1;paintPlayhead();
  const duration=Number(s.duration)||0;
  if(s.state!=="PLAYING"||document.hidden||!csrf||stalePage||(duration>0&&paintedAt>=duration))stopPlayhead();
  else schedulePlayhead();
}
function paintPlayhead(){if(!playhead)return;const pos=projectPosition(playhead.s,playhead.age,performance.now()-playhead.at);const dur=Number(playhead.s.duration)||0;if(Math.abs(pos-paintedAt)<(dur>0?0.03:0.2)&&!(dur>0&&pos>=dur&&paintedAt<dur))return;paintedAt=pos;const value=Math.min(pos,dur||pos),pr=$("progress");if(dur>0||playhead.s.state!=="PLAYING"){if(pr.value!==value||pr.hasAttribute?.("value")===false)pr.value=value}if(!editingControls.has("seek")){const elapsed=$("elapsed"),seek=$("seek"),label=clock(pos);if(elapsed.textContent!==label)elapsed.textContent=label;if(Number(seek.value)!==value)$("seek").value=value}}
let queueRenderKey=null,queuePressed=false,deferredQueue=null,queueState=[],queueLimit=100,queueTotal=0;
const selectedQueueIds=new Set();
let queueBulkRemoving=false;
let pendingQueueAnnouncement=null;
const queueElement=$("queue");
function updateQueueBulkControls(){
  const button=$("removeSelectedQueue");
  if(!button)return;
  const count=selectedQueueIds.size;
  const invalid=count===0||count>1000||queueBulkRemoving;
  button.disabled=invalid;
  const label=`Remove selected (${count})`;
  const earlier=$("moveSelectedEarlier"),later=$("moveSelectedLater");
  const chosen=queueState.map(item=>selectedQueueIds.has(String(item.id)));
  if(earlier)earlier.disabled=invalid||!chosen.some((yes,i)=>yes&&i>0&&!chosen[i-1]);
  if(later)later.disabled=invalid||!chosen.some((yes,i)=>yes&&i+1<chosen.length&&!chosen[i+1]);
  if(button.textContent!==label)button.textContent=label;
  const visible=queueState.slice(0,queueLimit).map(item=>String(item.id));
  const selectAll=$("selectVisibleQueue"),clear=$("clearQueueSelection"),status=$("queueSelectionCount");
  if(selectAll)selectAll.disabled=queueBulkRemoving||!visible.some(id=>!selectedQueueIds.has(id));
  if(clear)clear.disabled=queueBulkRemoving||count===0;
  const summary=count>1000?"Select at most 1,000 items per edit":count?count+" selected · "+visible.length+" shown":"No items selected";
  if(status&&status.textContent!==summary)status.textContent=summary;
  for(const checkbox of queueElement.querySelectorAll?.("[data-queue-select]")||[]){
    checkbox.checked=selectedQueueIds.has(checkbox.dataset.queueSelect);
    checkbox.disabled=queueBulkRemoving;
  }
}
$("selectVisibleQueue")?.addEventListener("click",()=>{
  if(queueBulkRemoving)return;
  for(const item of queueState.slice(0,queueLimit))selectedQueueIds.add(String(item.id));
  updateQueueBulkControls();
});
$("clearQueueSelection")?.addEventListener("click",()=>{
  if(queueBulkRemoving)return;
  selectedQueueIds.clear();
  updateQueueBulkControls();
});
queueElement.addEventListener("change",event=>{
  const checkbox=event.target;
  const row=checkbox?.closest?.("[data-queue-id]");
  const id=checkbox?.dataset?.queueSelect;
  if(!row||!id)return;
  if(checkbox.checked)selectedQueueIds.add(id);
  else selectedQueueIds.delete(id);
  updateQueueBulkControls();
});
$("removeSelectedQueue").addEventListener("click",()=>void removeSelectedQueueItems());
$("moveSelectedEarlier")?.addEventListener("click",()=>void editSelectedQueue("queue_move","earlier"));
$("moveSelectedLater")?.addEventListener("click",()=>void editSelectedQueue("queue_move","later"));
async function removeSelectedQueueItems(){
  return editSelectedQueue("queue_remove");
}
async function editSelectedQueue(action,direction){
  const ids=queueState.map(item=>String(item.id)).filter(id=>selectedQueueIds.has(id));
  if(!ids.length||ids.length>1000||queueBulkRemoving||!csrf||stalePage)return;
  const removing=action==="queue_remove";
  if(removing&&!window.confirm(`Remove ${ids.length} selected item${ids.length===1?"":"s"} from Up Next for everyone? Current playback is unchanged.`))return;
  const revision=queueRevision;
  queueBulkRemoving=true;
  updateQueueBulkControls();
  $("queueFeedback").textContent=removing?"Removing selected items…":"Moving selected items together…";
  try{
    const body={action,ids,queue_revision:revision,
      queue_command_id:"bulk-"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)};
    if(!removing)body.direction=direction;
    const result=await post("/api/action",body);
    if(removing)for(const id of ids)selectedQueueIds.delete(id);
    $("queueFeedback").textContent=result.message||"Selected queue change accepted.";
  }catch(error){
    $("queueFeedback").textContent="Selected queue change was not confirmed: "+error.message;
  }finally{
    queueBulkRemoving=false;
    updateQueueBulkControls();
    void refresh();
  }
}
function announceQueueMove(){
  const pending=pendingQueueAnnouncement;
  if(!pending||!pending.accepted||!pending.updated)return;
  const position=queueState.findIndex(item=>String(item.id)===pending.id);
  if(position<0||position===pending.position)return;
  $("queueFeedback").textContent=pending.title+" moved to position "+(position+1)+
    " of "+queueState.length+" in Up Next.";
  pendingQueueAnnouncement=null;
}
function queueAction(button){
  if(queueBulkRemoving)return;
  const row=button.closest("[data-queue-id]");
  if(!row)return;
  const id=row.dataset.queueId;
  const index=queueState.findIndex(item=>String(item.id)===id);
  if(index<0){showError("errorDash","That queue item is no longer here");return}
  const item=queueState[index];
  const verb={vote:"Vote",play:"Requesting playback", "move-earlier":"Move earlier", "move-later":"Move later",next:"Move to play next",remove:"Remove"}[button.dataset.queueAction];
  const feedback=$("queueFeedback");
  const moving=["move-earlier","move-later","next"].includes(button.dataset.queueAction);
  if(moving){
    const position=button.dataset.queueAction==="next"?0:
      Math.max(0,Math.min(queueState.length-1,index+(button.dataset.queueAction==="move-earlier"?-1:1)));
    if(position===index){
      if(feedback)feedback.textContent=(item.title||"Selected item")+
        (button.dataset.queueAction==="next"?" is already first in Up Next.":" is already in that position.");
      return;
    }
    pendingQueueAnnouncement={id,title:item.title||"Selected item",position:index,revision:queueRevision,
      accepted:false,updated:false};
    if(feedback)feedback.textContent="Moving "+pendingQueueAnnouncement.title+" from position "+
      (index+1)+" of "+queueState.length+" to position "+(position+1)+". Waiting for the room to accept the move.";
  }else if(feedback&&verb)feedback.textContent=verb+" · "+(item.title||"selected item")+" · sending request…";
  switch(button.dataset.queueAction){
    case "vote":return act("queue_vote",!item.voted,{id});
    case "play":return act("queue_play",undefined,{id});
    case "move-earlier":return act("queue_move",undefined,{id,position:Math.max(0,index-1)});
    case "move-later":return act("queue_move",undefined,{id,position:Math.min(queueState.length-1,index+1)});
    case "next":return act("queue_next",undefined,{id});
    case "remove":return act("queue_remove",undefined,{id});
  }
}
queueElement.addEventListener("click",event=>{
  const button=event.target?.closest?.("[data-queue-action]");
  if(button&&queueElement.contains(button))queueAction(button);
});
// A drag uses the revision seen when it began, never a newer revision with
// a stale target index. Keyboard and touch retain the existing move buttons.
let queueDrag=null,queueDropRow=null;
function clearQueueDrop(){
  if(queueDropRow)queueDropRow.classList.remove("drag-target");
  queueDropRow=null;
}
queueElement.addEventListener("dragstart",event=>{
  const handle=event.target?.closest?.("[data-queue-drag]");
  const row=handle?.closest?.("[data-queue-id]");
  if(!row||queueBulkRemoving||!csrf||stalePage||!event.dataTransfer){event.preventDefault();return}
  queueDrag={id:row.dataset.queueId,revision:queueRevision};
  event.dataTransfer.effectAllowed="move";
  event.dataTransfer.setData("text/plain","SmoothCast queue item");
});
queueElement.addEventListener("dragover",event=>{
  if(!queueDrag)return;
  const row=event.target?.closest?.("[data-queue-id]");
  if(!row||row.dataset.queueId===queueDrag.id){clearQueueDrop();return}
  event.preventDefault();
  event.dataTransfer.dropEffect="move";
  if(queueDropRow!==row){clearQueueDrop();queueDropRow=row;row.classList.add("drag-target")}
});
queueElement.addEventListener("dragleave",event=>{
  if(queueDropRow&&!queueDropRow.contains(event.relatedTarget))clearQueueDrop();
});
queueElement.addEventListener("dragend",()=>{queueDrag=null;clearQueueDrop()});
queueElement.addEventListener("drop",event=>{
  if(!queueDrag)return;
  event.preventDefault();
  const drag=queueDrag;queueDrag=null;clearQueueDrop();
  const row=event.target?.closest?.("[data-queue-id]");
  if(!row||queueBulkRemoving)return;
  if(drag.revision!==queueRevision){
    $("queueFeedback").textContent="Up Next changed while dragging. Try the move again.";
    return;
  }
  const from=queueState.findIndex(item=>String(item.id)===drag.id);
  const position=queueState.findIndex(item=>String(item.id)===row.dataset.queueId);
  if(from<0||position<0||from===position)return;
  $("queueFeedback").textContent="Moving item to position "+(position+1)+"…";
  void act("queue_move",undefined,{id:drag.id,position,queue_revision:drag.revision});
});
queueElement.addEventListener("pointerdown",event=>{
  if(event.target?.closest?.("[data-queue-action]"))queuePressed=true;
});
function releaseQueuePointer(){
  if(!queuePressed)return;
  queuePressed=false;
  const pending=deferredQueue;
  deferredQueue=null;
  if(pending)renderQueue(pending.rows,pending.revision);
}
// Click follows pointerup, so retain the pressed button until its click runs.
document.addEventListener("pointerup",()=>setTimeout(releaseQueuePointer,0));
document.addEventListener("pointercancel",releaseQueuePointer);
function mediaKindLabel(kind){return kind==="audio"?"Audio":kind==="video"?"Video":""}
function renderQueue(items,revision=queueRevision){
  const queue=queueElement,rows=Array.isArray(items)?items:[];
  if(queuePressed){deferredQueue={rows,revision};return}
  queueRevision=revision;
  queueState=rows;
  const queueIds=new Set(rows.map(item=>String(item.id)));
  for(const id of selectedQueueIds)if(!queueIds.has(id))selectedQueueIds.delete(id);
  updateQueueBulkControls();
  if(pendingQueueAnnouncement&&revision>pendingQueueAnnouncement.revision){
    const position=rows.findIndex(item=>String(item.id)===pendingQueueAnnouncement.id);
    if(position>=0&&position!==pendingQueueAnnouncement.position)
      pendingQueueAnnouncement.updated=true;
  }
  const key=queueLimit+JSON.stringify(rows.map(item=>[
    item.id,item.title,item.duration,item.votes,item.voted,item.contributor,item.source_kind,item.media_kind,
  ]));
  if(key===queueRenderKey){announceQueueMove();return}
  const focused=document.activeElement;
  const focusedRow=focused?.closest?.("[data-queue-id]");
  const focusTarget=focusedRow&&focused.dataset?.queueAction
    ?{id:focusedRow.dataset.queueId,action:focused.dataset.queueAction}:null;
  queueRenderKey=key;
  const oldRows=new Map(Array.from(queue.children)
    .filter(row=>row.dataset?.queueId).map(row=>[row.dataset.queueId,row]));
  const nodes=[];
  const set=(node,key,value)=>{if(node[key]!==value)node[key]=value};
  const attr=(node,key,value)=>{if(node.getAttribute(key)!==value)node.setAttribute(key,value)};
  if(!rows.length){
    const empty=document.createElement("li");
    empty.className="empty";
    empty.textContent="Up Next is empty. Find something to play and add it; everyone in the room will see it.";
    nodes.push(empty);
  }else rows.slice(0,queueLimit).forEach((item,index)=>{
    const itemTitle=typeof item.title==="string"&&item.title?item.title:"Video";
    const id=String(item.id||"");
    let li=oldRows.get(id);
    if(!li){
      li=document.createElement("li");
      li.className="queue-item";
      li.dataset.queueId=id;
      const text=document.createElement("div");
      text.append(document.createElement("strong"),document.createElement("div"));
      text.children[1].className="muted";
      const chip=document.createElement("span");chip.className="chip";text.append(chip);
      const actions=document.createElement("div");
      actions.className="queue-actions";
      for(const action of ["vote","play","move-earlier","move-later","next","remove"]){
        const button=document.createElement("button");
        button.dataset.queueAction=action;
        actions.append(button);
      }
      li.append(text,actions);
      const select=document.createElement("input");
      select.type="checkbox";
      select.className="queue-select";
      select.dataset.queueSelect=id;
      text.append(select);
    }
    attr(li,"aria-posinset",String(index+1));
    attr(li,"aria-setsize",String(rows.length));
    const titleNode=li.children[0].children[0];
    set(titleNode,"textContent",itemTitle);
    titleNode.dataset.queueDrag="1";
    titleNode.draggable=true;
    titleNode.title="Drag to reorder; or use the Earlier and Later buttons";
    set(li.children[0].children[1],"textContent","Position "+(index+1)+" of "+rows.length+" · "+(item.votes?"▲ "+item.votes+" vote"+(item.votes===1?"":"s"):"No votes")
      +(mediaKindLabel(item.media_kind)?" · "+mediaKindLabel(item.media_kind):"")
      +(item.duration?" · "+clock(item.duration):"")
      +" · "+(item.contributor?"Added by "+item.contributor:"Contributor not recorded")
      +({upload:" · File upload",library:" · Shared library",link:" · Link download",local:" · Local media"}[item.source_kind]||""));
    set(li.children[0].children[2],"textContent",index===0?"Up next":"Queued");
    const selector=li.children[0].children[3];
    selector.dataset.queueSelect=id;
    attr(selector,"aria-label","Select "+itemTitle+" for queue management");
    selector.disabled=queueBulkRemoving;
    selector.checked=selectedQueueIds.has(id);
    const buttons=li.children[1].children;
    const labels=[
      (item.voted?"Remove vote for":"Vote for")+" "+itemTitle,
      "Play "+itemTitle+" now",
      "Move "+itemTitle+" earlier in Up Next",
      "Move "+itemTitle+" later in Up Next",
      "Play "+itemTitle+" next",
      "Remove "+itemTitle+" from Up Next",
    ];
    const captions=[item.voted?"Voted":"Vote","Play now","↑ Earlier","↓ Later","Play next","Remove"];
    Array.from(buttons).forEach((button,i)=>{
      set(button,"textContent",captions[i]);
      attr(button,"aria-label",labels[i]);
      set(button,"title",labels[i]);
      set(button,"className","tiny"+(i===0?" vote"+(item.voted?" on":""):"")
        +([2,3,4,5].includes(i)?" secondary":""));
      set(button,"disabled",(i===2&&index===0)||(i===3&&index===rows.length-1)||(i===4&&index===0));
    });
    nodes.push(li);
  });
  if(rows.length>queueLimit){
    let more=Array.from(queue.children).find(row=>row.className==="queue-more");
    if(!more){
      more=document.createElement("li");
      more.className="queue-more";
      const button=document.createElement("button");
      button.type="button";
      button.className="secondary";
      button.dataset.queueMore="1";
      button.addEventListener("click",()=>{
      queueLimit+=100;
      queueRenderKey=null;
      renderQueue(queueState,queueRevision);
      const total=Math.max(queueState.length,queueTotal);
      const shown=Math.min(queueLimit,queueState.length);
      const countText=queueState.length?(shown<total?`${shown} of ${total} shown`:`${total} waiting`):"";
      $("queueCount").textContent=countText;
      queueElement.querySelectorAll("[data-queue-id]")[queueLimit-100]?.querySelector("button")?.focus();
      $("queueFeedback").textContent="Showing "+Math.min(queueLimit,queueState.length)+" of "+queueState.length+" Up Next items.";
      });
      more.append(button);
    }
    set(more.children[0],"textContent","Show "+Math.min(100,rows.length-queueLimit)+" more of "+(rows.length-queueLimit)+" remaining");
    nodes.push(more);
  }
  // A vote or metadata change must not detach every queue row.
  const structural=queue.children.length!==nodes.length||nodes.some((node,i)=>queue.children[i]!==node);
  if(structural)queue.replaceChildren(...nodes);
  paintIncoming();
  if(structural&&focusTarget){
    const row=nodes.find(item=>item.dataset?.queueId===focusTarget.id);
    const target=row&&Array.from(row.children[1].children)
      .find(item=>item.dataset.queueAction===focusTarget.action);
    (target||queue).focus({preventScroll:true});
  }
  announceQueueMove();
}
let statusRequest=null,statusTimer=null,statusFailures=0;
function scheduleRefresh(){
  clearTimeout(statusTimer);
  if(!csrf||stalePage||document.hidden||roomEvents.healthy())return;
  const delay=statusFailures?Math.min(30000,2000*2**statusFailures+Math.random()*500):2000;
  statusTimer=setTimeout(refresh,Math.max(delay,rateDelayUntil-Date.now()));
}
function makeRoomEvents(env){
  let source=null,retry=null,watch=null,failures=0,last=0,healthy=false;
  const delays=[1000,2000,4000,8000,15000];
  function stop(){
    env.clearTimeout(retry);retry=null;env.clearInterval(watch);watch=null;
    const previous=source;source=null;healthy=false;
    if(previous)previous.close();
  }
  function fail(es){
    // Late callbacks from a closed connection cannot tear down its replacement.
    if(source!==es)return;
    stop();if(!env.canRun())return;
    env.fallback();retry=env.setTimeout(start,delays[Math.min(failures++,4)]);
  }
  function start(){
    if(!env.EventSource||source||!env.canRun())return;
    env.clearTimeout(retry);retry=null;
    const es=new env.EventSource("/api/events");source=es;last=env.now();
    es.addEventListener("state",e=>{
      if(source!==es||!env.canRun())return;
      let d;try{d=JSON.parse(e.data)}catch(_){return}
      if(!d||typeof d.state!=="object"||!d.state)return;
      // Healthy means the frame was usable, not just that bytes arrived.
      try{if(env.apply(d)===false){stop();return}}catch(_){fail(es);return}
      if(source!==es)return;
      last=env.now();healthy=true;failures=0;
    });
    es.onerror=()=>fail(es);
    watch=env.setInterval(()=>{if(source===es&&env.now()-last>30000)fail(es)},5000);
  }
  return {start,stop,healthy:()=>healthy};
}
const roomEvents=makeRoomEvents({
  EventSource:typeof EventSource==="function"?EventSource:null,
  apply:d=>applyStatus(d),
  canRun:()=>!!csrf&&!stalePage&&!document.hidden,
  fallback:()=>scheduleRefresh(),
  setTimeout:(f,ms)=>setTimeout(f,ms),clearTimeout:id=>clearTimeout(id),
  setInterval:(f,ms)=>setInterval(f,ms),clearInterval:id=>clearInterval(id),
  now:()=>Date.now()
});
// Raw markup is also executed by headless browser contract tests before
// server-side placeholders are substituted. Treat that as no preset data.
const ROOM_ACCENTS=(()=>{try{return JSON.parse(__SC_ACCENTS__)}catch(_){return {}}})();
let appliedAccent="";
function applyAccentPreset(value){
  const preset=Object.hasOwn(ROOM_ACCENTS,value)?value:"default";
  const colours=ROOM_ACCENTS[preset];
  if(!colours||preset===appliedAccent)return;
  appliedAccent=preset;
  const root=document.documentElement.style;
  for(const scheme of ["dark","light"]){
    root.setProperty("--sc-user-accent-"+scheme,colours[scheme].accent);
    root.setProperty("--sc-user-on-accent-"+scheme,colours[scheme].on_accent);
  }
}
let roomSnapshotEpoch="",roomSnapshotVersion=-1;
// A delayed poll or SSE frame must never roll a newer same-run film state back.
function acceptRoomSnapshot(d){const epoch=d&&d.stream_epoch,ver=d&&d.state&&d.state.snapshot_version;if(typeof epoch!=="string"||!epoch||epoch.length>64||!Number.isSafeInteger(ver)||ver<0)return true;if(epoch!==roomSnapshotEpoch){roomSnapshotEpoch=epoch;roomSnapshotVersion=ver;return true}if(ver<roomSnapshotVersion)return false;roomSnapshotVersion=ver;return true}
function playbackToggleCopy(state){
  if(state==="PLAYING"||state==="BUFFERING")return ["Pause","Pause playback on the TV or speaker for everyone"];
  if(state==="PAUSED")return ["Resume","Resume playback on the TV or speaker for everyone"];
  return ["Play / pause","Toggle playback on the TV or speaker for everyone"];
}
function renderPlaybackToggle(state){
  const button=document.querySelector('[data-action="play_pause"]');
  if(!button)return;
  const [label,description]=playbackToggleCopy(state);
  if(button.textContent!==label)button.textContent=label;
  if(button.title!==description)button.title=description;
  if(button.getAttribute("aria-label")!==description)button.setAttribute("aria-label",description);
}
function showJoinedRoom(){
  const entering=$("dashboard").hidden;
  if(entering)$("dashboard").hidden=false;
  if(entering)$("login").hidden=true;
  if($("uploadCard").hidden)$("uploadCard").hidden=false;
  if(entering&&!location.hash)$("homeHeading").focus({preventScroll:true});
  if(window.scBootReady)window.scBootReady();
}
const linkForm=$("linkForm");
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkPosting=false,linkAttempt=null,linkSignature="",youtubeSearchBusy=false;
const linkShortcut=$("openLinkAcquisition");
function openLinkAcquisition(){const panel=$("linkAcquisition");if(panel)panel.open=true}
if(linkShortcut)linkShortcut.addEventListener("click",()=>{openLinkAcquisition();$("linkInput").focus()});
function focusContributionControl(id){
  const control=$(id);
  if(control&&!control.disabled)control.focus({preventScroll:true});
}
$("openUploadEntry").addEventListener("click",()=>focusContributionControl("videoFile"));
$("openFindEntry").addEventListener("click",()=>focusContributionControl("findInput"));
document.querySelectorAll("[data-home-link]").forEach(link=>link.addEventListener("click",()=>{
  openLinkAcquisition();
  const input=$("linkInput");
  if(input)setTimeout(()=>input.focus({preventScroll:true}),0);
}));
if(location.hash==="#linkAcquisition")openLinkAcquisition();
window.addEventListener("hashchange",()=>{if(location.hash==="#linkAcquisition")openLinkAcquisition()});
function updateLinkControls(){
  function linkWorkerExplanation(kind){
    const owner=typeof linkOwnerEnabled==="undefined"?null:linkOwnerEnabled;
    const prerequisites=typeof linkLocalPrerequisites==="undefined"?null:linkLocalPrerequisites;
    if(owner?.[kind]===false)return "Ask the host to enable guest downloads in desktop Preferences → Queue.";
    const local=prerequisites?.[kind],missing=[];
    if(local?.engine===false)missing.push(kind==="youtube"?"yt-dlp":"aria2c");
    if(local?.probe===false)missing.push("FFprobe");
    if(local?.isolation===false)missing.push("isolated worker launcher");
    if(missing.length)return "No eligible worker is currently available. Host prerequisites missing at startup: "+missing.join(", ")+". Ask the host to check desktop Preferences → Queue and restart after repair.";
    return "Ask the host to check the acquisition worker in desktop Preferences → Queue. You can keep the link here.";
  }
  const search=$("youtubeSearch"),availability=$("youtubeAvailability");
  if(search&&availability){
    const ready=linkCapabilities.youtube_search??linkCapabilities.youtube;
    search.disabled=false;
    availability.textContent=ready?"Search YouTube explicitly; your house search stays local.":"YouTube search is unavailable. "+linkWorkerExplanation("youtube");
  }
  const magnetSearch=$("magnetSearch"),magnetAvailability=$("magnetAvailability");
  if(magnetSearch&&magnetAvailability){
    magnetSearch.disabled=false;
    magnetAvailability.textContent=linkCapabilities.magnet_search?(linkCapabilities.magnet?"Search titles, artists and subjects across open films and audio.":"Search and copy magnets now; no qualified download worker available."):"Magnet discovery needs a qualified HTTPS search worker and curl. Download readiness is separate.";
  }
  const input=$("linkInput"),consent=$("linkAuthorised"),button=$("linkSubmit"),label=$("linkAvailability");
  if(!input||!consent||!button||!label)return false;
  const value=String(input.value||"").trim();
  // Advisory preflight only; the server remains the validation/policy authority.
  function classify(text){
    const fail=message=>({kind:null,message});
    if(!text)return {kind:null,message:""};
    if(text.length>1500)return fail("This link is too long. Copy the video's share link instead.");
    if(/[\s\x00-\x1f\x7f]/.test(text))return fail("Paste just one link, without surrounding text or spaces. For a title, use Find.");
    const queryValues=(query,key)=>{
      const fields=query.split("&");
      if(fields.length>80)throw Error("Too many link parameters");
      return fields.filter(Boolean).map(field=>{
        const i=field.indexOf("="),decode=x=>decodeURIComponent(x.replace(/\+/g," "));
        return i<0?[decode(field),""]:[decode(field.slice(0,i)),decode(field.slice(i+1))];
      }).filter(pair=>pair[0]===key&&pair[1]).map(pair=>pair[1]);
    };
    try{
      if(/^magnet:/i.test(text)){
        const match=/^magnet:\?([^#]+)$/.exec(text);
        if(match){
          const xt=queryValues(match[1],"xt");
          if(xt.length===1&&/^urn:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})$/i.test(xt[0]))return {kind:"magnet"};
        }
        return fail("This magnet is incomplete or unsupported. Copy a single BitTorrent v1 magnet from its source.");
      }
      const match=/^https:\/\/([^/?#]+)([^?#]*)(?:\?([^#]*))?(?:#.*)?$/.exec(text);
      if(match){
        const host=match[1].toLowerCase().replace(/:443$/,""),path=match[2],query=match[3]||"";
        const youtube=["youtube.com","www.youtube.com","m.youtube.com","youtu.be"].includes(host);
        if(youtube){
          const ids=path==="/watch"&&host!=="youtu.be"?queryValues(query,"v"):[host==="youtu.be"?path.slice(1):path.startsWith("/shorts/")?path.slice(8):""];
          if(ids.length===1&&/^[A-Za-z0-9_-]{11}$/.test(ids[0]))return {kind:"youtube"};
          return fail("Choose one YouTube video or Short, then copy its Share link. Channel and playlist links are not supported.");
        }
        return fail("This website is not supported for downloads here. Use a YouTube video, magnet link, shared library or a file from your device.");
      }
      if(/^http:\/\//i.test(text))return fail("Use the secure HTTPS Share link from the video page.");
      if(/^(?:www\.)?(?:youtube\.com|youtu\.be)\//i.test(text))return fail("Copy the complete YouTube Share link, including https://.");
      return fail("Looking for a title? Use Find. To add a download, paste a YouTube video or magnet link.");
    }catch(_){return fail("The link contains invalid parameters. Copy a fresh Share link and try again.")}
  }
  const intent=classify(value),kind=intent.kind;
  const sourceName=kind==="youtube"?"YouTube":"BitTorrent magnets";
  const sources=[linkCapabilities.youtube?"YouTube":null,linkCapabilities.magnet?"BitTorrent magnets":null].filter(Boolean);
  const allowed=!!(kind&&linkCapabilities[kind]&&linkStorageAvailable!==false);
  input.disabled=linkPosting;consent.disabled=linkPosting;
  button.disabled=!allowed||linkPosting||!consent.checked;
  button.textContent=linkPosting?"Submitting…":kind==="youtube"?"Add YouTube video to Up Next":kind==="magnet"?"Add torrent media to Up Next":"Download and add to Up Next";
  if(linkStorageAvailable===false){
    label.textContent="Download storage is busy or unavailable. Ask whoever runs SmoothCast to check it and restart the room. Existing media is preserved.";
  }else if(value&&!kind){
    label.textContent=intent.message;
  }else if(kind&&!allowed){
    label.textContent=sourceName+" unavailable in this room. "+linkWorkerExplanation(kind);
  }else if(kind){
    label.textContent=sourceName+" recognised. "+(consent.checked?"Ready to request download; playback will not be interrupted.":"Confirm permission to download and add to Up Next.");
  }else{
    label.textContent=sources.length?"Available: "+sources.join(" and ")+".":"Downloads are not ready. Ask the host to enable or check the acquisition worker in desktop Preferences → Queue. You can still add files or use shared libraries.";
  }
  return !button.disabled;
}
function renderLinkJobs(state){
  linkCapabilities={...(state.link_capabilities||{}),youtube_search:state.link_search_available,magnet_search:state.magnet_search_available};
  linkOwnerEnabled=state.link_owner_enabled||null;
  linkLocalPrerequisites=state.link_local_prerequisites||null;
  linkStorageAvailable=state.link_storage_available;
  updateLinkControls();
  const list=$("linkJobs");if(!list||typeof list.replaceChildren!=="function")return;
  const jobs=Array.isArray(state.link_jobs)?state.link_jobs.slice(-24):[];
  const panel=$("linkJobPanel");if(panel)panel.hidden=!jobs.length;
  const signature=JSON.stringify(jobs);
  if(signature===linkSignature)return;linkSignature=signature;
  const stages={pending:"Waiting to start",resolving:"Resolving source / torrent metadata",downloading:"Downloading",verifying:"Checking completed media",queueing:"Submitting to Up Next",ready:"Added to Up Next",failed:"Failed",cancelled:"Cancelled",delivery_uncertain:"Queue acceptance uncertain — check Up Next"};
  // Progress-only snapshots must not destroy a focused or pending action.
  const previous=new Map(Array.from(list.children,row=>[row.dataset.linkJobId,row]));
  // Open for a newly active job, not every progress snapshot. Respect a
  // guest who closes the disclosure while a download continues.
  const active=stage=>["pending","resolving","downloading","verifying","queueing"].includes(stage);
  if(jobs.some(job=>active(job.stage)&&!active(previous.get(String(job.id))?.dataset.linkJobStage)))openLinkAcquisition();
  jobs.slice().reverse().forEach((job,index)=>{
    const id=String(job.id);
    let row=previous.get(id);
    if(!row){
      row=document.createElement("li");row.dataset.linkJobId=id;
      const heading=document.createElement("strong"),detail=document.createElement("p");
      detail.className="muted";
      const meter=document.createElement("progress"),stats=document.createElement("p"),error=document.createElement("p");
      meter.setAttribute("aria-label","Download progress");
      stats.className=error.className="field-hint";
      const action=(verb,success)=>{
        const button=document.createElement("button");
        button.type="button";button.className="secondary tiny";button.textContent=verb==="cancel"?"Cancel download":"Retry download";
        button.addEventListener("click",async()=>{
          if(button.disabled||button.hidden)return;
          button.disabled=true;
          try{const reply=await post("/api/link-jobs/"+verb,{id});showError("linkFeedback",reply.message||success);void refresh()}
          catch(error){showError("linkFeedback",error.message);button.disabled=false}
        });
        return button;
      };
      row.append(heading,detail,meter,stats,error,action("cancel","Cancellation requested"),action("retry","Retry accepted"));
    }
    previous.delete(id);
    row.dataset.linkJobStage=job.stage;
    const [heading,detail,meter,stats,error,cancel,retry]=row.children;
    const setText=(node,value)=>{if(node.textContent!==value)node.textContent=value};
    setText(heading,job.title||"Download");
    const sourceLabel=job.kind==="youtube"?"YouTube":job.kind==="magnet"?"BitTorrent magnet":"Link";
    setText(detail,sourceLabel+" · "+(stages[job.stage]||"State unavailable")+" · "+(job.executor||"Executor unknown"));
    const received=Number.isSafeInteger(job.received)&&job.received>=0?job.received:null;
    const total=Number.isSafeInteger(job.total)&&job.total>0?job.total:null;
    const progressing=job.stage==="downloading"||job.stage==="resolving";
    meter.hidden=stats.hidden=!progressing;
    if(progressing){
      if(received!==null&&total!==null&&received<=total){
        if(meter.max!==total)meter.max=total;
        if(!meter.hasAttribute("value")||meter.value!==received)meter.value=received;
      }else if(meter.hasAttribute("value"))meter.removeAttribute("value");
      const rate=Number.isFinite(job.rate)&&job.rate>0?job.rate:null;
      setText(stats,(received===null?"Waiting for progress":fileUnits(received)+(total===null?" reported":(" / "+fileUnits(total))))+(rate===null?"":" · "+fileUnits(rate)+"/s")+(rate!==null&&received!==null&&total!==null&&total>=received?" · approx. "+clock((total-received)/rate)+" remaining":""));
    }
    error.hidden=!job.error;setText(error,job.error||"");
    for(const [button,allowed,verb] of [[cancel,job.can_cancel,"Cancel"],[retry,job.can_retry,"Retry"]]){
      button.hidden=!allowed;
      if(!allowed)button.disabled=false;
      const label=verb+" "+(job.title||"acquisition");
      if(button.getAttribute("aria-label")!==label)button.setAttribute("aria-label",label);
    }
    const current=list.children[index]||null;
    if(current!==row)list.insertBefore(row,current);
  });
  for(const row of previous.values())row.remove();
}
if(linkForm&&typeof linkForm.addEventListener==="function"){
  $("linkInput").addEventListener("input",updateLinkControls);
  $("linkAuthorised").addEventListener("change",updateLinkControls);
  linkForm.addEventListener("submit",async event=>{
    event.preventDefault();if(!updateLinkControls())return;
    const url=$("linkInput").value.trim();if(!url)return;
    if(!linkAttempt||linkAttempt.url!==url)linkAttempt={url,id:"link-"+Date.now()+"-"+Math.random().toString(36).slice(2)};
    linkPosting=true;updateLinkControls();showError("linkFeedback","Sending to the SmoothCast computer…");
    try{
      const result=await post("/api/link-jobs",{url,request_id:linkAttempt.id,authorised:true});
      $("linkInput").value="";$("linkAuthorised").checked=false;linkAttempt=null;
      showError("linkFeedback",result.message||"Download accepted");void refresh();
    }catch(error){showError("linkFeedback",error.message)}
    finally{linkPosting=false;updateLinkControls()}
  });
}
let libraryCopySignature="";
function renderLibraryCopies(state){
  const list=$("libraryCopyRows");if(!list)return;
  const rows=Array.isArray(state.library_copies)?state.library_copies.slice(-24).reverse():null;
  const panel=$("libraryCopiesPanel");if(panel)panel.hidden=!rows?.length;
  const signature=JSON.stringify(rows);if(signature===libraryCopySignature)return;libraryCopySignature=signature;
  if(!rows||!rows.length){list.replaceChildren();return}
  const labels={copying:"Copying and verifying media",ready:"Queue accepted",failed:"Copy failed — try again from Find",cancelled:"Cancelled",uncertain:"Queue acceptance uncertain — check Up Next"};
  list.replaceChildren(...rows.map(row=>{
    const li=document.createElement("li"),title=document.createElement("strong"),detail=document.createElement("p");
    title.textContent=row.title||"Shared media";
    detail.className="field-hint";
    detail.textContent=[labels[row.stage]||"Unknown status",row.origin?"Requested from "+row.origin:"",row.contributor?"Added by "+row.contributor:""].filter(Boolean).join(" · ");
    li.append(title,detail);return li;
  }));
}
let roomTransferSignature=null,serverTransfers=[],localUploads=[],localUploadIndex=0,nowRow=null,incomingPaint=0;
const INCOMING_CHIPS={waiting:"Waiting",paused:"Paused — resume available",retry:"Delivery needs retry",receiving:"Uploading",buffering:"Starting playback",verifying:"Checking",submitting:"Requesting delivery",awaiting_acceptance:"Awaiting host"};
const NOW_CHIPS={PLAYING:"Playing",PAUSED:"Paused",BUFFERING:"Buffering",IDLE:"Preparing"};
function renderRoomTransfers(state){
  const rows=Array.isArray(state.room_transfers)?state.room_transfers.slice(0,24):[];
  const signature=JSON.stringify(rows);
  if(signature!==roomTransferSignature){roomTransferSignature=signature;serverTransfers=rows}
  const active=state.active||state.preparing;
  const key=active?[state.title,state.state,state.receiver,state.preparing].join("|"):"";
  nowRow=active?{id:"now",cls:"now",title:state.title||"Preparing playback…",
    stage:state.preparing&&!state.active?"IDLE":String(state.state||"PLAYING"),
    note:state.receiver?"Playing on "+state.receiver:"",pos:Number(state.position)||0,dur:Number(state.duration)||0,key}:null;
  paintIncomingSoon();
}
function setLocalUploads(files){
  localUploads=Array.from(files||[],f=>({name:f.name,size:f.size,received:0,stage:"waiting"}));
  localUploadIndex=0;paintIncomingSoon();
}
function retireLocalUpload(index){
  // Keep batch indices stable. The host owns accepted queue/playback rows.
  if(localUploads[index]){
    localUploads[index]=null;
    paintIncomingSoon();
  }
}
function localUploadProgress(phase,received,total,note,transferId){
  if(!localUploads.length)return;
  if(phase==="choose"){if(!(total>0)){localUploads=[];paintIncomingSoon()}return}
  const m=/^File (\d+) of/.exec(note||"");
  if(m)localUploadIndex=Math.max(0,Number(m[1])-1);
  const row=localUploads[localUploadIndex];if(!row)return;
  row.stage=/^(Paused|Resumable)/.test(note)?"paused":/^Action not confirmed/.test(note)?"retry":
    ({prepare:"waiting",transfer:"receiving",verify:"verifying",deliver:"submitting"}[phase]||row.stage);
  if(typeof transferId==="string"&&/^[0-9a-f]{24}$/.test(transferId))row.transferId=transferId;
  row.received=Number(received)||0;row.size=Number(total)||row.size;
  paintIncomingSoon();
}
function paintIncomingSoon(){
  if(incomingPaint)return;
  incomingPaint=requestAnimationFrame(()=>{incomingPaint=0;paintIncoming()});
}
function paintIncoming(){
  const q=queueElement;if(!q)return;
  const byId=new Map(localUploads.filter(l=>l?.transferId).map(l=>[l.transferId,l]));
  const seen=new Set(serverTransfers.map(r=>r.id));
  const rows=[];
  if(nowRow)rows.push(nowRow);
  for(const r of serverTransfers){
    const own=byId.get(r.id);
    const stage=own&&["paused","retry"].includes(own.stage)?own.stage:r.stage;
    rows.push({id:"s"+r.id,cls:"incoming",title:r.title||"Incoming media",stage,
      received:Number(r.received)||0,size:Number(r.size)||0,
      note:[own?"From this device":"",r.batch_total>1?"File "+r.batch_index+" of "+r.batch_total:"",r.intent==="queue"?"Up Next":"Play now"].filter(Boolean).join(" · ")});
  }
  localUploads.forEach((l,i)=>{if(l&&!seen.has(l.transferId))rows.push({id:"l"+i+"|"+l.name,cls:"incoming",title:l.name,stage:l.stage,
    received:l.received,size:l.size,note:"From this device"})});
  const summary=typeof $==="function"?$("queueTransferSummary"):null;
  if(summary){
    const count=rows.filter(row=>row.cls==="incoming").length;
    const attention=rows.some(row=>["paused","retry"].includes(row.stage));
    const copy=count?count+" incoming file"+(count===1?"":"s")+(attention?" · Your transfer needs attention":" · progress shown below"):"No active uploads";
    if(summary.textContent!==copy)summary.textContent=copy;
  }
  const old=new Map(Array.from(q.querySelectorAll(":scope > li.pinned"),li=>[li.dataset.incomingId,li]));
  const empty=q.querySelector(":scope > li.empty");
  if(empty&&empty.hidden!==rows.length>0)empty.hidden=rows.length>0;
  rows.forEach((row,index)=>{
    let li=old.get(row.id);
    if(!li){
      li=document.createElement("li");li.className="queue-item pinned "+row.cls;li.dataset.incomingId=row.id;
      const text=document.createElement("div"),detail=document.createElement("div"),chip=document.createElement("span");
      text.append(document.createElement("strong"),detail);detail.className="muted";chip.className="chip";
      const side=document.createElement("div");side.className="queue-actions";side.append(chip);
      li.append(text,side,document.createElement("progress"));
    }
    old.delete(row.id);
    const [text,side,meter]=li.children,chip=side.firstChild;
    const upload=row.cls==="incoming",pct=row.size>0?Math.floor(row.received*100/row.size):0;
    const byteProgress=upload&&["receiving","buffering","paused","retry"].includes(row.stage);
    const label=upload?(INCOMING_CHIPS[row.stage]||"Waiting")+(byteProgress&&row.size>0?" "+pct+"%":""):(NOW_CHIPS[row.stage]||"Playing");
    if(text.children[0].textContent!==row.title)text.children[0].textContent=row.title;
    const detail=[row.note,byteProgress&&row.size>0?fileUnits(row.received)+" / "+fileUnits(row.size):""].filter(Boolean).join(" · ");
    if(text.children[1].textContent!==detail)text.children[1].textContent=detail;
    if(chip.textContent!==label)chip.textContent=label;
    if(li.dataset.stage!==row.stage)li.dataset.stage=row.stage;
    li.setAttribute("aria-label",row.title+": "+label);
    const total=upload?(byteProgress?row.size:1):row.dur,value=upload?(byteProgress?row.received:(row.stage==="waiting"?0:1)):row.pos;
    meter.hidden=!(total>0);
    if(total>0){if(meter.max!==total)meter.max=total;if(meter.value!==value)meter.value=value}
    const current=q.children[index]||null;
    if(current!==li)q.insertBefore(li,current);
  });
  for(const li of old.values())li.remove();
}
function playbackFeedback(state){
  const feedback=state.cast_feedback;
  if(feedback&&feedback.receiver===state.receiver&&typeof feedback.message==="string"){
    if(feedback.state==="failed")return "Cast failed: "+feedback.message;
    if(feedback.state==="cancelled")return feedback.message;
    if(feedback.state==="preparing"&&state.busy)return feedback.message;
  }
  return "";
}
function quickCastDestinationCopy(receiver){
  return receiver?"Selected screen: "+receiver+". SmoothCast checks availability before sending any file.":
    "No screen selected. Choose one before casting, or add your file to Up Next instead.";
}
function renderQueueDestination(state){
  const quickStatus=$("quickCastStatus"),quickCopy=quickCastDestinationCopy(state.receiver);
  if(quickStatus&&quickStatus.textContent!==quickCopy)quickStatus.textContent=quickCopy;
  const mesh=$("queueMeshLink");
  const target=state.receiver||"No casting target selected";
  const playing=playbackFeedback(state)||(state.state_label||"Playback state unavailable")+(state.active&&state.title?" · "+state.title:"");
  const liveTarget=$("liveRoomTarget"),livePlayback=$("liveRoomPlayback");
  if(liveTarget&&liveTarget.textContent!==target)liveTarget.textContent=target;
  if(livePlayback&&livePlayback.textContent!==playing)livePlayback.textContent=playing;
  // The mesh panel owns visibility. Never infer remote readiness from room selection.
  if(mesh){const details=$("meshDetails");mesh.hidden=!details||details.hidden;}
}
let networkActivityKey=null;
function renderNetworkActivity(entries){
  const streams=Array.isArray(entries)?entries:[],activityRows=$("networkActivityRows");
  // Compare the displayed projection, not fractional receiver timestamps.
  // This list is read-only and privacy-trimmed: row slots need no LAN identity.
  const projected=streams.map(item=>{
    const timing=item.position==null?"":` · ${clock(item.position)}${item.duration==null?"":` / ${clock(item.duration)}`}`;
    return [item.title||"Media title unavailable",`${item.receiver||"Unknown receiver"} · ${item.protocol||"Receiver"} · ${item.state||"ACTIVE"}${timing}${item.is_local?" · This SmoothCast":""}`];
  });
  const signature=JSON.stringify(projected);
  if(signature===networkActivityKey)return;
  networkActivityKey=signature;
  const summary=$("networkActivitySummary");
  const message=streams.length?`${streams.length} active stream${streams.length===1?"":"s"} on reachable receivers`:"Nothing is playing on other TVs or speakers";
  if(summary.textContent!==message)summary.textContent=message;
  if(!projected.length){
    const li=document.createElement("li");
    li.textContent="When someone starts casting on this network, it appears here. Unreachable receivers are omitted.";
    activityRows.replaceChildren(li);
    return;
  }
  projected.forEach(([title,detail],index)=>{
    let li=activityRows.children[index];
    if(!li||li.children.length!==3){
      li=document.createElement("li");
      const heading=document.createElement("strong"),description=document.createElement("span");
      description.className="muted";
      li.append(heading,document.createElement("br"),description);
      const previous=activityRows.children[index];
      if(previous)previous.replaceWith(li);
      else activityRows.append(li);
    }
    if(li.children[0].textContent!==title)li.children[0].textContent=title;
    if(li.children[2].textContent!==detail)li.children[2].textContent=detail;
  });
  while(activityRows.children.length>projected.length)activityRows.lastElementChild.remove();
}
function renderSharedQueue(s){
  const revision=Number.isSafeInteger(s.queue_revision)?s.queue_revision:0;
  renderQueue(s.queue,revision);
  const rows=Array.isArray(s.queue)?s.queue:[];
  const total=Number.isSafeInteger(s.queue_total)?Math.max(rows.length,s.queue_total):rows.length;
  queueTotal=total;
  const shown=Math.min(typeof queueLimit==="number"?queueLimit:100,rows.length);
  const text=rows.length?(shown<total?`${shown} of ${total} shown`:`${total} waiting`):"";
  const count=$("queueCount"),clear=$("clearQueue");
  if(count&&count.textContent!==text)count.textContent=text;
  const empty=!rows.length;
  if(clear.disabled!==empty)clear.disabled=empty;
  renderGlanceQueue(rows,total);
}
function applyStatus(d){
  if(!matchingBuild(d))return false;
  if(!acceptRoomSnapshot(d))return true;
    const s=d.state||{};
    syncScrubPreview(s);
    window.scLivePoster&&window.scLivePoster.update(s,csrf,clientHeaders);
    // Queue and contribution progress are independent of pending transport commands.
    // Do not discard their SSE snapshots while a control is awaiting acknowledgement.
    renderSharedQueue(s);renderRoomTransfers(s);renderLibraryCopies(s);renderLinkJobs(s);
    // Mesh and room observations are read-only and must remain live during a
    // pending local playback command, just like the shared contribution queue.
    renderRoom(s.room);renderPeers(s.peers,s.peer_discovery_available);
    window.scRenderMeshRoom&&window.scRenderMeshRoom(s);window.scRenderNetwork&&window.scRenderNetwork(s);renderNetworkActivity(s.network_activity);
    if(busy)return true;
    applyAccentPreset(s.accent);shortcutState=s;renderExtraTransport(s);
    renderPlaybackToggle(s.state);
    $("subtitlesToggle").disabled=!s.can_toggle_subtitles;
    document.querySelectorAll("[data-subtitle-delay]").forEach(b=>b.disabled=!s.can_delay_subtitles);
    document.querySelectorAll("[data-action]").forEach(b=>{
      const action=b.dataset.action;
      const allowed=action==="stop"?s.can_stop:action==="play_pause"?s.can_play_pause:undefined;
      b.disabled=typeof allowed==="boolean"?!allowed:!!s.busy||!s.active;
    });
    {const al=$("activityLog"),a=Array.isArray(s.activity)?s.activity:[],sig=a.map(x=>x.seq+":"+x.text).join("|");if(al&&al.dataset.sig!==sig){al.dataset.sig=sig;const stick=al.scrollTop+al.clientHeight>=al.scrollHeight-4;al.replaceChildren(...a.map(x=>{const li=document.createElement("li");li.dataset.level=x.level;li.textContent=new Date(x.at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit",second:"2-digit"})+"  "+x.text;return li}));if(stick)al.scrollTop=al.scrollHeight}}
    {const rb=$("recoveryBanner"),r=s.recovery;if(rb){const on=!!(r&&r.show);rb.hidden=!on;rb.dataset.level=on?r.level:"";rb.textContent=on?r.title+" — "+r.detail:""}}
    monitorText("state",playbackFeedback(s)||(!s.active&&s.preparing?"Preparing playback":s.state_label||"State unavailable"));
    const titleCopy=s.active?(s.title||"Media title unavailable"):s.preparing?"Preparing playback…":"Nothing playing";
    monitorText("title",nowPlayingTitle(titleCopy));const titleNode=$("title");if(titleNode.title!==titleCopy)titleNode.title=titleCopy;monitorText("glanceTitle",nowPlayingTitle(titleCopy));
    {const h=$("idleHint");if(h)h.hidden=!!(s.active||s.preparing)||["OFFLINE","ERROR","UNKNOWN","EXTERNAL"].includes(String(s.state||"").toUpperCase())}
    {const d=$("nowDetails"),parts=[];if(s.active&&typeof s.media_details==="string"&&s.media_details)parts.push(s.media_details);if(s.active&&typeof s.media_size==="string"&&s.media_size)parts.push(s.media_size);const t=parts.join(" · ");if(d){d.textContent=t;d.hidden=!t}}
    const receiverCopy=(s.receiver||"—")+(s.active&&mediaKindLabel(s.media_kind)?" · "+mediaKindLabel(s.media_kind):"");
    monitorText("receiver","Playing on: "+receiverCopy);
    monitorText("glanceWhere",s.receiver?receiverCopy:"No TV or speaker yet");
    // Optional lock-screen integration must not prevent core room controls.
    try{syncMediaSession(s)}catch(_){}monitorText("transferRoomState",(s.receiver||"No TV or speaker chosen")+" · "+(s.state_label||"State unavailable"));
    const duration=Number(s.duration)||0,position=projectPosition(s,Number(s.snapshot_age_ms)||0,0);
    const pr=$("progress"),seek=$("seek"),elapsed=$("elapsed"),durationText=$("duration");
    const max=duration||1,value=Math.min(position,duration||position);
    if(pr.max!==max)pr.max=max;
    if(s.active&&!(duration>0)&&s.state==="PLAYING"){if(pr.hasAttribute?.("value")!==false)pr.removeAttribute("value");}
    else if(pr.value!==value||pr.hasAttribute?.("value")===false)pr.value=value;
    if(!editingControls.has("seek")){
      if(Number(seek.max)!==max)seek.max=max;
      if(Number(seek.value)!==value)seek.value=value;
      if(seek.disabled!==(!s.can_seek||!duration))seek.disabled=!s.can_seek||!duration;
      const label=clock(position);if(elapsed.textContent!==label)elapsed.textContent=label;
    }
    const seekable=!!s.can_seek&&duration>0;
    seek.hidden=!seekable;pr.hidden=seekable;
    const seekHelp=$("seekHelp");seekHelp.hidden=seekable||!s.active;
    if(!seekHelp.hidden)monitorText("seekHelp",duration>0?"Position is read-only for this playback session.":"Source duration unavailable; seeking is disabled.");
    const estimated=typeof s.length_label==="string"&&s.length_label.endsWith(" (estimated)");
    const length=duration>0?(estimated?s.length_label:clock(duration)):(typeof s.length_label==="string"&&s.length_label?s.length_label:(s.active?"length not reported":"—"));
    if(durationText.textContent!==length)durationText.textContent=length;
    trackPlayhead(s);
    if(!editingControls.has("volume")){
      const volume=$("volume"),volumeText=$("volumeText"),value=s.volume||0,label=s.volume==null?"Volume unavailable":`${s.volume}%`;
      if(volume.disabled!==(s.volume==null))volume.disabled=s.volume==null;
      if(Number(volume.value)!==value)volume.value=value;
      if(volumeText.textContent!==label)volumeText.textContent=label;
    }
$("musicAutogain").checked=!!s.music_autogain;
renderQueueDestination(s);
window.scRenderScreens&&window.scRenderScreens(s);
if(statusFailures)showError("errorDash","");
statusFailures=0;showJoinedRoom();
  return true;
}
let homePeopleKey=null;
function renderHomePeople(room){
  const host=$("homePeople");if(!host)return;
  const participants=Array.isArray(room?.participants)?room.participants:[];
  const signature=JSON.stringify([room?.me?.id,participants.map(person=>[person.id,person.name,person.color,person.online])]);
  if(signature===homePeopleKey)return;homePeopleKey=signature;
  if(!participants.length){const empty=document.createElement("span");empty.className="muted";empty.textContent="Just you so far.";host.replaceChildren(empty);return}
  host.replaceChildren(...participants.map(person=>{
    const chip=document.createElement("span");chip.className="person"+(person.online?"":" offline");
    const avatar=document.createElement("span");avatar.className="avatar";avatar.style.background=person.color;avatar.textContent=initials(person.name);
    const name=document.createElement("span");name.textContent=person.name+(room.me&&room.me.id===person.id?" (you)":"");
    chip.append(avatar,name);return chip;
  }));
}
async function refresh(){
  clearTimeout(statusTimer);
  if(!csrf||stalePage||document.hidden||statusRequest)return;
  const controller=new AbortController();
  statusRequest=controller;
  const deadline=setTimeout(()=>controller.abort(),5000);
  try{
    const r=await fetch("/api/status",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
    const d=await r.json();
    if(controller.signal.aborted)return;
    if(r.status===401){if(!reloadForChangedBuild(d)){const saved=rejoinName();if(saved)rejoinAfterRestart(saved).then(ok=>{if(!ok)expireSession()});else expireSession()}return}
    if(r.status===429){const seconds=Math.max(1,Number(r.headers.get("Retry-After"))||1);rateDelayUntil=Date.now()+seconds*1000;throw Error("Room updates are busy. Retrying shortly…")}
    if(!r.ok)throw Error(d.error||"Connection lost");
    if(applyStatus(d)===false)return;
    roomEvents.start();
  }catch(err){
    if(!busy&&!document.hidden&&controller.signal.reason!=="superseded"){
      statusFailures=Math.min(statusFailures+1,4);
      showError("errorDash",err.name==="AbortError"?"Room update timed out. Retrying…":err.message);
      if(window.scBootPending&&window.scBootPending())showJoinedRoom();
    }
  }finally{
    clearTimeout(deadline);
    statusRequest=null;
    scheduleRefresh();
  }
}
function initials(name){return (name||"?").trim().split(/\s+/).slice(0,2).map(p=>p[0]).join("").toUpperCase()}
const activityLines=new Map();
let lastRoom=null,participantRenderKey=null;
function renderGlance(room){
  const set=(id,text)=>{const el=$(id);if(el&&el.textContent!==text)el.textContent=text};
  // Playback glance is committed with the authoritative playback snapshot below.
  const people=Array.isArray(room&&room.participants)?room.participants:[];
  const me=room&&room.me&&room.me.id;
  const names=people.filter(p=>p.online&&p.id!==me).map(p=>typeof p.name==="string"?p.name.trim():"").filter(Boolean);
  let who=names.length?"You, "+names.slice(0,2).join(", "):"Just you";
  if(names.length>2)who+=` +${names.length-2} more`;
  set("glanceWho",who);
}
function renderGlanceQueue(items,total){
  const link=$("glanceQueue");if(!link)return;
  const rows=Array.isArray(items)?items:[],first=rows[0];
  const title=first&&typeof first.title==="string"&&first.title.trim()?first.title.trim():"Media";
  const more=Math.max(0,(Number.isSafeInteger(total)?Math.max(total,rows.length):rows.length)-1);
  const text=rows.length?(title+(more?` · +${more} more`:"")):"Nothing waiting";
  const label=rows.length?`Up Next: ${title}${more?`, ${more} more waiting`:""}. Open queue`:"Up Next is empty. Open queue";
  if(link.textContent!==text)link.textContent=text;
  if(link.getAttribute("aria-label")!==label)link.setAttribute("aria-label",label);
}
let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null;
function renderMagnetSettings(data){
  const policy=data.policy,health=data.health||{};
  if(data.defaults)magnetDefaults=data.defaults;
  if(!policy)return;
  $("magnetSettingArchive").checked=policy.archive;
  $("magnetSettingWebtorrent").checked=policy.webtorrent;
  $("magnetSettingDht").checked=policy.dht;
  $("magnetSettingLimit").value=String(policy.result_limit);
  $("magnetSettingTrackers").value=policy.trackers.join("\n");
  if(data.tracker_book){$("magnetSettingHarvested").checked=data.tracker_book.enabled;
    $("magnetBookStatus").textContent=data.tracker_book.count+" of "+data.tracker_book.capacity+" public trackers kept, refreshed daily from published lists and ranked by uptime and use. The best "+data.tracker_book.active_limit+" are tried in order for new downloads after yours. Each tracker learns your IP and the selected infohash."}
  renderMagnetHealth(health);
}
function renderMagnetHealth(health){
  for(const [key,id] of [["archive","magnetHealthArchive"],["webtorrent","magnetHealthWebtorrent"]]){
    const row=health[key];if(!row){$(id).textContent="";continue}
    const when=row.last_success?new Date(row.last_success*1000).toLocaleString():"Not yet verified";
    $(id).textContent=row.origin+" · "+(row.ready?"Ready to try":"Cooling down")+" · Last success: "+when;
  }
}
async function loadMagnetSettings(){
  if(magnetSettingsLoaded||magnetSettingsLoading||!csrf||stalePage)return;
  magnetSettingsLoading=true;const session=csrf;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok||session!==csrf||lastRoom?.can_rename!==true)return;
    renderMagnetSettings(data);$("magnetSettingsPanel").hidden=false;magnetSettingsLoaded=true;
  }catch(_){/* host can retry after the next room update */}
  finally{magnetSettingsLoading=false}
}
$("magnetSettingsDefaults").addEventListener("click",()=>{if(magnetDefaults)renderMagnetSettings({policy:magnetDefaults})});
$("magnetSettingsRefresh").addEventListener("click",async()=>{
  if(!csrf||stalePage||lastRoom?.can_rename!==true||magnetSettingsLoading)return;
  const session=csrf,button=$("magnetSettingsRefresh"),status=$("magnetSettingsStatus");
  button.disabled=true;magnetSettingsLoading=true;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Provider health unavailable.");
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetHealth(data.health||{});status.textContent="Provider health refreshed. Unsaved settings preserved."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not refresh provider health."}
  finally{button.disabled=false;magnetSettingsLoading=false}
});
$("magnetSettingsForm").addEventListener("submit",async event=>{
  event.preventDefault();if(!csrf||stalePage||lastRoom?.can_rename!==true)return;
  const save=$("magnetSettingsSave"),status=$("magnetSettingsStatus"),session=csrf;
  if(save.disabled)return;
  save.disabled=true;status.textContent="Saving magnet settings…";
  const policy={archive:$("magnetSettingArchive").checked,webtorrent:$("magnetSettingWebtorrent").checked,
    dht:$("magnetSettingDht").checked,result_limit:Number($("magnetSettingLimit").value),
    trackers:$("magnetSettingTrackers").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean),
    use_harvested_trackers:$("magnetSettingHarvested").checked};
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetSettings(data);status.textContent="Saved. Applies to new searches and acquisitions on this computer."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{save.disabled=false}
});
let hostSettingsLoaded=false,hostSettingsLoading=false;
function renderHostSettings(values){
  for(const [key,value] of Object.entries(values||{})){
    const input=$("hostSetting-"+key);if(!input)continue;
    if(input.type==="checkbox")input.checked=value===true;
    else input.value=String(value);
    input.disabled=false;
    if(!input.dataset.bound){input.dataset.bound="1";input.addEventListener("change",()=>saveHostSetting(key,input))}
  }
}
async function loadHostSettings(){
  if(hostSettingsLoaded||hostSettingsLoading||!csrf||stalePage)return;
  hostSettingsLoading=true;
  try{
    const response=await fetch("/api/settings",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Host settings are unavailable");
    renderHostSettings(data.settings);
    const controls=$("hostSettingsControls"),status=$("hostSettingsStatus");
    if(controls)controls.hidden=false;
    if(status)status.textContent="Saved on this computer. Changes apply to its interface immediately.";
    const storage=$("hostStorageReadout"),path=$("hostStoragePath");
    if(storage&&path&&typeof data.settings.storage_folder==="string"){
      path.textContent=data.settings.storage_folder;storage.hidden=false;
    }
  }catch(_){const controls=$("hostSettingsControls");if(controls)controls.hidden=true}
  finally{hostSettingsLoaded=true;hostSettingsLoading=false}
}
async function saveHostSetting(key,input){
  if(stalePage||!csrf)return;
  input.disabled=true;$("hostSettingsStatus").textContent="Saving host setting…";
  const value=input.type==="checkbox"?input.checked:input.value;
  try{
    const data=await post("/api/settings",{key,value});
    renderHostSettings(data.settings);
    $("hostSettingsStatus").textContent="Saved on this computer. Changes apply to its interface immediately.";
  }catch(error){$("hostSettingsStatus").textContent=error.message||"Could not save this setting.";input.disabled=false}
}
function renderRoomIdentity(room){
  const canRename=room?.can_rename===true;
  const hostControls=$("hostSettingsControls");
  if(!canRename&&hostControls)hostControls.hidden=true;
  if(canRename)void loadHostSettings();
  const magnetSettings=$("magnetSettingsPanel");
  if(magnetSettings){if(canRename)void loadMagnetSettings();else{magnetSettings.hidden=true;magnetSettingsLoaded=false}}
  const renameLink=$("roomRenameLink"),renameForm=$("roomNameForm"),renameInput=$("roomNameInput");
  if(renameLink)renameLink.hidden=!canRename;
  if(renameForm)renameForm.hidden=!canRename;
  if(typeof room?.name!=="string"||!room.name.trim())return;
  const name=room.name;
  const title=name==="Your room"?"Join the house":"Join "+name;
  const heading=$("homeHeading");
  if(heading&&heading.textContent!==name)heading.textContent=name;
  const join=$("joinTitle");
  if(join&&join.textContent!==title)join.textContent=title;
  if(renameInput&&document.activeElement!==renameInput&&renameInput.value!==name)renameInput.value=name;
}
function renderRoom(room){lastRoom=room;renderRoomIdentity(room);renderGlance(room);if(window.updateTick)window.updateTick();renderHomePeople(room);const people=$("people");const participants=Array.isArray(room?.participants)?room.participants:[];
const signature=JSON.stringify([room?.me?.id,participants.map(person=>[person.id,person.name,person.color,person.online])]);
if(signature!==participantRenderKey){participantRenderKey=signature;people.replaceChildren();for(const person of participants){const chip=document.createElement("span");chip.className="person"+(person.online?"":" offline");const avatar=document.createElement("span");avatar.className="avatar";avatar.style.background=person.color;avatar.textContent=initials(person.name);const name=document.createElement("span");name.textContent=person.name+(room.me&&room.me.id===person.id?" (you)":"");chip.append(avatar,name);people.append(chip)}}const activity=$("activity");if(room&&room.activity){const filter=$("activityFilter").value,events=[...room.activity].filter(e=>activityMatches(e,filter)).slice(-12);$("activityEmpty").hidden=events.length>0||!room.activity.length;const keep=new Set(events.map(e=>e.seq));for(const [seq,line] of activityLines)if(!keep.has(seq)){line.remove();activityLines.delete(seq)}for(const event of events){let line=activityLines.get(event.seq);if(!line){line=document.createElement("div");line.className="ev";const time=document.createElement("time"),text=document.createElement("span");text.textContent=describe(event);line.append(time,text);activityLines.set(event.seq,line)}const time=line.firstChild,label=ago(event.at);if(time.textContent!==label)time.textContent=label;if(time.dataset.at!==String(event.at)){time.dataset.at=String(event.at);time.title=new Date(event.at*1000).toLocaleString()}}[...events].reverse().forEach((event,index)=>{const line=activityLines.get(event.seq);if(activity.children[index]!==line)activity.insertBefore(line,activity.children[index]||null)})}}
$("activityFilter").addEventListener("change",()=>{if(lastRoom)renderRoom(lastRoom)});
let peerRenderKey=null;
function renderPeers(peers,available){
  const list=$("peers");
  const entries=available&&Array.isArray(peers)?peers:[];
  // Discovery snapshots often repeat during playback. Only fields rendered by
  // this list affect its DOM; heartbeat age and unrelated metadata do not.
  const signature=JSON.stringify([!!available,entries.map(peer=>[peer.id,peer.name,!!peer.compatible,peer.compatible?peer.url:null])]);
  if(signature===peerRenderKey)return;
  peerRenderKey=signature;
  const focused=document.activeElement;
  if(!entries.length){
    const message=available?"No other SmoothCast computers found on this network yet.":"Nearby-computer discovery is unavailable on this network. This room still works.";
    if(list.firstElementChild?.className==="empty"&&list.firstElementChild.textContent===message)return;
    const empty=document.createElement("li");
    empty.className="empty";
    empty.textContent=message;
    list.replaceChildren(empty);
    return;
  }
  const counts=new Map();
  for(const peer of entries){
    const key=peer.name.toLowerCase();
    counts.set(key,(counts.get(key)||0)+1);
  }
  const rows=new Map(Array.from(list.children,row=>[row.dataset.peerId,row]));
  const ordered=[];
  for(const peer of entries){
    const row=rows.get(peer.id)||document.createElement("li");
    rows.delete(peer.id);
    if(row.dataset.peerId!==peer.id)row.dataset.peerId=peer.id;
    const label=peer.name+(counts.get(peer.name.toLowerCase())>1?" · "+peer.id.slice(0,6):"");
    if(peer.compatible){
      let link=row.firstElementChild;
      if(!link){
        link=document.createElement("a");
        link.target="_blank";
        link.rel="noopener noreferrer";
        row.replaceChildren(link,document.createTextNode(" · video upload and Cast control after PIN"));
      }
      if(link.textContent!==label)link.textContent=label;
      if(link.getAttribute("href")!==peer.url)link.href=peer.url;
    }else{
      const message=label+" · incompatible version";
      if(row.textContent!==message)row.textContent=message;
    }
    ordered.push(row);
  }
  for(const row of rows.values())row.remove();
  ordered.forEach((row,index)=>{
    const current=list.children[index]||null;
    if(row!==current)list.insertBefore(row,current);
  });
  if(focused&&list.contains(focused)&&document.activeElement!==focused){
    focused.focus({preventScroll:true});
  }
}
function activityMatches(event,filter){const d=(event&&event.data)||{},type=event&&event.type;if(!filter||filter==="all")return true;if(filter==="problems")return type==="action"&&(d.outcome==="rejected"||d.outcome==="uncertain");const a=String(d.action||"");if(filter==="queue")return type==="voted"||(type==="action"&&a.startsWith("queue_"));if(filter==="playback")return type==="action"&&!a.startsWith("queue_");if(filter==="people")return ["joined","left","renamed","screen"].includes(type);return false}
function describe(event){const d=event.data||{},name=d.name||"Someone",q=d.title?" \u201c"+d.title+"\u201d":"";switch(event.type){case "joined":return name+(d.reconnected?" reconnected":" joined");case "left":return name+" left";case "renamed":return "You are now "+name;case "voted":return name+(d.voted===false?" removed a vote from":" voted for")+(q||" an item");case "action":{const a=d.action||"";const words={queue_play:"played"+q+" now",queue_remove:"removed"+q,queue_move:"moved"+q,queue_next:"queued"+q+" next",queue_add_key:"added"+q,queue_clear:"cleared Up Next",play_pause:"paused or resumed playback",stop:"stopped playback",seek:"changed the playback position",volume:"changed the volume",mute:"toggled mute",next:"skipped to the next item",previous:"went back to the previous item",music_autogain:"changed music normalisation"};const sentence=name+" "+(words[a]||"used "+(a||"a control").replaceAll("_"," "));const result={accepted:"request accepted; confirmation pending",rejected:"request refused",uncertain:"receiver confirmation unavailable",confirmed:"confirmed"}[d.outcome];return result?sentence+" \u00b7 "+result:sentence}case "screen":return name+" used a browser screen";default:return name+" updated the room"}}
function ago(at){const s=Math.max(0,Date.now()/1000-Number(at));if(!Number.isFinite(s))return "";if(s<45)return "just now";if(s<3600)return Math.max(1,Math.round(s/60))+" min ago";return new Date(at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})}
function showShortcutHelp(){
  const dialog=$("shortcutsHelp"),list=$("shortcutsList");
  if(!list.children.length)for(const entry of SHORTCUTS){
    const item=document.createElement("li"),description=document.createElement("span"),key=document.createElement("kbd");
    description.textContent=entry.description;
    key.textContent=entry.label==="space"?"Space":entry.label==="question"?"?":entry.label;
    item.append(description,key);
    list.append(item);
  }
  if(!dialog.open)dialog.showModal();
}
$("shortcutsClose").addEventListener("click",()=>$("shortcutsHelp").close());

function shortcutCommand(action,state,seek,volume){
  if(!state||state.busy||!state.active)return null;
  if(action==="seek_back"||action==="seek_forward"){
    if(!state.can_seek||!Number.isFinite(state.duration)||state.duration<=0)return null;
    const delta=action==="seek_back"?-10:10;
    return {action:"seek",value:Math.max(0,Math.min(state.duration,seek+delta))};
  }
  if(action==="volume_up"||action==="volume_down"){
    if(state.volume==null||!Number.isFinite(volume))return null;
    return {action:"volume",value:Math.max(0,Math.min(100,volume+(action==="volume_up"?5:-5)))};
  }
  if(action==="mute"&&state.volume==null)return null;
  if(["play_pause","next","previous","mute"].includes(action))return {action};
  return null;
}

const extraTransportClient="transport-"+Date.now().toString(36)+"-"+Math.random().toString(36).slice(2);
let extraTransportSequence=0;
function extraTransportEnvelope(action,state,seek,volume){
  if(!["seek_back","seek_forward","mute"].includes(action)||!state||
    typeof state.session_id!=="string"||!/^[a-f0-9]{32}$/.test(state.session_id)||
    !Number.isSafeInteger(state.revision)||state.revision<0)return null;
  if(action!=="mute"&&!Number.isFinite(seek))return null;
  const command=shortcutCommand(action,state,seek,volume);
  if(!command)return null;
  return {action:command.action,client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,
    payload:command.value===undefined?{}:{value:command.value}};
}
const extraTransportControls=[["seekBackTen","seek_back"],["seekForwardTen","seek_forward"],["toggleMute","mute"]];
function renderExtraTransport(state){
  renderChapters(state);
  renderAudioTracks(state);
  renderSubtitleTracks(state);
  renderPicture(state);
  const valid=state&&typeof state.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  for(const [id,action] of extraTransportControls){
    const button=$(id),disabled=!valid||!shortcutCommand(action,state,0,0);
    if(button&&button.disabled!==disabled)button.disabled=disabled;
  }
}
function renderChapters(state){
  const row=$("chapterRow"),pick=$("chapterJump");if(!row||!pick)return;
  const list=state&&state.active&&state.can_seek&&Array.isArray(state.chapters)?state.chapters.filter(c=>c&&Number.isFinite(c.start)&&c.start>=0):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!list.length,disabled=hidden||!valid||!shortcutCommand("seek_forward",state,0,0);
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  // A focused select may retain the user's selection only for the same
  // session and the same actual chapter choices, not merely the same count.
  const sig=JSON.stringify([state?.session_id||"",list.map(c=>[c.start,c.title||"Chapter"])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    list.forEach((c,i)=>{const o=document.createElement("option");o.value=String(c.start);o.textContent=(i+1)+". "+(c.title||"Chapter")+" · "+clock(c.start);pick.append(o)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const pos=Number(state.position)||0;let at=0;list.forEach((c,i)=>{if(c.start<=pos+0.5)at=i});
  if(pick.selectedIndex!==at)pick.selectedIndex=at;
}
function renderAudioTracks(state){
  const row=$("audioTrackRow"),pick=$("audioTrackJump");if(!row||!pick)return;
  const tracks=state&&Array.isArray(state.audio_tracks)?state.audio_tracks.filter(t=>
    t&&typeof t.id==="string"&&/^t[0-9a-f]{12}$/.test(t.id)&&typeof t.label==="string"):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!tracks.length,disabled=hidden||!valid||!state.can_select_audio_track||state.busy;
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  const sig=JSON.stringify([state?.session_id||"",tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    const automatic=document.createElement("option");automatic.value="off";automatic.textContent="Auto (file default)";pick.append(automatic);
    tracks.forEach(track=>{const option=document.createElement("option");option.value=track.id;option.textContent=track.label+(track.available?"":` · ${track.reason||"Unavailable"}`);option.disabled=!track.available;pick.append(option)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const selected=typeof state.selected_audio_track==="string"?state.selected_audio_track:"off";
  const next=Array.from(pick.options).findIndex(option=>option.value===selected);
  if(next>=0&&pick.selectedIndex!==next)pick.selectedIndex=next;
}
function renderSubtitleTracks(state){
  const row=$("subtitleTrackRow"),pick=$("subtitleTrackJump");if(!row||!pick)return;
  const tracks=state&&Array.isArray(state.subtitle_tracks)?state.subtitle_tracks.filter(t=>
    t&&typeof t.id==="string"&&/^t[0-9a-f]{12}$/.test(t.id)&&typeof t.label==="string"):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!tracks.length,disabled=hidden||!valid||!state.can_select_subtitle_track||state.busy;
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  const sig=JSON.stringify([state?.session_id||"",tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    const automatic=document.createElement("option");automatic.value="off";automatic.textContent="Auto (file default)";pick.append(automatic);
    tracks.forEach(track=>{const option=document.createElement("option");option.value=track.id;option.textContent=track.label+(track.available?"":` · ${track.reason||"Unavailable"}`);option.disabled=!track.available;pick.append(option)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const selected=typeof state.selected_subtitle_track==="string"?state.selected_subtitle_track:"off";
  const next=Array.from(pick.options).findIndex(option=>option.value===selected);
  if(next>=0&&pick.selectedIndex!==next)pick.selectedIndex=next;
}
function renderPicture(state){
  const open=$("pictureOpen"),dialog=$("pictureDialog");if(!open||!dialog)return;
  const bounds=state&&state.picture_bounds&&typeof state.picture_bounds==="object"?state.picture_bounds:{};
  const values=state&&state.picture&&typeof state.picture==="object"?state.picture:{};
  const can=Boolean(state&&state.can_adjust_picture);
  if(open.disabled===can)open.disabled=!can;
  dialog.querySelectorAll("input[data-picture-key]").forEach(input=>{
    const key=input.dataset.pictureKey,range=bounds[key];
    if(Array.isArray(range)&&range.length===2&&Number.isFinite(range[0])&&Number.isFinite(range[1])){
      input.min=String(range[0]);input.max=String(range[1]);
    }
    if(input.disabled===can)input.disabled=!can;
    const value=Number(values[key]);
    if(Number.isFinite(value)&&input.value!==String(value))input.value=String(value);
  });
}
$("chapterJump")?.addEventListener("change",()=>{
  const pick=$("chapterJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const start=Number(pick.value);if(!Number.isFinite(start)||start<0||!state.active||!state.can_seek||
    !Array.isArray(state.chapters)||!state.chapters.some(c=>c&&c.start===start))return;
  const signature=JSON.stringify([state.session_id,state.chapters.filter(c=>c&&Number.isFinite(c.start)&&c.start>=0).map(c=>[c.start,c.title||"Chapter"])]);
  if(pick.dataset.sig!==signature)return;
  void act("seek",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{value:start}});
});
$("audioTrackJump")?.addEventListener("change",()=>{
  const pick=$("audioTrackJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||!state.can_select_audio_track||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const value=pick.value;
  if(value!=="off"&&(!/^t[0-9a-f]{12}$/.test(value)))return;
  const tracks=Array.isArray(state.audio_tracks)?state.audio_tracks:[];
  if(value!=="off"&&!tracks.some(track=>track&&track.id===value&&track.available))return;
  const signature=JSON.stringify([state.session_id,tracks.filter(t=>t&&typeof t.id==="string"&&typeof t.label==="string").map(t=>[t.id,t.label,t.available,t.reason])]);
  if(pick.dataset.sig!==signature)return;
  void act("audio_track",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{track_id:value}});
});
$("subtitleTrackJump")?.addEventListener("change",()=>{
  const pick=$("subtitleTrackJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||!state.can_select_subtitle_track||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const value=pick.value;
  if(value!=="off"&&(!/^t[0-9a-f]{12}$/.test(value)))return;
  const tracks=Array.isArray(state.subtitle_tracks)?state.subtitle_tracks:[];
  if(value!=="off"&&!tracks.some(track=>track&&track.id===value&&track.available))return;
  const signature=JSON.stringify([state.session_id,tracks.filter(t=>t&&typeof t.id==="string"&&typeof t.label==="string").map(t=>[t.id,t.label,t.available,t.reason])]);
  if(pick.dataset.sig!==signature)return;
  void act("subtitle_track",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{track_id:value}});
});
$("pictureOpen")?.addEventListener("click",()=>$("pictureDialog").showModal());
$("pictureDialog")?.addEventListener("change",event=>{
  const input=event.target,state=shortcutState;
  if(!(input instanceof HTMLInputElement)||!input.dataset.pictureKey)return;
  if(busy||stalePage||!csrf||!state||!state.can_adjust_picture||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const key=input.dataset.pictureKey,value=Number(input.value);
  const range=state.picture_bounds&&state.picture_bounds[key];
  if(!Array.isArray(range)||!Number.isFinite(value)||value<range[0]||value>range[1])return;
  void act("picture",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{key,value}});
});
for(const [id,action] of extraTransportControls){
  $(id)?.addEventListener("click",()=>{
    if(busy||stalePage||!csrf||editingControls.has("seek"))return;
    const command=extraTransportEnvelope(action,shortcutState,Number($("seek").value),Number($("volume").value));
    if(!command)return;
    const {action:transportAction,...envelope}=command;
    void act(transportAction,undefined,envelope);
  });
}
window.addEventListener("keydown",event=>{
  if(event.defaultPrevented||event.repeat||event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
  if(event.target instanceof Element&&event.target.closest("input,textarea,select,button,[contenteditable],[role=textbox],[role=slider]"))return;
  if($("shortcutsHelp").open)return;
  const key=event.key.length===1?event.key.toLowerCase():event.key;
  const shortcut=shortcutMap.get(key);
  if(!shortcut)return;
  event.preventDefault();
  if(shortcut.action==="help"){showShortcutHelp();return;}
  const command=shortcutCommand(shortcut.action,shortcutState,Number($("seek").value),Number($("volume").value));
  if(!command||stalePage||!csrf||busy){
    showError($("dashboard").hidden?"error":"errorDash","This shortcut is unavailable until the room and the TV or speaker are ready.");
    return;
  }
  if(["play_pause","next","previous"].includes(command.action)){
    const button=document.querySelector('[data-action="'+command.action+'"]');
    if(!button||button.disabled){
      showError("errorDash","This control is not available right now.");
      return;
    }
  }
  act(command.action,command.value);
});

$("subtitlesOpen").addEventListener("click",()=>$("subtitlesDialog").showModal());
let subtitlePending=false;
async function changeSubtitles(action,payload){
  const state=shortcutState;
  const feedback=$("subtitleFeedback");
  if(subtitlePending||!state||!csrf||stalePage)return;
  subtitlePending=true;
  try{
    const response=await post("/api/action",{
      action,payload,client_id:extraTransportClient,
      command_id:"subtitle-"+(++extraTransportSequence),
      expected_session_id:state.session_id,expected_revision:state.revision
    });
    feedback.textContent=response.message||"Subtitle command accepted.";
  }catch(err){feedback.textContent=err.message;}
  finally{subtitlePending=false;}
}
$("subtitlesToggle").addEventListener("click",()=>changeSubtitles("subtitle_toggle",{}));
document.querySelectorAll("[data-subtitle-delay]").forEach(button=>{
  button.addEventListener("click",()=>changeSubtitles("subtitle_delay",{value:Number(button.dataset.subtitleDelay)}));
});

async function act(action,value,extra={}){
  if(!csrf||stalePage){showError("errorDash","Reconnect to control this room");return}
  // Queue edits are revision-fenced on the server, independently of transport.
  const queueEdit=["queue_remove","queue_move","queue_next","queue_clear"].includes(action);
  if(queueEdit&&extra.queue_revision===undefined){
    extra={...extra,queue_revision:queueRevision};
  }
  if(busy&&!queueEdit){
    // Stop supersedes waiting playback changes, not unrelated queue edits.
    if(action==="stop")for(const [key,pending] of pendingControls){
      if(["queue_play","play_pause","seek","next","previous"].includes(pending.action))pendingControls.delete(key);
    }
    const key=action+":"+(extra.id||"");
    if(action!=="stop"&&!pendingControls.has(key)&&pendingControls.size>=16){
      showError("errorDash","Too many controls are waiting; try again shortly");
      return;
    }
    pendingControls.delete(key);
    pendingControls.set(key,{action,value,extra});
    showError("errorDash","Control waiting; your latest change will be sent");
    return;
  }
  if(Date.now()<rateDelayUntil){
    showError("errorDash","Too many controls at once. Try again shortly.");
    return;
  }
  if(!queueEdit)busy=true;
  showError("errorDash",action==="stop"?"Requesting Stop…":action==="queue_play"?"Requesting playback…":"Sending command…");
  if(!queueEdit)statusRequest?.abort("superseded");
  try{
    const body={action,...extra};
    if(queueEdit){
      body.queue_revision=extra.queue_revision;
      body.queue_command_id="q"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36);
    }
    if(value!==undefined)body.value=value;
    const result=await post("/api/action",body);
    showError("errorDash",result.message||"Command accepted");
    if(action.startsWith("queue_"))$("queueFeedback").textContent=result.message||"Queue change accepted; updating the list…";
    if(["queue_move","queue_next"].includes(action)&&pendingQueueAnnouncement&&
       pendingQueueAnnouncement.id===String(extra.id||"")){
      pendingQueueAnnouncement.accepted=true;
      announceQueueMove();
      if(pendingQueueAnnouncement)
        $("queueFeedback").textContent="Move accepted; waiting for the updated Up Next order.";
    }
  }catch(err){
    showError("errorDash",err.message);
    if(action.startsWith("queue_"))$("queueFeedback").textContent="Queue action was not applied: "+err.message;
    if(["queue_move","queue_next"].includes(action)&&pendingQueueAnnouncement&&
       pendingQueueAnnouncement.id===String(extra.id||""))pendingQueueAnnouncement=null;
  }
  finally{
    if(queueEdit){
      void refresh();
    }else{
      busy=false;
    if(pendingControls.size&&csrf&&!stalePage){
      const first=pendingControls.has("stop:")?"stop:":pendingControls.keys().next().value;
      const next=pendingControls.get(first);
      pendingControls.delete(first);
      if(next)void act(next.action,next.value,next.extra);
    }else refresh();
    }
  }
}
function confirmClearQueue(){
  const count=queueState.length;
  if(!count)return false;
  return window.confirm(`Clear ${count} waiting item${count===1?"":"s"} from Up Next for everyone? This does not stop what is currently playing.`);
}
$("clearQueue").addEventListener("click",()=>{
  if(confirmClearQueue())void act("queue_clear");
});
document.querySelectorAll("[data-action]").forEach(b=>b.addEventListener("click",()=>act(b.dataset.action)));
for(const id of ["seek","volume"]){
  const control=$(id);
  control.addEventListener("pointerdown",()=>editingControls.add(id));
  control.addEventListener("input",()=>editingControls.add(id));
  control.addEventListener("pointercancel",()=>editingControls.delete(id));
  control.addEventListener("blur",()=>editingControls.delete(id));
}
// Preview source-film time while dragging, without ever issuing a seek.
// A cancelled pointer gesture must not submit a delayed change event.
let seekCanceled=false;
// Lazy stills: one browser request in flight, latest position wins.
let previewToken=null,previewWanted=null,previewTimer=null,previewSettle=null,previewFlight=null,previewLastAt=0;
const previewPanel=$("scrubPreview"),previewCanvas=$("scrubFrame");
function previewVisible(){const dash=$("dashboard");return !!(previewToken&&csrf&&!stalePage&&!document.hidden&&previewPanel.open&&!previewPanel.hidden&&(!dash?.dataset.roomBlade||dash.dataset.roomBlade==="homePanel"))}
function clearScrubPreview(){
  clearTimeout(previewTimer);clearTimeout(previewSettle);
  previewTimer=null;previewSettle=null;previewWanted=null;
  if(previewFlight)previewFlight.abort();
  previewCanvas.hidden=true;
  previewCanvas.getContext("2d")?.clearRect(0,0,previewCanvas.width,previewCanvas.height);
}
function syncScrubPreview(s){
  const next=s.can_preview&&typeof s.preview_id==="string"?s.preview_id:null;
  if(next===previewToken)return;
  clearScrubPreview();previewToken=next;previewPanel.hidden=!next;
  monitorText("scrubPreviewStatus","Move the playback position to preview a frame.");
  if(!next)previewPanel.open=false;
  else if(previewPanel.open&&typeof s.position==="number")queueScrubPreview(s.position);
}
function scheduleScrubPreview(){
  if(!previewWanted||!previewVisible()||previewFlight||previewTimer!==null)return;
  previewTimer=setTimeout(()=>{previewTimer=null;void fetchScrubPreview()},Math.max(0,400-(performance.now()-previewLastAt)));
}
function queueScrubPreview(position,exact=false){
  if(!previewVisible()||!Number.isFinite(position)||position<0)return;
  previewWanted={position,exact,tries:0};scheduleScrubPreview();
}
function scrubAt(position){
  if(!previewToken||!Number.isFinite(position)||position<0)return;
  previewPanel.open=true;queueScrubPreview(position,false);
  clearTimeout(previewSettle);
  previewSettle=setTimeout(()=>queueScrubPreview(position,true),300);
}
async function fetchScrubPreview(){
  if(!previewVisible()||!previewWanted||previewFlight)return;
  const wanted=previewWanted,token=previewToken,session=csrf,controller=new AbortController();
  previewFlight=controller;previewLastAt=performance.now();
  const deadline=setTimeout(()=>controller.abort(),5000);
  const current=()=>token===previewToken&&session===csrf&&previewVisible()&&!controller.signal.aborted;
  try{
    const r=await fetch("/api/preview",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":session,...clientHeaders},body:JSON.stringify({preview_id:token,position:wanted.position,exact:wanted.exact}),signal:controller.signal});
    if(!current())return;
    if(r.status===202||r.status===429){
      if(previewWanted===wanted&&++wanted.tries>=12){previewWanted=null;monitorText("scrubPreviewStatus","Frame unavailable. Move the playhead to retry.");}
      else if(previewCanvas.hidden)monitorText("scrubPreviewStatus","Preparing frame…");
      return;
    }
    if(!r.ok||r.headers.get("Content-Type")!=="image/jpeg"){
      if(previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable for this position.");}
      return;
    }
    const rawStamp=r.headers.get("X-Preview-Position"),stamp=Number(rawStamp),blob=await r.blob();
    if(!current())return;
    if(rawStamp===null||!Number.isFinite(stamp)||blob.size>262144||typeof createImageBitmap!=="function"){
      if(previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable in this browser.");}
      return;
    }
    const bitmap=await createImageBitmap(blob);
    try{
      const latest=previewWanted;
      if(!current()||!latest||Math.abs(stamp-latest.position)>6){if(latest===wanted&&++wanted.tries>=12)previewWanted=null;return;}
      previewCanvas.width=Math.min(320,bitmap.width);
      previewCanvas.height=Math.max(1,Math.round(bitmap.height*previewCanvas.width/bitmap.width));
      previewCanvas.getContext("2d").drawImage(bitmap,0,0,previewCanvas.width,previewCanvas.height);
      previewCanvas.hidden=false;
      previewCanvas.setAttribute("aria-label","Video frame at "+clock(stamp));
      monitorText("scrubPreviewStatus","Frame at "+clock(stamp));
      if(previewWanted===wanted){
        if(!wanted.exact||Math.abs(stamp-wanted.position)<=0.05)previewWanted=null;
        else if(++wanted.tries>=12)previewWanted=null;
      }
    }finally{bitmap.close()}
  }catch(_){
    if(current()&&previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable. Move the playhead to retry.");}
  }finally{
    clearTimeout(deadline);
    if(previewFlight===controller)previewFlight=null;
    if(previewWanted===wanted&&controller.signal.aborted)previewWanted=null;
    scheduleScrubPreview();
  }
}
previewPanel.addEventListener("toggle",()=>{
  if(!previewPanel.open){clearScrubPreview();return}
  if(!editingControls.has("seek")&&playhead&&typeof playhead.s.position==="number")queueScrubPreview(projectPosition(playhead.s,playhead.age,performance.now()-playhead.at));
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)clearScrubPreview()});
function cancelSeekPreview(){
  seekCanceled=true;
  editingControls.delete("seek");
  const pos=playhead
    ?projectPosition(playhead.s,playhead.age,performance.now()-playhead.at)
    :Math.max(0,Number($("progress").value)||0);
  $("seek").value=pos;
  $("elapsed").textContent=clock(pos);
}
function commitSeekPreview(){
  const value=Number($("seek").value);
  editingControls.delete("seek");
  if(seekCanceled){cancelSeekPreview();seekCanceled=false;return}
  if(!Number.isFinite(value)||value<0)return;
  $("elapsed").textContent=clock(value);
  void act("seek",value); // zero is valid; exactly one mutation on commit
}
$("seek").addEventListener("pointerdown",()=>{seekCanceled=false});
$("seek").addEventListener("input",()=>{
  if(!seekCanceled)$("elapsed").textContent=clock(Number($("seek").value));
  if(!seekCanceled)scrubAt(Number($("seek").value));
});
$("seek").addEventListener("pointercancel",cancelSeekPreview);
$("seek").addEventListener("keydown",event=>{
  if(event.key==="Escape"){event.preventDefault();cancelSeekPreview()}
});
$("seek").addEventListener("change",commitSeekPreview);
let volumeTimer=null,lastVolumeSent=0,volumePending=null;
function flushVolume(){
  volumeTimer=null;
  if(volumePending===null)return;
  const value=volumePending;
  volumePending=null;
  lastVolumeSent=Date.now();
  void act("volume",value);
}
function queueVolume(value){
  volumePending=value;
  if(volumeTimer===null){
    volumeTimer=setTimeout(flushVolume,Math.max(0,150-(Date.now()-lastVolumeSent)));
  }
}
$("volume").addEventListener("input",()=>{
  const value=Number($("volume").value);
  $("volumeText").textContent=value+"%";
  queueVolume(value);
});
$("volume").addEventListener("change",()=>{
  editingControls.delete("volume");
  queueVolume(Number($("volume").value));
});
let profileEdit=null;
function resetProfileEdit(){
  profileEdit=null;
  $("saveDisplayName").disabled=false;
  $("profileStatus").textContent="";
}
function resetRoomNameEdit(){
  roomRenameEdit=null;
  const button=$("saveRoomName"),feedback=$("roomNameStatus"),link=$("roomRenameLink"),form=$("roomNameForm");
  if(button)button.disabled=false;
  if(feedback)feedback.textContent="";
  if(link)link.hidden=true;
  if(form)form.hidden=true;
}
async function saveProfileName(event){
  event.preventDefault();
  if(!csrf||stalePage||profileEdit?.session===csrf)return;
  const input=$("displayName"),button=$("saveDisplayName"),feedback=$("profileStatus");
  const submitted=input.value,request={session:csrf};
  profileEdit=request;button.disabled=true;feedback.textContent="Updating name…";
  const current=()=>profileEdit===request&&csrf===request.session&&!stalePage;
  try{
    const data=await post("/api/profile",{name:submitted});
    if(!current())return;
    const confirmed=data.participant?.name;
    if(typeof confirmed!=="string"||!confirmed.trim())throw Error("Host did not confirm the name");
    // Preserve edits made while this request was in flight.
    if(input.value===submitted)input.value=confirmed;
    showJoinedName(confirmed);
    try{localStorage.setItem("sc_name",confirmed)}catch(_){}
    feedback.textContent="Display name updated.";
    refresh();
  }catch(error){if(current())feedback.textContent=error.message||"Could not update name. Try again."}
  finally{if(profileEdit===request){profileEdit=null;button.disabled=false}}
}
$("nameForm").addEventListener("submit",saveProfileName);
let roomRenameEdit=null;
async function saveRoomName(event){
  event.preventDefault();
  if(!csrf||stalePage||roomRenameEdit?.session===csrf)return;
  const input=$("roomNameInput"),button=$("saveRoomName"),feedback=$("roomNameStatus");
  const submitted=input.value.trim(),request={session:csrf};
  if(!submitted){feedback.textContent="Enter a room name.";input.focus();return}
  roomRenameEdit=request;button.disabled=true;feedback.textContent="Saving room name…";
  const current=()=>roomRenameEdit===request&&csrf===request.session&&!stalePage;
  try{
    const data=await post("/api/room/rename",{name:submitted});
    if(!current())return;
    if(data.room?.can_rename!==true||typeof data.room.name!=="string")throw Error("The host did not confirm the room name.");
    if(input.value.trim()===submitted)input.value=data.room.name;
    renderRoomIdentity(data.room);
    feedback.textContent="Room name updated for everyone in this room.";
    refresh();
  }catch(error){if(current())feedback.textContent=error.message||"Could not rename this room. Try again."}
  finally{if(roomRenameEdit===request){roomRenameEdit=null;button.disabled=false}}
}
$("roomNameForm").addEventListener("submit",saveRoomName);
$("musicAutogain").addEventListener("change",()=>act("music_autogain",$("musicAutogain").checked));
// A bounded, in-page diagnostic trail. Never log cookies, CSRF, upload IDs
// or paths. Host ACKs and browser send progress are deliberately separate.
let transferEvents=[];
function monitorText(id,value){const node=$(id),text=String(value);if(node&&node.textContent!==text)node.textContent=text;}
function transferEvent(message){
  const stamp=new Date().toLocaleTimeString();
  transferEvents.push(stamp+"  "+message);
  if(transferEvents.length>24)transferEvents.shift();
  monitorText("transferEvents",transferEvents.slice().reverse().join("\n"));
}
function resetTransferMonitor(){
  transferEvents=[];
  monitorText("transferFileName","No active file");
  monitorText("transferOperation","Idle");
  monitorText("transferElapsed","—");
  monitorText("transferInFlight","—");
  monitorText("transferResponse","—");
  monitorText("transferDelivery","Not submitted");
  monitorText("transferAck","—");
  monitorText("transferRoomState","Awaiting room status");
  monitorText("transferEvents","Choose a file to begin. Events appear here as they happen.");
}
function transferOperationName(method,path){
  if(method==="PUT")return "Sending chunk / waiting for disk";
  if(method==="GET")return "Checking saved host offset";
  if(method==="DELETE")return "Cancelling upload";
  return path.endsWith("/complete")?"Finalising media and submitting action":"Reserving host storage";
}
function uploadTransport(path,options){
  // XHR exposes sender-side progress. Keep Fetch for headless/older clients.
  if(options.method!=="PUT"||typeof XMLHttpRequest==="undefined")return fetch(path,options);
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();
    xhr.open(options.method,path,true);
    for(const [name,value] of Object.entries(options.headers))xhr.setRequestHeader(name,value);
    const abort=()=>xhr.abort();
    const finish=(callback,value)=>{
      options.signal.removeEventListener("abort",abort);
      callback(value);
    };
    let lastProgressPaint=-Infinity;
    xhr.upload.onprogress=event=>{
      const total=event.lengthComputable?event.total:options.body.size;
      const done=event.lengthComputable&&event.loaded===event.total;
      const now=performance.now();
      // Sender progress is diagnostic only; bound DOM writes to 10 Hz
      // without slowing network transfer or suppressing the last event.
      if(!done&&now-lastProgressPaint<100)return;
      lastProgressPaint=now;
      monitorText("transferInFlight",fileUnits(event.loaded)+" of "+fileUnits(total)+" (not yet confirmed)");
      if(done)monitorText("transferOperation","Chunk sent — waiting for host storage");
    };
    xhr.onload=()=>finish(resolve,{
      status:xhr.status,ok:xhr.status>=200&&xhr.status<300,
      headers:{get:name=>xhr.getResponseHeader(name)},
      json:async()=>JSON.parse(xhr.responseText),
    });
    xhr.onerror=()=>finish(reject,Error("Connection to SmoothCast interrupted"));
    xhr.onabort=()=>finish(reject,Error("Upload request interrupted"));
    if(options.signal.aborted){reject(Error("Upload request interrupted"));return;}
    options.signal.addEventListener("abort",abort,{once:true});
    xhr.send(options.body);
  });
}
// The route planner supplies an owner-bound source ID only after consent.
// Retain the selected File object for the entire generation; never read from
// the live picker again, and never treat a different file as a reconnect.
async function runBrowserRangeSource(file,sourceId,signal,onBytes=()=>{}){
  const token=/^[A-Za-z0-9_-]{32}$/;
  if(!file||!Number.isSafeInteger(file.size)||file.size<=0||
     typeof file.slice!=="function"||!token.test(sourceId)||!signal)
    throw Error("Invalid browser media source");
  const session=csrf,base="/api/browser-source/"+sourceId;
  if(!session||stalePage)throw Error("Room access expired");
  const current=()=>!signal.aborted&&!stalePage&&csrf===session;
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function request(path,method,body){
    if(!current())throw Error("Browser source cancelled");
    const controller=new AbortController();
    const abort=()=>controller.abort();
    signal.addEventListener("abort",abort,{once:true});
    const timer=setTimeout(abort,5000);
    try{
      return await fetch(path,{method,body,credentials:"same-origin",cache:"no-store",
        headers:{"X-CSRF-Token":session,...clientHeaders,
          ...(method==="PUT"?{"Content-Type":"application/octet-stream"}:{})},
        signal:controller.signal});
    }finally{
      clearTimeout(timer);
      signal.removeEventListener("abort",abort);
    }
  }
  let failures=0;
  while(current()){
    try{
      const response=await request(base+"/poll","GET");
      if([401,403,404].includes(response.status))return "source-ended";
      if(response.status===429){await sleep(1000);continue}
      if(!response.ok)throw Error("Range poll failed");
      const receipt=await response.json();
      if(!current())break;
      if(!receipt||receipt.ok!==true)throw Error("Invalid range poll receipt");
      const range=receipt.request;
      if(range===null){failures=0;await sleep(125);continue}
      const {id,offset,length}=range||{};
      if(typeof id!=="string"||!token.test(id)||
         !Number.isSafeInteger(offset)||offset<0||
         !Number.isSafeInteger(length)||length<1||length>262144||
         offset>file.size-length)
        throw new TypeError("Invalid decoder byte range");
      const bytes=file.slice(offset,offset+length);
      if(bytes.size!==length)throw new TypeError("Selected file changed");
      const reply=await request(base+"/"+id,"PUT",bytes);
      if(!current())break;
      if([401,403,404].includes(reply.status))return "source-ended";
      if(reply.status===429){await sleep(1000);continue}
      if(reply.status===409){failures=0;continue} // Expired or already answered.
      if(!reply.ok)throw Error("Range reply failed");
      const acknowledged=await reply.json();
      if(!current())break;
      if(!acknowledged||acknowledged.ok!==true)throw Error("Invalid range reply receipt");
      failures=0;
      onBytes(length);
    }catch(error){
      if(!current())break;
      if(error instanceof TypeError||++failures>=5)throw error;
      await sleep(Math.min(1000,125*2**failures));
    }
  }
  return "cancelled";
}
async function uploadRequest(method,path,body,headers={}){
  if(stalePage)throw Error("Reload required");
  if(!csrf)throw Object.assign(Error("Room access expired"),{status:401});
  const controller=new AbortController();activeUploadController=controller;
  let timedOut=false;
  const deadline=setTimeout(()=>{timedOut=true;controller.abort();},60000);
  const operation=transferOperationName(method,path),started=Date.now();
  monitorText("transferOperation",operation);
  monitorText("transferInFlight",method==="PUT"?"Sending…":"—");
  monitorText("transferElapsed","0 sec");
  if(method!=="PUT")transferEvent(operation);
  const tick=setInterval(()=>monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec"),500);
  try{
    const response=await uploadTransport(path,{method,credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf,...clientHeaders,...headers},body,signal:controller.signal});
    monitorText("transferResponse","HTTP "+response.status);
    let data;
    try{data=await response.json()}catch(_){
      throw Object.assign(Error("The SmoothCast computer sent an unreadable reply."),{status:response.status, retryAfter:1});
    }
    if(data?.code==="client_reload_required")showUpdateNotice();
    if(!response.ok||!data||data.ok===false)throw Object.assign(Error(response.status===429?"Upload requests are busy. Retrying shortly…":data?.error||"Upload request failed"),{status:response.status,code:data?.code,retryAfter:Math.max(1,Number(response.headers.get("Retry-After"))||1)});
    const validReceipt=validUploadProgress(data.received,data.size);
    if(method==="PUT"&&!validReceipt)
      throw Error("The SmoothCast computer sent an unexpected reply. Resume to check where the upload got to.");
    if(validReceipt)monitorText("transferAck",fileUnits(data.received));
    if(method==="PUT")monitorText("transferInFlight","Chunk acknowledged by host");
    else transferEvent(operation+" · HTTP "+response.status);
    monitorText("transferOperation","Host response received");
    return data;
  }catch(error){
    if(timedOut)error=Object.assign(Error("The SmoothCast computer did not respond within 60 seconds"),{status:408});
    const message=error?.message||"Unknown upload failure";
    monitorText("transferOperation","Request interrupted");
    monitorText("transferResponse",(error?.status?"HTTP "+error.status+": ":"")+message);
    transferEvent(operation+" · "+(error?.status?"HTTP "+error.status+" · ":"")+message);
    throw error;
  }finally{
    clearTimeout(deadline);clearInterval(tick);
    monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec");
    if(activeUploadController===controller)activeUploadController=null;
  }
}
async function sendChunk(path,file,offset,end){
  const body=file.slice(offset,end),headers={"Content-Type":"application/octet-stream","Content-Range":`bytes ${offset}-${end-1}/${file.size}`};
  for(let attempt=0;;attempt++){
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("PUT",path,body,headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="upload.disk_full"||(error.status&&error.status<500&&![408,409,429].includes(error.status)))throw error;
      if(attempt===4||cancelUpload||!csrf)throw error;
      if(typeof transferEvent==="function")transferEvent("Retry "+(attempt+1)+" of 4 — checking the saved host offset");
      showError("uploadStatus","Connection interrupted. Retrying…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(250*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
      try{
        const state=await uploadRequest("GET",path);
        if(state.received===end)return state;
        if(state.received!==offset){
          throw Object.assign(Error("Upload position changed. Choose the file again to resume safely."),{status:409,offsetMismatch:true});
        }
      }catch(statusError){
        if(statusError.offsetMismatch||statusError.status===404||statusError.status===401||statusError.status===403)throw statusError;
      }
    }
  }
}
// The final room action (queue or play) is idempotent server-side, so a
// transient busy or network error must be retried instead of stalling a
// multi-file batch after every byte has already arrived.
async function completeUpload(path,queueOnly,headers){
  for(let attempt=0;;attempt++){
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("POST",path+"/complete",JSON.stringify({queue:queueOnly}),headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="client_reload_required")throw error;
      const transient=!error.status||error.status>=500||[408,409,429].includes(error.status);
      if(!transient||attempt===4||cancelUpload||!csrf)throw error;
      transferEvent("Retry "+(attempt+1)+" of 4 — confirming room acceptance");
      showError("uploadStatus","The room is busy. Retrying the queue request…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(500*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
    }
  }
}
// Keep only upload metadata. The server still owns the offset and checks the cookie.
async function uploadStorage(mode, operation){
  try{
    const db=await new Promise((resolve,reject)=>{
      const request=indexedDB.open("smoothcast-uploads",1);
      request.onupgradeneeded=()=>request.result.createObjectStore("pending",{keyPath:"id"});
      request.onsuccess=()=>resolve(request.result);
      request.onerror=()=>reject(request.error);
    });
    try{
      return await new Promise((resolve,reject)=>{
        const transaction=db.transaction("pending",mode);
        const request=operation(transaction.objectStore("pending"));
        transaction.oncomplete=()=>resolve(request.result);
        transaction.onabort=()=>reject(transaction.error);
      });
    }finally{db.close()}
  }catch(_){return undefined}
}
const UPLOAD_FINGERPRINT_BYTES=64*1024;
async function firstChunkHash(file,chunkSize,version=3){
  // Recognition only, NOT a content digest. v3 samples first, middle and last
  // blocks to reject most accidental file substitutions without an 8 MiB hash
  // on the browser main thread; bytes read are bounded to 192 KiB.
  if(version===3){
    const width=Math.min(file.size,UPLOAD_FINGERPRINT_BYTES);
    const offsets=[0,Math.floor((file.size-width)/2),file.size-width];
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const offset of [...new Set(offsets)]){
      // Include sample position so moving blocks cannot alias each other.
      for(let n=offset;n>0;n=Math.floor(n/256)){
        const byte=n%256;
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      const bytes=new Uint8Array(await file.slice(offset,offset+width).arrayBuffer());
      for(const byte of bytes){
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      await new Promise(resolve=>setTimeout(resolve,0));
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  if(version===2){
    // Existing v2 IndexedDB records used only the first 64 KiB.
    const bytes=new Uint8Array(await file.slice(0,Math.min(file.size,UPLOAD_FINGERPRINT_BYTES)).arrayBuffer());
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const byte of bytes){
      a=Math.imul(a^byte,0x01000193);
      b=Math.imul(b^byte,0x85ebca6b);
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  // Legacy v1 FNV-1a 64 over the full negotiated chunk. Yield for UI health.
  // Corrupt/stale IndexedDB records must never trigger an unbounded legacy hash.
  const count=Math.min(file.size,chunkSize,8*1024*1024);
  let hash=0xcbf29ce484222325n;
  for(let offset=0;offset<count;offset+=16*1024){
    const bytes=new Uint8Array(await file.slice(offset,Math.min(count,offset+16*1024)).arrayBuffer());
    for(const byte of bytes)hash=BigInt.asUintN(64,(hash^BigInt(byte))*0x100000001b3n);
    await new Promise(resolve=>setTimeout(resolve,0));
  }
  return hash.toString(16).padStart(16,"0");
}
async function matchesPendingFile(file,upload){
  return file.name===upload.name&&file.size===upload.size&&file.lastModified===upload.lastModified
    &&await firstChunkHash(file,upload.chunkSize,upload.hashVersion||1)===upload.hash;
}
// Real host-ingest stages. Mesh forwarding is not claimed until #569 supplies a route.
const TRANSFER_STAGES=["choose","prepare","transfer","verify","deliver"];
let pauseRequested=false;
let transferSample=null;
function fileUnits(bytes){
  if(!Number.isFinite(bytes)||bytes<0)return "—";
  if(bytes<1024)return Math.floor(bytes)+" B";
  const units=["KiB","MiB","GiB","TiB"];
  let size=bytes,index=-1;
  do{size/=1024;index++}while(size>=1024&&index<units.length-1);
  return size.toFixed(size<10?1:0)+" "+units[index];
}
function transferView(phase,received=0,total=0,note="",queueOnly=$("uploadQueue").checked){
  localUploadProgress(phase,received,total,note,pendingUpload?.roomTransferId);
  const stage=TRANSFER_STAGES.includes(phase)?phase:"choose";
  const index=TRANSFER_STAGES.indexOf(stage);
  for(const item of ($("transferSteps")?.children||[])){
    const offset=TRANSFER_STAGES.indexOf(item.dataset.stage);
    item.classList.toggle("done",offset<index);
    item.classList.toggle("active",offset===index);
    if(offset===index)item.setAttribute("aria-current","step");
    else item.removeAttribute("aria-current");
  }
  const valid=Number.isSafeInteger(total)&&total>0&&Number.isSafeInteger(received)&&received>=0&&received<=total;
  const pct=valid?Math.floor(received*100/total):0;
  $("uploadProgress").max=valid?total:1;
  $("uploadProgress").value=valid?received:0;
  $("transferPercent").textContent=valid?pct+"%":"—";
  $("transferBytes").textContent=valid?fileUnits(received)+" of "+fileUnits(total):"No file selected";
  $("transferDestination").textContent=queueOnly?"Up Next":
    batchCastTargetName?batchCastTargetName+" (requested; playback unconfirmed)":"TV or speaker (pending)";
  const names={choose:"Choose media",prepare:"Preparing private transfer",transfer:"Sending to the SmoothCast computer",verify:"Checking received media",deliver:"Submitting to shared room"};
  $("transferStage").textContent=names[stage]+(note?" · "+note:"");
  if(stage==="transfer"&&valid){
    const now=performance.now();
    if(!transferSample||received<transferSample.received||transferSample.total!==total)
      transferSample={at:now,received,total,rate:0};
    const elapsed=(now-transferSample.at)/1000,delta=received-transferSample.received;
    if(elapsed>=0.5&&delta>0){
      const instant=delta/elapsed;
      transferSample.rate=transferSample.rate?transferSample.rate*0.65+instant*0.35:instant;
      transferSample.at=now;transferSample.received=received;
    }
    const rate=transferSample.rate;
    $("transferRate").textContent=rate>0?fileUnits(rate)+"/s":"Measuring speed…";
    const seconds=rate>0?(total-received)/rate:Infinity;
    $("transferEta").textContent=received===total?"Bytes received":Number.isFinite(seconds)&&seconds<86400
      ?"About "+(seconds<60?Math.max(1,Math.ceil(seconds))+" sec":Math.ceil(seconds/60)+" min")+" remaining":"ETA calculating…";
  }else{
    if(stage==="choose"||stage==="prepare")transferSample=null;
    $("transferRate").textContent="—";
    $("transferEta").textContent=stage==="verify"?"Checking…":stage==="deliver"?"Awaiting result":"—";
  }
}
const MAX_UPLOAD_CHUNK_BYTES=8*1024*1024;
const MIN_UPLOAD_CHUNK_BYTES=256*1024;
const DEFAULT_UPLOAD_CHUNK_BYTES=1024*1024;
const UPLOAD_CHUNK_TARGET_MS=750;
function uploadDeviceChunkLimit(serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  if(!validUploadChunkSize(serverLimit))serverLimit=MAX_UPLOAD_CHUNK_BYTES;
  const memory=arguments.length>1?deviceMemory:
    (typeof navigator!=="undefined"?navigator.deviceMemory:undefined);
  const memoryLimit=Number.isFinite(memory)&&memory>0
    ?Math.floor(memory*1024*1024):DEFAULT_UPLOAD_CHUNK_BYTES;
  const limit=Math.min(MAX_UPLOAD_CHUNK_BYTES,serverLimit);
  return Math.max(Math.min(MIN_UPLOAD_CHUNK_BYTES,limit),Math.min(limit,memoryLimit));
}
function initialUploadChunkSize(serverLimit=MAX_UPLOAD_CHUNK_BYTES,preferred=DEFAULT_UPLOAD_CHUNK_BYTES){
  const limit=uploadDeviceChunkLimit(serverLimit);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  const start=validUploadChunkSize(preferred)?preferred:DEFAULT_UPLOAD_CHUNK_BYTES;
  return Math.max(minimum,Math.min(limit,start));
}
function nextUploadChunkSize(current,bytes,elapsedMs,serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  const limit=uploadDeviceChunkLimit(serverLimit,deviceMemory);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  if(!validUploadChunkSize(current)||!Number.isFinite(bytes)||bytes<=0||
    !Number.isFinite(elapsedMs)||elapsedMs<=0)return Math.max(minimum,
      Math.min(limit,validUploadChunkSize(current)?current:DEFAULT_UPLOAD_CHUNK_BYTES));
  const target=Math.round((bytes/elapsedMs*UPLOAD_CHUNK_TARGET_MS)/(64*1024))*64*1024;
  const lower=Math.max(minimum,Math.floor(current/2));
  const upper=Math.min(limit,Math.ceil(current*1.5));
  return Math.max(lower,Math.min(upper,Math.max(minimum,Math.min(limit,target))));
}
function validUploadChunkSize(size){
  return Number.isSafeInteger(size)&&size>0&&size<=MAX_UPLOAD_CHUNK_BYTES;
}
function validUploadProgress(value,size){
  return Number.isSafeInteger(size)&&size>0&&size<=2**40
    &&Number.isSafeInteger(value)&&value>=0&&value<=size;
}
function validSavedUpload(record){
  return record&&typeof record.id==="string"&&/^[A-Za-z0-9_-]{32}$/.test(record.id)
    &&typeof record.name==="string"&&record.name.length>0
    &&validUploadChunkSize(record.chunkSize)
    &&validUploadProgress(record.received,record.size);
}
async function clearPendingUpload(){
  const id=pendingUpload?.id;
  pendingUpload=null;
  if(id)await uploadStorage("readwrite",store=>store.delete(id));
}
async function restoreUpload(){
  if(uploading||!csrf)return;
  const session=csrf;
  uploading=true;
  updateUploadControls();
  try{
    const records=await uploadStorage("readonly",store=>store.getAll());
    // IndexedDB is client-controlled and may contain stale/malformed entries.
    // Validate *before* sorting; a null entry must never crash room restoration.
    const candidates=Array.isArray(records)?records.filter(validSavedUpload):[];
    const started=record=>Number.isSafeInteger(record.started)&&record.started>=0?record.started:0;
    candidates.sort((a,b)=>started(b)-started(a));
    for(const record of candidates){
      if(csrf!==session)return;
      try{
        const state=await uploadRequest("GET","/api/uploads/"+record.id);
        if(csrf!==session)return;
        if(!validUploadProgress(state.received,record.size)){
          showError("uploadStatus","Saved upload progress is invalid. Reload to check it again.");
          return;
        }
        const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
        pendingUpload={...record,chunkSize:initialUploadChunkSize(serverLimit,record.chunkSize),
          received:state.received,queueOnly:state.queue_only??record.queueOnly,roomTransferId:state.room_transfer_id};
        setLocalUploads([{name:record.name,size:record.size}]);
        monitorText("transferFileName",record.name);
        monitorText("transferDelivery",pendingUpload.queueOnly?"Up Next requested":"Play now requested");
        transferEvent("Interrupted upload found; choose the original file to resume");
        $("uploadQueue").checked=pendingUpload.queueOnly;
        transferView("transfer",state.received,record.size,"Resumable");
        showError("uploadStatus",`Choose ${record.name} again to resume from ${state.received} bytes.`);
        return;
      }catch(error){
        if(error.status===404){await uploadStorage("readwrite",store=>store.delete(record.id));continue}
        // Avoid exposing stored filenames until the current cookie has been checked.
        if(csrf===session&&!stalePage)showError("uploadStatus","Could not check for interrupted uploads. Reload to try again.");
        return;
      }
    }
  }finally{finishUpload()}
}
function updateUploadControls(){
  const files=batchFiles?batchFiles.slice(batchIndex):Array.from($("videoFile").files);
  const file=files[0],audio=files.length>0&&files.every(item=>/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(item.name));
  const invalid=files.find(item=>!Number.isSafeInteger(item.size)||item.size<=0||!/\.(mp4|m4v|mkv|mov|avi|webm|ts|mpeg|mpg|wmv|mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(item.name));
  const target=typeof shortcutState!=="undefined"?shortcutState?.receiver:null;
  // Audio is always queued per file, but a mixed selection may still request
  // playback of video. Never overwrite a locked batch's requested intent.
  if(audio&&!batchFiles&&!pendingUpload)$("uploadQueue").checked=true;
  const resumeLabel=pendingUpload&&(pendingUpload.received===pendingUpload.size
    ?"Retry queue / playback request":`Resume ${pendingUpload.name} (${Math.floor(pendingUpload.received*100/pendingUpload.size)}%)`);
  const summary=$("uploadSelectionSummary");
  if(summary){
    summary.textContent=invalid?("Cannot add "+invalid.name+": "+(invalid.size<=0?"the file is empty.":"choose a supported video or audio file.")+" Select files again; nothing has been sent."):files.length?files.length+" file"+(files.length===1?"":"s")+" selected · "+
      (typeof fileUnits==="function"?fileUnits(files.reduce((sum,item)=>sum+item.size,0)):"")+
      (audio||$("uploadQueue").checked?" · Add to Up Next":" · Play video on "+(target||"the selected room receiver (not yet confirmed)")+"; audio joins Up Next")+(files.length===1?" · "+file.name:""):
      pendingUpload?"Choose the original file to resume.":"No files selected. Choose a video or audio file to begin.";
  }
  $("uploadButton").disabled=uploading||!file||!!invalid;
  $("uploadButton").textContent=resumeLabel||(batchFiles?"Continue upload batch":($("uploadQueue").checked?"Upload and add":"Upload and cast"));
  $("videoFile").disabled=uploading||!!batchFiles;
  $("videoFile").multiple=!pendingUpload||!!batchFiles;
  $("uploadQueue").disabled=uploading||!!batchFiles||!!pendingUpload||!!audio;
  const destination=$("transferDestination");
  if(destination&&file&&!uploading&&!pendingUpload&&!batchFiles)destination.textContent=$("uploadQueue").checked||audio?"Up Next":target?target+" (requested)":"TV or speaker (pending)";
  const pause=$("pauseUpload");if(pause){pause.hidden=!uploading||!pendingUpload;pause.disabled=cancelUpload;}
  $("cancelUpload").hidden=!pendingUpload&&!batchFiles;
  $("cancelUpload").disabled=cancelUpload;
}
let batchCastTarget=null,batchCastTargetName=null,quickCastIntent=false;
function chooseQueueUpload(){
  if(uploading||pendingUpload||batchFiles){
    showError("uploadStatus","Finish or cancel your existing transfer first.");
    return false;
  }
  quickCastIntent=false;
  $("uploadQueue").checked=true;
  updateUploadControls();
  $("videoFile").focus({preventScroll:true});
  return true;
}
$("quickQueueUpload").addEventListener("click",chooseQueueUpload);
$("openUploadEntry").addEventListener("click",()=>{if(chooseQueueUpload())$("videoFile").click();});
function recoverUnstartedCast(error){
  // A target fence can fail after confirmation but before the first upload
  // is created. Retain the file input, discard only the obsolete cast intent.
  if(error.status!==409||error.code==="client_reload_required"||pendingUpload||
      !batchFiles||batchIndex!==0||batchQueueOnly||!batchCastTarget)return false;
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;batchCastTarget=null;batchCastTargetName=null;
  return true;
}
$("uploadCastNow").addEventListener("click",()=>{
  if(uploading||pendingUpload||batchFiles){location.hash="#uploadCard";showError("uploadStatus","Finish or cancel your existing transfer first.");return}
  quickCastIntent=true;
  location.hash="#uploadCard";
  $("videoFile").click();
});
$("videoFile").addEventListener("cancel",()=>{quickCastIntent=false;});
function resetUploadBatch(){
  batchCastTarget=null;batchCastTargetName=null;quickCastIntent=false;
  resetTransferMonitor();
  pendingUpload=null;
  batchFiles=null;
  batchIndex=0;
  $("videoFile").value="";
  transferView("choose");
  showError("uploadStatus","");
  updateUploadControls();
}
function announceBatch(files,from){
  // Best effort: lets everyone in the room see the whole batch before each file starts.
  if(!csrf)return;
  const rest=(files||[]).slice(from).map((f,i)=>({name:f.name,size:f.size,queue:batchQueueOnly||from+i>0}));
  // Announcements must never replace the live chunk's cancellation handle
  // or overwrite its diagnostic monitor.
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),5000);
  fetch("/api/uploads/announce",{
    method:"POST",credentials:"same-origin",cache:"no-store",
    headers:{"X-CSRF-Token":csrf,...clientHeaders,"Content-Type":"application/json"},
    body:JSON.stringify({files:rest}),signal:controller.signal
  }).catch(()=>{}).finally(()=>clearTimeout(deadline));
}
function finishUpload(){
  uploading=false;
  if(!batchFiles&&csrf)announceBatch([],0);
  cancelUpload=false;
  if(csrf)updateUploadControls();
  else{
    resetUploadBatch();
    loginButton.disabled=false;
  }
}
async function discardUpload(){
  if(pendingUpload){
    try{await uploadRequest("DELETE","/api/uploads/"+pendingUpload.id)}
    catch(error){if(error.status!==404)throw error}
    await clearPendingUpload();
  }
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
  batchCastTarget=null;batchCastTargetName=null;
  $("videoFile").value="";
  transferView("choose");
  monitorText("transferOperation","Cancelled");
  monitorText("transferDelivery","Not submitted");
  transferEvent("Upload cancelled");
  showError("uploadStatus","Upload cancelled");
}
$("uploadButton").addEventListener("click",async()=>{
  if(uploading)return;
  updateUploadControls();if($("uploadButton").disabled)return;
  const selected=Array.from($("videoFile").files);
  if(!batchFiles&&!selected.length)return;
  const session=csrf,json={"Content-Type":"application/json"};
  if(!pendingUpload&&!batchFiles)resetTransferMonitor();
  uploading=true;
  cancelUpload=false;
  pauseRequested=false;
  updateUploadControls();
  try{
    if(!batchFiles){
      if(pendingUpload&&(selected.length!==1||!await matchesPendingFile(selected[0],pendingUpload))){
        $("videoFile").value="";
        showError("uploadStatus",`This file does not match the original. Choose ${pendingUpload.name} to resume.`);
        return;
      }
      if(cancelUpload){await discardUpload();return}
      if(!session||csrf!==session)return;
      const queueIntent=pendingUpload?.queueOnly??$("uploadQueue").checked;
      if(!pendingUpload&&!queueIntent){
        showError("uploadStatus","Checking the pnode's selected receiver…");
        const target=await uploadRequest("POST","/api/uploads/target",JSON.stringify({}),json);
        if(!session||csrf!==session||cancelUpload)return;
        if(typeof target.receiver!=="string"||!target.receiver||!(/^[0-9a-f]{64}$/.test(target.target_id||"")))
          throw Error("No reachable casting target. Choose Add to Up Next instead.");
        if(!window.confirm("Stream this upload via SmoothCast to "+target.receiver+"?"+(target.active?" This replaces current playback.":""))){
          $("uploadQueue").checked=true;
          showError("uploadStatus","Not sent. Choose Upload and add to keep it in Up Next.");
          return;
        }
        batchCastTarget=target.target_id;
        batchCastTargetName=target.receiver;
      }
      batchFiles=selected;
      batchIndex=0;
      batchAdded=0;
      batchTotal=selected.length;
      batchQueueOnly=queueIntent;
      updateUploadControls();
      if(selected.length>1)announceBatch(selected,1);
    }
    while(batchIndex<batchFiles.length&&!cancelUpload){
      const file=batchFiles[batchIndex],audio=/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(file.name);
      let queueOnly=pendingUpload?.queueOnly??(audio||batchQueueOnly||batchIndex>0);
      monitorText("transferFileName",(batchIndex+1)+"/"+batchFiles.length+" · "+file.name);
      monitorText("transferDelivery",queueOnly?"Up Next requested":"Play now requested");
      monitorText("transferAck",pendingUpload?fileUnits(pendingUpload.received):"0 B");
      transferEvent((pendingUpload?"Resuming file ":"Preparing file ")+(batchIndex+1)+" of "+batchFiles.length+" · "+fileUnits(file.size));
      let state;
      if(pendingUpload){
        transferView("prepare",pendingUpload.received,file.size,"Resuming",queueOnly);
        showError("uploadStatus",`Checking ${file.name}…`);
        state=await uploadRequest("GET","/api/uploads/"+pendingUpload.id);
      }else{
        transferView("prepare",0,file.size,"File "+(batchIndex+1)+" of "+batchFiles.length,queueOnly);
        showError("uploadStatus",`Preparing ${batchIndex+1}/${batchFiles.length}: ${file.name}…`);
        state=await uploadRequest("POST","/api/uploads",JSON.stringify({name:file.name,size:file.size,queue:queueOnly,cast_target:queueOnly?null:batchCastTarget,batch_index:batchIndex+1,batch_total:batchFiles.length}),json);
        const {id,chunk_size:serverLimit}=state;
        if(typeof id!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(id)||!validUploadChunkSize(serverLimit))
          throw Error("Upload setup returned invalid transfer parameters. Reload and retry.");
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;
          transferEvent("Another upload has the Play now lane; this file will join Up Next");
          monitorText("transferDelivery","Up Next — another upload has priority");
        }
        const chunkSize=initialUploadChunkSize(serverLimit);
        pendingUpload={id,chunkSize,name:file.name,size:file.size,lastModified:file.lastModified,queueOnly,started:Date.now(),received:0,roomTransferId:state.room_transfer_id};
        updateUploadControls();
        monitorText("transferOperation","Reading local file fingerprint");
        const record={...pendingUpload,hashVersion:3,hash:await firstChunkHash(file,chunkSize)};
        await uploadStorage("readwrite",store=>store.put(record));
        transferEvent("Host reserved storage; chunk size "+fileUnits(chunkSize));
      }
      if(state.queue_only===true){queueOnly=true;pendingUpload.queueOnly=true;}
      if(state.room_transfer_id)pendingUpload.roomTransferId=state.room_transfer_id;
      const {id}=pendingUpload,path="/api/uploads/"+id;
      const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
      let chunkSize=initialUploadChunkSize(serverLimit,pendingUpload.chunkSize);
      pendingUpload.chunkSize=chunkSize;
      if(!validUploadChunkSize(chunkSize)||!validUploadProgress(state.received,file.size))
        throw Error("Upload progress is invalid. Reload and choose the file again.");
      casting=!!state.ready_to_cast;
      if(casting)monitorText("transferDelivery","Early playback requested — not confirmed");
      transferView("transfer",state.received,file.size,"",queueOnly);
      pendingUpload.received=state.received;
      let milestone=Math.floor(state.received*4/file.size);
      // Early cast: serve the decoder's far-ahead reads (container index near EOF)
      // straight from this File while the sequential upload continues (#2303).
      let indexSource=null;
      const serveIndex=receipt=>{
        if(indexSource||typeof receipt.index_source!=="string")return;
        indexSource=new AbortController();
        runBrowserRangeSource(file,receipt.index_source,indexSource.signal).catch(()=>{});
        transferEvent("Serving the file index to the decoder while uploading");
      };
      try{
      while(state.received<file.size&&!cancelUpload){
        const offset=state.received,end=Math.min(offset+chunkSize,file.size),started=performance.now();
        state=await sendChunk(path,file,offset,end);
        serveIndex(state);
        const elapsed=Math.max(1,performance.now()-started);
        if(!validUploadProgress(state.received,file.size)||state.received!==end)
          throw Error("The SmoothCast computer reported an unexpected position. Resume to check where the upload got to.");
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;pendingUpload.queueOnly=true;casting=false;
          const reason=state.queue_reason==="superseded_cast"?"A newer Cast Now request took priority":"Playback lane unavailable";
          transferEvent(reason+"; continuing this file into Up Next");
          monitorText("transferDelivery","Up Next — "+reason);
        }
        chunkSize=nextUploadChunkSize(chunkSize,end-offset,elapsed,serverLimit);
        pendingUpload.chunkSize=chunkSize;
        pendingUpload.received=state.received;
        transferView("transfer",state.received,file.size,"",queueOnly);
        if(state.early_cast_pending===true){
          casting=true;
          monitorText("transferDelivery","Early playback requested — not confirmed");
          transferEvent("Early playback scheduled; continuing transfer");
        }else if((state.ready_to_cast&&state.early_cast_pending===false)||
                 (casting&&["idle","declined"].includes(state.early_cast_state))){
          casting=false;
          monitorText("transferDelivery","Early cast not started yet — continuing the upload");
          transferEvent("Early playback not started yet; continuing the upload");
        }
        const reached=Math.floor(state.received*4/file.size);
        if(reached>milestone){
          milestone=reached;
          transferEvent("Host acknowledged "+Math.floor(state.received*100/file.size)+"% · "+fileUnits(state.received));
        }
        const percent=Math.floor(state.received*100/file.size);
        showError("uploadStatus",(casting?"Early playback requested; ":"")+
          `${batchIndex+1}/${batchFiles.length} · ${file.name}: ${percent}% received by host`);
      }
      }finally{indexSource?.abort()}
      if(cancelUpload){await discardUpload();break}
      $("cancelUpload").disabled=true;
      transferView("verify",file.size,file.size,"",queueOnly);
      $("pauseUpload").hidden=true;
      const receipt=await completeUpload(path,queueOnly,json);
      if(receipt.queue_only===true)queueOnly=true;
      monitorText("transferOperation","Transfer complete");
      monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
      monitorText("transferAck",fileUnits(file.size));
      transferEvent(queueOnly?"Host accepted queue addition":"Host accepted playback request; receiver confirmation is separate");
      transferView("deliver",file.size,file.size,queueOnly?"Queue request accepted":"Playback request submitted",queueOnly);
      for(const step of $("transferSteps").children){step.classList.add("done");step.classList.remove("active");step.removeAttribute("aria-current");}
      $("transferStage").textContent=queueOnly?"Added to shared Up Next":"Play requested — waiting for the TV or speaker";
      $("transferEta").textContent="Complete";
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      batchAdded++;
      showError("uploadStatus",queueOnly?"Added to shared Up Next.":"Play requested; waiting for the TV or speaker to start.");
      // Do not wait for the entire batch to finish before observing its queue receipt.
      void refresh();
    }
    if(batchFiles&&batchIndex>=batchFiles.length){
      const count=batchAdded,total=batchTotal;
      batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
      $("videoFile").value="";
      if(total>1)showError("uploadStatus",`${count} of ${total} file requests accepted by the host. See transfer activity for details.`);
      refresh();
    }
  }catch(error){
    if(!pauseRequested&&!cancelUpload){
      monitorText("transferOperation","Upload needs attention");
      transferEvent("Transfer paused by error: "+(error?.message||"Unknown upload failure"));
    }
    if(error.status===404){
      await clearPendingUpload();
      showError("uploadStatus",error.message+" Select the upload button to start this file again.");
    }else if(error.status===422||(error.status===413&&!pendingUpload)){
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      if(batchFiles&&batchIndex>=batchFiles.length){
        batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
        $("videoFile").value="";
        showError("uploadStatus",`${error.message} Choose another file to continue.`);
      }else showError("uploadStatus",`${error.message} Skipped this file; select Continue upload batch to add the rest.`);
    }else if(pauseRequested){
      monitorText("transferOperation","Paused");
      transferEvent("Paused; Resume carries on from the last saved point");
      if(pendingUpload)transferView("transfer",pendingUpload.received,pendingUpload.size,"Paused — Resume available",pendingUpload.queueOnly);
      showError("uploadStatus","Paused safely. Select Resume to carry on from where it stopped.");
    }else if(cancelUpload){
      try{await discardUpload()}catch(cancelError){showError("uploadStatus",cancelError.message)}
    }else if(recoverUnstartedCast(error)){
      monitorText("transferDelivery","Destination needs confirmation");
      transferView("choose");
      showError("uploadStatus",error.message+" Your files are still selected. Select Upload and cast to confirm again, or Add to Up Next.");
    }else if(error.status===409&&error.code!=="client_reload_required"&&!pendingUpload&&!batchFiles){
      showError("uploadStatus",error.message+" Retry when a receiver is available, or select Add to Up Next.");
    }else {
      if(pendingUpload){
        const received=pendingUpload.received,total=pendingUpload.size,complete=received===total;
        transferView(complete?"verify":"transfer",received,total,complete?"Action not confirmed — retry available":"Paused — resume available",pendingUpload.queueOnly);
        showError("uploadStatus",error.message+(complete?" Select Retry queue / playback request.":" Select Resume to retry."));
      }else showError("uploadStatus",error.message+" Select Continue upload batch to retry.");
    }
  }
  finally{finishUpload()}
});
$("pauseUpload").addEventListener("click",()=>{
  if(!uploading||!pendingUpload||cancelUpload)return;
  // Abort only the current HTTP chunk; the durable server offset remains
  // authoritative, and Resume performs a fresh status GET before sending.
  pauseRequested=true;
  activeUploadController?.abort();
  $("pauseUpload").disabled=true;
  showError("uploadStatus","Transfer paused. Select Resume to continue from the saved position.");
});
const uploadPanel=$("uploadCard");
const queuePanel=$("queuePanel");
function canDropQueueFiles(event){
  return !uploading&&!pendingUpload&&!batchFiles&&event.dataTransfer?.types?.includes("Files");
}
queuePanel?.addEventListener("dragover",event=>{
  if(uploadPanel.contains(event.target)||!canDropQueueFiles(event))return;
  event.preventDefault();event.dataTransfer.dropEffect="copy";
  queuePanel.classList.add("drop-active");
});
queuePanel?.addEventListener("dragleave",event=>{
  if(!queuePanel.contains(event.relatedTarget))queuePanel.classList.remove("drop-active");
});
queuePanel?.addEventListener("drop",event=>{
  queuePanel.classList.remove("drop-active");
  if(uploadPanel.contains(event.target)||!event.dataTransfer?.files?.length)return;
  event.preventDefault();
  if(!canDropQueueFiles(event)){
    $("queueFeedback").textContent="Finish or cancel your existing transfer before adding more files.";
    return;
  }
  try{
    quickCastIntent=false;
    $("uploadQueue").checked=true;
    $("videoFile").files=event.dataTransfer.files;
    $("videoFile").dispatchEvent(new Event("change"));
    $("queueFeedback").textContent="Files selected. Review and choose Upload and add.";
    uploadPanel.scrollIntoView({block:"nearest"});
    $("uploadButton").focus({preventScroll:true});
  }catch(_){$("queueFeedback").textContent="Use Choose files to select media in this browser."}
});
uploadPanel.addEventListener("dragover",event=>{
  if(!canDropQueueFiles(event))return;
  event.preventDefault();event.dataTransfer.dropEffect="copy";
  uploadPanel.classList.add("drop-active");
});
uploadPanel.addEventListener("dragleave",event=>{
  if(!uploadPanel.contains(event.relatedTarget))uploadPanel.classList.remove("drop-active");
});
uploadPanel.addEventListener("drop",event=>{
  uploadPanel.classList.remove("drop-active");
  if(!event.dataTransfer?.files?.length)return;
  event.preventDefault();
  if(!canDropQueueFiles(event)){
    showError("uploadStatus","Finish or cancel your existing transfer before adding files.");
    return;
  }
  try{$("videoFile").files=event.dataTransfer.files;$("videoFile").dispatchEvent(new Event("change"));}
  catch(_){showError("uploadStatus","This browser cannot accept dropped files. Use Choose files instead.");}
});
$("uploadQueue").addEventListener("change",updateUploadControls);
$("videoFile").addEventListener("change",()=>{
  const file=$("videoFile").files[0],quick=quickCastIntent;quickCastIntent=false;
  if(quick&&file){
    if($("videoFile").files.length!==1||/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(file.name)){
      $("uploadQueue").checked=true;updateUploadControls();
      showError("uploadStatus","Choose one video for Cast Now. Audio and batches can be added to Up Next.");return;
    }
    $("uploadQueue").checked=false;
  }
  updateUploadControls();
  setLocalUploads($("videoFile").files);
  if(file){
    if(pendingUpload)transferView("transfer",pendingUpload.received,pendingUpload.size,"Resumable",pendingUpload.queueOnly);
    else transferView("choose",0,file.size,($("videoFile").files.length>1?$("videoFile").files.length+" files":"Ready"));
  }
  if(quick&&file&&!$("uploadButton").disabled)$("uploadButton").click();
});
$("cancelUpload").addEventListener("click",async()=>{
  cancelUpload=true;if(activeUploadController)activeUploadController.abort();$("cancelUpload").disabled=true;showError("uploadStatus","Cancelling upload…");if(uploading)return;
  uploading=true;updateUploadControls();try{await discardUpload()}catch(error){showError("uploadStatus",error.message)}
  finally{finishUpload()}
});
async function checkUnjoinedBuild(){
  // A tab may already have lost its session before the update completed.
  if(csrf||stalePage||document.hidden)return;
  try{
    const r=await fetch("/api/config",{credentials:"same-origin",cache:"no-store"});
    if(r.ok&&!document.hidden)reloadForChangedBuild(await r.json());
  }catch(_){} // Offline is not evidence of a new build.
}
document.addEventListener("visibilitychange",()=>{
  void syncRemoteWakeLock();
  if(document.hidden){stopPlayhead();clearTimeout(statusTimer);statusRequest?.abort("superseded");roomEvents.stop();return}
  statusFailures=0;
  if(csrf&&!stalePage){paintPlayhead();schedulePlayhead()}
  if(!csrf)void checkUnjoinedBuild();
  refresh();
});
window.addEventListener("online",()=>{statusFailures=0;refresh()});

const MEDIA={audio:null,bound:false};
function lockControlsOn(){try{return localStorage.getItem("sc_lockscreen")!=="0"}catch(_){return true}}
function mediaSupported(){return typeof navigator!=="undefined"&&"mediaSession" in navigator&&typeof MediaMetadata==="function"}
function bindMediaSession(){
  if(MEDIA.bound)return;MEDIA.bound=true;
  const ms=navigator.mediaSession,state=()=>shortcutState||{};
  const set=(name,fn)=>{try{ms.setActionHandler(name,fn)}catch(_){}};
  set("play",()=>{if(state().state!=="PLAYING")act("play_pause")});
  set("pause",()=>{if(state().state==="PLAYING")act("play_pause")});
  set("nexttrack",()=>act("next"));
  set("previoustrack",()=>act("previous"));
  set("seekto",d=>{if(d&&Number.isFinite(d.seekTime))act("seek",Math.max(0,d.seekTime))});
  set("seekbackward",d=>act("seek",Math.max(0,(Number(state().position)||0)-((d&&d.seekOffset)||10))));
  set("seekforward",d=>act("seek",(Number(state().position)||0)+((d&&d.seekOffset)||10)));
}
function mediaAudio(){
  if(!MEDIA.audio){const a=new Audio("/silence.wav");a.loop=true;a.volume=0.0001;a.setAttribute("aria-hidden","true");MEDIA.audio=a}
  return MEDIA.audio;
}
function syncMediaSession(s){
  if(!mediaSupported()||!lockControlsOn()||!s)return;
  const ms=navigator.mediaSession,playing=s.state==="PLAYING";
  const active=playing||s.state==="PAUSED"||s.state==="BUFFERING";
  if(!s.title||!active){
    ms.playbackState="none";if(MEDIA.audio)MEDIA.audio.pause();return;
  }
  bindMediaSession();
  const a=mediaAudio();
  if(a.paused){const p=a.play();if(p&&p.catch)p.catch(()=>{})}
  try{ms.metadata=new MediaMetadata({title:String(s.title),artist:String(s.artist||""),album:s.receiver?"SmoothCast - "+s.receiver:"SmoothCast"})}catch(_){}
  ms.playbackState=playing?"playing":"paused";
  const duration=Number(s.duration)||0,position=projectPosition(s,s.snapshot_age_ms,0);
  const rate=typeof s.rate==="number"&&Number.isFinite(s.rate)&&s.rate>=0.05&&s.rate<=4?s.rate:1;
  if(duration>0&&Number.isFinite(duration)){try{ms.setPositionState({duration,position:Math.min(Math.max(0,position),duration),playbackRate:rate})}catch(_){}}
}
(()=>{
  const box=$("lockControls");if(!box)return;
  box.checked=lockControlsOn();
  box.addEventListener("change",()=>{
    try{localStorage.setItem("sc_lockscreen",box.checked?"1":"0")}catch(_){}
    if(!box.checked){if(MEDIA.audio)MEDIA.audio.pause();if(mediaSupported())navigator.mediaSession.playbackState="none"}
    else syncMediaSession(shortcutState);
  });
})();

(()=>{
  const input=$("findInput"),out=$("findResults"),status=$("findStatus");
  const empty=$("findEmpty"),reset=$("findReset");
  if(!input||!out||!status)return;
  let timer=null,source=null,controller=null,searchGeneration=0;
  let localHit=false,localReceived=false;
  const clock=s=>{s=Math.round(Number(s)||0);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s%60).padStart(2,"0")};
  const LABELS={films:"Films",shows:"Shows",artists:"Artists",albums:"Albums",songs:"Songs",other:"Other"};
  function where(copies){
    const list=copies||[];if(!list.length)return"Availability unknown";
    const online=list.filter(c=>c.online),names=c=>c.origin==="local"?"This computer":(c.origin_name||"Another computer");
    if(!online.length)return names(list[0])+" is offline"+(list[0].last_seen?" - last seen "+new Date(list[0].last_seen*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"}):"");
    return"On "+online.map(names).join(" - also on ");
  }
  function item(it,type){
    const li=document.createElement("li");li.className="queue-item";
    const text=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
    title.textContent=it.title||it.name||"Untitled";meta.className="muted";
    if(type==="artists"||type==="albums"){
      meta.textContent=(it.artist?it.artist+" - ":"")+it.count+" "+(it.count===1?"song":"songs");
      text.append(title,meta);li.append(text);
      const go=document.createElement("button");go.className="tiny secondary";go.type="button";go.textContent="Show";
      go.addEventListener("click",()=>{input.value=(type==="artists"?"artist:":"album:")+JSON.stringify(it.name);input.dispatchEvent(new Event("input"));run()});
      const a=document.createElement("div");a.className="queue-actions";a.append(go);li.append(a);return li;
    }
    if(type==="shows"){
      meta.textContent=it.count+" episode"+(it.count===1?"":"s");text.append(title,meta);li.append(text);return li;
    }
    const bits=[it.year,it.artist,it.album,it.duration?clock(it.duration):""].filter(Boolean);
    meta.textContent=bits.join(" - ");
    const where_=document.createElement("div");where_.className="muted find-availability";where_.textContent=where(it.copies);
    text.append(title,meta,where_);li.append(text);
    const feedback=document.createElement("p");feedback.className="field-hint";feedback.setAttribute("role","status");text.append(feedback);
    const add=document.createElement("button");add.className="tiny";add.type="button";add.textContent="Add to Up Next";add.setAttribute("aria-label","Add "+(it.title||it.name||"media")+" to Up Next");
    if(!(it.copies||[]).some(c=>c.online)){add.disabled=true;add.title="Its computer is offline"}
    add.addEventListener("click",async()=>{
      if(add.disabled)return;
      add.disabled=true;feedback.textContent="Submitting request…";
      const session=csrf;
      try{
        const d=await post("/api/action",{action:"queue_add_key",key:it.id,queue_revision:queueRevision,
          queue_command_id:"qa"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
        if(csrf!==session)return;
        // A remote copy may still be transferring. Acknowledgement is not queue confirmation.
        feedback.textContent=d.message||"Request accepted; check Up Next for confirmation.";
        add.textContent=d.message==="Added to the queue."?"Added":"Requested";
        void refresh();
      }catch(err){if(csrf===session){feedback.textContent=err.message||"Could not add media. Retry.";add.disabled=false;void refresh()}}
    });
    const a=document.createElement("div");a.className="queue-actions";a.append(add);li.append(a);return li;
  }
  function render(d){
    out.replaceChildren();let n=0;
    localReceived=true;localHit=false;
    for(const g of d.groups||[]){
      const h=document.createElement("h3");h.textContent=LABELS[g.type]||g.type;
      const ul=document.createElement("ul");ul.setAttribute("aria-label",h.textContent);ul.className="find-list";
      for(const it of g.items||[]){
        if(availableOnly&&g.type!=="artists"&&g.type!=="albums"&&g.type!=="shows"&&!(it.copies||[]).some(c=>c.online))continue;
        ul.append(item(it,g.type));n++;
        if(["artists","albums","shows"].includes(g.type)||(it.copies||[]).some(c=>c.online))localHit=true}
      if(ul.children.length)out.append(h,ul);
    }
    const pending=(d.pending_origins||[]).length;
    status.textContent=n?n+(n===1?" result":" results")+(pending?" - still checking "+pending+(pending===1?" computer":" computers"):""):
      (pending?"Still checking "+pending+(pending===1?" computer":" computers")+"…":availableOnly?"No currently available matches. Turn off Available now to see offline media.":input.value.trim()?"No shared library matches "+JSON.stringify(input.value.trim())+". Try another title or search YouTube.":"No shared media matches this filter.");
  }
  function stop(){searchGeneration++;if(source){source.close();source=null}if(controller){controller.abort();controller=null}}
  async function run(external=false){
    clearTimeout(timer);stop();const typed=input.value.trim();
    const generation=searchGeneration,session=csrf;
    localHit=false;localReceived=false;
    const current=()=>generation===searchGeneration&&csrf===session;
    const complete=()=>{
      if(external&&current()&&localReceived&&!localHit&&!kind&&!availableOnly&&typed.length>=3&&
         !/[\w-]+:/.test(typed)&&input.value.trim()===typed)
        input.dispatchEvent(new Event("sc-local-miss"));
    };
    if(!session)return;
    if(reset)reset.hidden=!kind&&!availableOnly;
    if(empty)empty.hidden=Boolean(typed||kind);
    if(!typed&&!kind){out.replaceChildren();status.textContent=availableOnly?"Choose a media type or enter a search term to filter available media.":"";return}
    const q=(typed+(kind?" kind:"+kind:"")).trim();
    const url="/api/search"+(typeof EventSource==="function"?"/stream":"")+"?q="+encodeURIComponent(q);
    out.replaceChildren();status.textContent="Searching shared libraries…";
    if(typeof EventSource==="function"){
      const stream=new EventSource(url);source=stream;
      const accept=e=>{if(!current()||source!==stream)return;try{render(JSON.parse(e.data))}catch(_){status.textContent="Search update could not be read.";stop()}};
      stream.addEventListener("results",accept);
      stream.addEventListener("more",accept);
      stream.addEventListener("done",()=>{if(current()&&source===stream){complete();stop()}});
      stream.onerror=()=>{if(current()&&source===stream){status.textContent="Search connection interrupted. Change the query or filter to retry.";stop()}};
      return;
    }
    const request=new AbortController();controller=request;
    try{const r=await fetch(url,{credentials:"same-origin",signal:request.signal});const d=await r.json();if(!current()||request.signal.aborted)return;if(!r.ok)throw Error(d.error||"Search failed");render(d);complete()}
    catch(err){if(current()&&err.name!=="AbortError")status.textContent=err.message}
    finally{if(controller===request)controller=null}
  }

  let kind="",availableOnly=false;
  for(const chip of document.querySelectorAll("#findChips button")){
    chip.addEventListener("click",()=>{
      if(chip.dataset.available){availableOnly=!availableOnly;chip.setAttribute("aria-pressed",String(availableOnly))}
      else{const on=kind!==chip.dataset.kind;kind=on?chip.dataset.kind:"";
        for(const other of document.querySelectorAll("#findChips button[data-kind]"))other.setAttribute("aria-pressed",String(other.dataset.kind===kind))}
      run();
    });
  }
  const lib=$("libraries"),body=$("libBody");
  const form=$("findForm"),clear=$("findClear"),browseLink=$("findBrowse");
  if(form)form.addEventListener("submit",event=>{event.preventDefault();input.dispatchEvent(new Event("sc-find-submit"));run(true)});
  function resetFilters(){kind="";availableOnly=false;for(const chip of document.querySelectorAll("#findChips button"))chip.setAttribute("aria-pressed","false");}
  if(reset)reset.addEventListener("click",()=>{resetFilters();run()});
  if(clear)clear.addEventListener("click",()=>{resetFilters();input.value="";input.dispatchEvent(new Event("input"));run();input.focus()});
  if(browseLink)browseLink.addEventListener("click",()=>{lib.open=true});
  let libLoaded=false,libraryGeneration=0,libraryBusy=false;
  const libStatus=$("libStatus"),libRefresh=$("libRefresh");
  const libraryStatus=message=>{if(libStatus)libStatus.textContent=message};
  const crumb=(parts)=>{const p=document.createElement("p");p.className="muted";p.textContent=parts.join(" / ");return p};
  async function getJSON(url){const r=await fetch(url,{credentials:"same-origin"});const d=await r.json();if(!r.ok)throw Error(d.error||"Request failed");return d}
  function showOrigins(d){
    body.replaceChildren();
    if(!(d.origins||[]).some(o=>(o.folders||[]).length)){body.textContent="No computers are sharing a library yet. Add one in SmoothCast, Preferences, Library.";return}
    for(const o of d.origins){
      if(!(o.folders||[]).length)continue;
      const h=document.createElement("h3");h.textContent=o.name+(o.online?"":" (offline)");body.append(h);
      const ul=document.createElement("ul");ul.className="find-list";
      for(const f of o.folders){
        const li=document.createElement("li");li.className="queue-item";
        const t=document.createElement("div"),s=document.createElement("strong"),m=document.createElement("div");
        s.textContent=f.label;m.className="muted";m.textContent=f.count+(f.count===1?" item":" items");t.append(s,m);
        const a=document.createElement("div");a.className="queue-actions";
        const b=document.createElement("button");b.type="button";b.className="tiny";b.textContent="Browse";
        b.addEventListener("click",()=>browse(o.id,o.name,f.label,""));a.append(b);li.append(t,a);ul.append(li);
      }
      body.append(ul);
    }
  }
  async function browse(origin,name,folder,path,cursor){
    if(cursor&&libraryBusy)return;
    const generation=++libraryGeneration,session=csrf;
    if(!session)return;
    const current=()=>generation===libraryGeneration&&csrf===session;
    libraryBusy=true;libraryStatus(cursor?"Loading more media…":"Opening shared folder…");
    try{
      const url="/api/libraries/"+encodeURIComponent(origin)+"/"+encodeURIComponent(folder)+"?path="+encodeURIComponent(path)+(cursor?"&cursor="+encodeURIComponent(cursor):"");
      const d=await getJSON(url);
      if(!current())return;
      if(!cursor)body.replaceChildren();
      else{const old=body.querySelector(".more");if(old)old.remove()}
      if(!cursor){
        const back=document.createElement("button");back.type="button";back.className="tiny secondary";
        back.textContent=path?"Up":"All libraries";
        back.addEventListener("click",()=>{if(!path)showAll();else browse(origin,name,folder,path.split("/").slice(0,-1).join("/"))});
        body.append(back,crumb([name,folder,...(path?path.split("/"):[])]));
      }
      const ul=document.createElement("ul");ul.className="find-list";
      for(const dir of d.dirs||[]){
        const li=document.createElement("li");li.className="queue-item";
        const t=document.createElement("div"),s=document.createElement("strong"),m=document.createElement("div");
        s.textContent=dir.name;m.className="muted";m.textContent=dir.count+(dir.count===1?" item":" items");t.append(s,m);
        const a=document.createElement("div");a.className="queue-actions";
        const b=document.createElement("button");b.type="button";b.className="tiny secondary";b.textContent="Open";
        b.addEventListener("click",()=>browse(origin,name,folder,(path?path+"/":"")+dir.name));a.append(b);li.append(t,a);ul.append(li);
      }
      for(const it of d.items||[])ul.append(item(it,"songs"));
      body.append(ul);
      if(d.next){const more=document.createElement("button");more.type="button";more.className="tiny more";more.textContent="Load more";
        more.addEventListener("click",()=>browse(origin,name,folder,path,d.next));body.append(more)}
      libraryStatus(!(d.dirs||[]).length&&!(d.items||[]).length&&!cursor?"No media in this folder.":"");
    }catch(err){if(current())libraryStatus(err.message||"Could not open this folder.")}
    finally{if(generation===libraryGeneration)libraryBusy=false}
  }
  async function showAll(){
    const generation=++libraryGeneration,session=csrf;
    if(!session)return;
    const current=()=>generation===libraryGeneration&&csrf===session;
    libraryBusy=true;libraryStatus("Refreshing shared libraries…");
    try{const d=await getJSON("/api/libraries");if(current()){showOrigins(d);libLoaded=true;libraryStatus("")}}
    catch(err){if(current()){libLoaded=false;libraryStatus(err.message||"Could not load libraries.")}}
    finally{if(generation===libraryGeneration)libraryBusy=false}
  }
  if(libRefresh)libRefresh.addEventListener("click",showAll);
  lib.addEventListener("toggle",()=>{if(lib.open&&!libLoaded)showAll()});
  input.addEventListener("input",()=>{clearTimeout(timer);stop();out.replaceChildren();if(empty)empty.hidden=Boolean(input.value.trim()||kind);status.textContent="";timer=setTimeout(run,120)});
})();
(()=>{
  const input=$("findInput"),search=$("youtubeSearch"),panel=$("youtubeResultsPanel"),
    status=$("youtubeSearchStatus"),out=$("youtubeResults"),consent=$("youtubeAuthorised");
  if(!input||!search||!panel||!status||!out||!consent)return;
  let generation=0,pending=null;
  function invalidate(){
    generation++;pending=null;panel.hidden=true;out.replaceChildren();consent.checked=false;
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("sc-find-submit",invalidate);
  function request(automatic=false){
    const q=input.value.trim(),session=csrf;
    if(!session)return;
    panel.hidden=false;out.replaceChildren();consent.checked=false;
    const current=++generation;
    pending=null;
    if(!q){status.textContent="Type something to search on YouTube.";input.focus();return}
    if(!(linkCapabilities.youtube_search??linkCapabilities.youtube)){
      status.textContent=$("youtubeAvailability").textContent;
      if(automatic)input.dispatchEvent(new Event("sc-youtube-miss"));
      return;
    }
    pending={q,session,current,automatic};
    status.textContent=youtubeSearchBusy?"Waiting for the previous YouTube search…":"Searching YouTube…";
    void drain();
  }
  async function drain(){
    if(youtubeSearchBusy||!pending)return;
    const {q,session,current,automatic}=pending;pending=null;
    youtubeSearchBusy=true;updateLinkControls();
    status.textContent="Searching YouTube…";
    let hit=false;
    try{
      const response=await post("/api/search/youtube",{q});
      if(current!==generation||csrf!==session)return;
      const results=Array.isArray(response.results)?response.results.slice(0,10):[];
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^[A-Za-z0-9_-]{11}$/.test(result.id))continue;
        const row=document.createElement("li");row.className="queue-item";
        const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
        title.textContent=result.title||"YouTube video";meta.className="muted";
        meta.textContent=[result.channel,Number.isFinite(result.duration)&&result.duration>0?clock(result.duration):""].filter(Boolean).join(" · ");
        info.append(title,meta);
        const actions=document.createElement("div");actions.className="queue-actions";
        const add=document.createElement("button");add.className="tiny";add.type="button";add.textContent="Add to queue";
        add.setAttribute("aria-label","Add "+title.textContent+" to Up Next");
        const request_id="yt-"+Date.now()+"-"+Math.random().toString(36).slice(2);
        add.addEventListener("click",async()=>{
          if(add.disabled||current!==generation||csrf!==session)return;
          if(!linkCapabilities.youtube){status.textContent="No eligible YouTube download worker is currently available.";return}
          if(linkStorageAvailable===false){status.textContent="Download storage is unavailable. Ask the host to check it and restart the room. Your search results are preserved.";return}
          if(!consent.checked){status.textContent="Confirm that you are authorised to download this media.";consent.focus();return}
          add.disabled=true;add.textContent="Submitting…";
          try{
            const receipt=await post("/api/link-jobs",{url:"https://www.youtube.com/watch?v="+result.id,request_id,authorised:true});
            add.textContent="Download requested";
            if(current===generation&&csrf===session)status.textContent=receipt.message||"Download accepted; follow its progress in Queue.";
            void refresh();
          }catch(err){
            if(current===generation&&csrf===session)status.textContent=err.message;
            add.disabled=false;add.textContent="Retry add to Up Next";
          }
        });
        actions.append(add);row.append(info,actions);out.append(row);
      }
      hit=out.children.length>0;
      status.textContent=hit?out.children.length+" YouTube results. Choose a video to download.":"No YouTube videos found.";
    }catch(err){if(current===generation&&csrf===session)status.textContent=err.message||"YouTube search unavailable."}
    finally{
      youtubeSearchBusy=false;updateLinkControls();
      if(automatic&&!hit&&current===generation&&csrf===session&&input.value.trim()===q)
        input.dispatchEvent(new Event("sc-youtube-miss"));
      if(pending)void drain();
    }
  }
  search.addEventListener("click",()=>request());
  input.addEventListener("sc-local-miss",()=>request(true));
})();
(()=>{
  const input=$("findInput"),button=$("magnetSearch"),auto=$("magnetAuto"),panel=$("magnetResultsPanel"),
    status=$("magnetSearchStatus"),out=$("magnetResults"),consent=$("magnetAuthorised");
  if(!input||!button||!auto||!panel||!status||!out||!consent)return;
  let generation=0,busy=false,pending=null,lastAutomatic=null,lastRequested=null;
  function invalidate(){
    generation++;pending=null;lastAutomatic=null;lastRequested=null;panel.hidden=true;out.replaceChildren();consent.checked=false;
  }
  try{auto.checked=localStorage.getItem("sc_magnet_fallback")!=="0"}catch(_){}
  function fallback(){
    if(!auto.checked||!csrf)return;
    const q=input.value.trim();
    if(q.length<3||lastRequested===q||lastAutomatic===q)return;
    lastAutomatic=q;request();
  }
  function request(){
    const q=input.value.trim(),session=csrf;
    if(!session)return;
    if(!linkCapabilities.magnet_search){panel.hidden=false;status.textContent=$("magnetAvailability").textContent;return}
    if(q.length<3){panel.hidden=false;status.textContent="Enter at least three characters.";input.focus();return}
    lastRequested=q;pending={q,session,generation:++generation};
    out.replaceChildren();consent.checked=false;panel.hidden=false;
    status.textContent=busy?"Waiting for the previous search…":"Searching open torrents…";
    void drain();
  }
  async function drain(){
    if(busy||!pending)return;
    const job=pending;pending=null;busy=true;
    const current=()=>job.generation===generation&&csrf===job.session;
    try{
      if(!current())return;
      status.textContent="Searching trusted open-media sources…";
      const response=await post("/api/search/magnets",{q:job.q});
      if(!current())return;
      const results=Array.isArray(response.results)?response.results.slice(0,8):[];
      const groups={film:[],show:[],music:[],book:[],other:[]};
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^[a-f0-9]{40}$/.test(result.id))continue;
        const row=document.createElement("li");row.className="queue-item";
        const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
        title.textContent=result.title||"Open media";meta.className="muted";
        const downloads=Number.isSafeInteger(result.downloads)?result.downloads.toLocaleString()+" Archive downloads":"";
        meta.textContent=[result.source||"Internet Archive",result.creator||"",downloads,(Number.isSafeInteger(result.seeders)&&result.seeders_observed_at?result.seeders+" seeds":"Seeds not measured"),Number.isFinite(result.size)?(result.size/1048576).toFixed(0)+" MiB":""].filter(Boolean).join(" · ");
        info.append(title,meta);
        const source=document.createElement("a");
        if(typeof result.archive_id==="string"&&/^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$/.test(result.archive_id)){
          source.href="https://archive.org/details/"+encodeURIComponent(result.archive_id);source.target="_blank";source.rel="noopener noreferrer";source.textContent="Check source and licence";info.append(source);
        }else if(result.source==="WebTorrent · Blender Foundation"){
          source.href="https://webtorrent.io/free-torrents";source.target="_blank";source.rel="noopener noreferrer";source.textContent="Check source and licence";info.append(source);
        }
        const add=document.createElement("button");add.type="button";add.className="tiny";add.textContent="Add to queue";
        const actions=document.createElement("div");actions.className="queue-actions";actions.append(add);
        const copy=document.createElement("button");copy.type="button";copy.className="tiny secondary";copy.textContent="Copy magnet";
        const link=document.createElement("input");link.type="text";link.readOnly=true;link.hidden=true;link.value="magnet:?xt=urn:btih:"+result.id;link.setAttribute("aria-label","Canonical magnet link");
        copy.addEventListener("click",async()=>{
          if(!current())return;
          try{if(!navigator.clipboard)throw Error("Clipboard unavailable");await navigator.clipboard.writeText(link.value);if(current())status.textContent="Magnet copied."}
          catch(_){if(current()){link.hidden=false;link.focus();link.select();status.textContent="Select and copy the magnet link."}}
        });
        actions.append(copy);info.append(link);
        const request_id="magnet-"+Date.now()+"-"+Math.random().toString(36).slice(2);
        add.addEventListener("click",async()=>{
          if(add.disabled||!current())return;
          if(!linkCapabilities.magnet||linkStorageAvailable===false){status.textContent="No eligible download worker or storage.";return}
          if(!consent.checked){status.textContent="Confirm you have permission to download this media.";consent.focus();return}
          add.disabled=true;add.textContent="Submitting…";
          try{
            const receipt=await post("/api/link-jobs",{url:"magnet:?xt=urn:btih:"+result.id,request_id,authorised:true});
            if(current()){add.textContent="Download requested";status.textContent=receipt.message||"Download requested; follow Queue."}
            void refresh();
          }catch(err){if(current()){status.textContent=err.message;add.disabled=false;add.textContent="Retry download"}}
        });
        row.append(info,actions);(groups[result.kind]||groups.other).push(row);
      }
      const heads={film:"Films",show:"TV shows",music:"Music",book:"Books",other:"Other"};
      for(const kind of Object.keys(groups)){
        const rows=groups[kind];if(!rows.length)continue;
        const head=document.createElement("li");head.className="find-group-head";head.setAttribute("role","presentation");head.textContent=heads[kind]+" ("+rows.length+")";
        out.append(head,...rows);
      }
      const shown=out.querySelectorAll(".queue-item").length;
      status.textContent=shown?shown+" compatible open torrents. Check the licence and "+(linkCapabilities.magnet?"choose a download or copy a magnet.":"copy a magnet; no qualified download worker available."):"No compatible openly licensed torrents found.";
    }catch(err){if(current())status.textContent=err.message||"Magnet search unavailable."}
    finally{busy=false;if(pending)void drain()}
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("sc-find-submit",invalidate);
  input.addEventListener("sc-youtube-miss",fallback);
  auto.addEventListener("change",()=>{
    try{localStorage.setItem("sc_magnet_fallback",auto.checked?"1":"0")}catch(_){}
    if(!auto.checked){invalidate();return}
    // Re-enabling auto applies to the next explicit Find; never transmit on toggle.
  });
  button.addEventListener("click",request);
})();
// #591: the Home control is always in the sticky app bar. It returns to the top
// of the room and moves keyboard/screen-reader focus there; the now-playing pill
// mirrors the playback card so the current item is visible from any section.
(()=>{
  const home=$("homeButton"),top=$("roomTop"),pill=$("barNow"),pillTitle=$("barNowTitle");
  const title=$("title"),state=$("state"),dash=$("dashboard");
  if(!home||!top||!pill||!pillTitle||!title||!state||!dash||!home.addEventListener)return;
  const still=()=>typeof matchMedia==="function"&&matchMedia("(prefers-reduced-motion: reduce)").matches;
  function syncRoomBlade(navigate=false){
    const target=$(location.hash.slice(1));
    const blade=target&&dash.contains(target)&&target.closest("#homePanel,#queuePanel,#findPanel,#mediaPanel,#peoplePanel,#screensPanel,#meshPanel,#advancedPanel");
    const selected=blade?blade.id:"";
    const previous=dash.getAttribute("data-room-blade")||"";
    if(selected)dash.setAttribute("data-room-blade",selected);
    else dash.removeAttribute("data-room-blade");
    for(const link of dash.querySelectorAll("nav a")){
      if(link.getAttribute("href")==="#"+(selected||"homePanel"))link.setAttribute("aria-current","page");
      else link.removeAttribute("aria-current");
    }
    if(navigate&&!dash.hidden&&target&&dash.contains(target)&&(selected||previous)){
      target.scrollIntoView({block:"start",behavior:"auto"});
      if((blade===target||["uploadCard","queuePanel","playback"].includes(target.id))&&!target.contains(document.activeElement)){
        const heading=$(target.id==="queuePanel"?"queueHeading":target.id==="uploadCard"?"uploadHeading":target.id==="playback"?"playbackHeading":selected==="homePanel"?"homeHeading":selected==="findPanel"?"findHeading":selected==="peoplePanel"?"peopleHeading":selected==="screensPanel"?"screensPanelHeading":selected==="meshPanel"?"meshTitle":selected==="advancedPanel"?"roomSettingsHeading":"localLiveHeading");
        if(heading&&heading.focus)heading.focus({preventScroll:true});
      }
    }
  }
  window.scBootRoute=()=>{if(location.hash&&!dash.hidden)syncRoomBlade(true)};
  window.addEventListener("hashchange",()=>syncRoomBlade(true));
  syncRoomBlade();
  const goHome=event=>{
    event.preventDefault();
    if(location.hash)history.replaceState(null,"",location.pathname+location.search);
    syncRoomBlade();
    window.scrollTo({top:0,behavior:still()?"auto":"smooth"});
    top.focus({preventScroll:true});
  };
  home.addEventListener("click",goHome);
  const logo=$("homeLogo");if(logo&&logo.addEventListener)logo.addEventListener("click",goHome);
  const idle=new Set(["","Nothing playing","—"]);
  function syncPill(){
    const text=(title.textContent||"").trim(),mode=(state.textContent||"").trim();
    const show=!dash.hidden&&!idle.has(text);
    if(pill.hidden===show)pill.hidden=!show;
    if(!show)return;
    if(pillTitle.textContent!==text)pillTitle.textContent=text;
    const paused=!/play|buffer/i.test(mode);
    pill.classList.toggle("paused",paused);
    const label="Now playing: "+text+(mode&&mode!=="—"?" ("+mode+")":"")+". Go to playback controls";
    if(pill.getAttribute("aria-label")!==label)pill.setAttribute("aria-label",label);
  }
  if(typeof MutationObserver!=="function"){syncPill();return}
  const watch=new MutationObserver(syncPill);
  for(const node of [title,state])watch.observe(node,{childList:true,characterData:true,subtree:true});
  watch.observe(dash,{attributes:true,attributeFilter:["hidden"]});
  const routeWatch=new MutationObserver(()=>{if(!dash.hidden&&location.hash)syncRoomBlade(!(window.scBootPending&&window.scBootPending()))});
  routeWatch.observe(dash,{attributes:true,attributeFilter:["hidden"]});
  syncPill();
})();
// Ticket 592: invite QR from the same origin. Handlers are attached before src so
// a fast or cached load is never missed; on failure the link remains the way in.
(()=>{
  const img=$("inviteQr"),fallback=$("inviteQrFallback");
  if(!img||!fallback||!img.addEventListener)return;
  img.addEventListener("load",()=>{img.hidden=false;fallback.hidden=true});
  img.addEventListener("error",()=>{img.hidden=true;img.removeAttribute("src");fallback.hidden=false});
  img.src="/join-qr.png";
})();
// Move, never clone, the invite so the same QR, link and listeners serve both states.
(function(){
  const dash=$("dashboard"),invite=$("roomInvite"),slot=$("homeInviteSlot");
  if(!dash||!invite||!slot||!dash.before||!slot.appendChild)return;
  function syncInvitePlacement(){
    if(dash.hidden){if(invite.nextElementSibling!==dash)dash.before(invite)}
    else if(invite.parentNode!==slot)slot.appendChild(invite);
  }
  syncInvitePlacement();
  if(typeof MutationObserver==="function"){
    new MutationObserver(syncInvitePlacement).observe(dash,{attributes:true,attributeFilter:["hidden"]});
  }
})();

(function(){
  const btn=document.getElementById("updateBtn"),line=document.getElementById("updateStatus");if(!btn)return;
  let busy=false,timer=0;
  function show(d){
    if(!d||!d.ok){btn.hidden=true;if(line)line.hidden=true;return}
    const h=d.home;
    if(line&&h){line.hidden=false;line.dataset.tone=h.tone||"";line.textContent=h.headline+(h.detail?" — "+h.detail:"")}
    btn.title=d.message||"";
    if(d.state==="available"&&d.can_start){btn.hidden=false;btn.disabled=busy;btn.textContent=h&&h.restarts?"Update and restart page":"Update"}
    else if(d.state==="updating"||d.state==="restarting"){btn.hidden=false;btn.disabled=true;btn.textContent=d.state==="updating"?"Updating…":"Restarting…"}
    else if(d.state==="blocked"&&d.can_start){btn.hidden=false;btn.disabled=true;btn.textContent="Update unavailable"}
    else btn.hidden=true;
    const fast=h&&h.busy;if(fast&&!timer)timer=setInterval(load,3000);else if(!fast&&timer){clearInterval(timer);timer=0}
  }
  async function load(){
    if(document.hidden||typeof csrf==="undefined"||!csrf)return;
    try{const r=await fetch("/api/update",{credentials:"same-origin",cache:"no-store"});show(r.ok?await r.json():null)}catch(_){}
  }
  // The portal goes away while it restarts. Reload (splash included) only once it has come back,
  // instead of guessing a delay; give up quietly if it never went down (nothing to restart).
  async function reloadWhenBack(){
    let down=false;
    for(let i=0;i<90;i++){
      await new Promise(r=>setTimeout(r,1000));
      try{await fetch("/api/session",{credentials:"same-origin",cache:"no-store"});if(down)return location.reload()}
      catch(_){down=true}
      if(!down&&i>=20)break;
    }
    busy=false;load();
  }
  btn.addEventListener("click",async()=>{
    busy=true;btn.disabled=true;
    try{
      let d=await post("/api/update",{});
      if(d.needs_confirmation){if(!confirm(d.message+" Update anyway?")){busy=false;return load()}d=await post("/api/update",{confirmed:true})}
      btn.textContent="Restarting…";
      showError("errorDash",d.message||"Restarting SmoothCast…");
      reloadWhenBack();
    }catch(e){showError("errorDash",e.message);busy=false;load()}
  });
  let last=0;
  window.updateTick=function(){const n=Date.now();if(n-last<60000)return;last=n;load()};
})();

</script></body></html>"""
_HTML = (_HTML.replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
         .replace("__SC_SETTINGS_CATALOG__", settings_catalog.web_overview_html() + magnet_sources.panel_html()
                  + portal_room_access.panel_html() + portal_host_receivers.panel_html())
         .replace("__SC_LIVE_POSTER__", portal_live_poster.panel_html())
         .replace("__SC_ROOM_NAV__", ui_tokens.web_room_nav_html())
         .replace("__SC_ROOM_GLANCE__", ui_tokens.web_glance_html())
         .replace("__SC_TAGLINE__", smoothcast_assets.TAGLINE)
         .replace("__SC_BOOT_BRAND__", smoothcast_assets.brand_svg("scBoot"))
         .replace("__SC_HEADER_BRAND__", smoothcast_assets.brand_svg()))
