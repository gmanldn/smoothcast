"""Small, PIN-protected shared-room dashboard hosted by the GTK application.

The portal uses Python's standard-library HTTP server so SmoothCast adds no
web framework or runtime dependency. GTK callbacks are supplied by the caller
and are dispatched onto the GTK main context by the application layer.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import nullcontext
from dataclasses import dataclass, replace as with_fields
from functools import lru_cache, partial, wraps
from http.server import BaseHTTPRequestHandler
import guest_messages
import hashlib
import errno
import hmac
import ipaddress
import json
import math
import re
import secrets
import select
import socket
import sys
import threading
import time
from typing import TYPE_CHECKING, Callable
from urllib.parse import parse_qs, urlsplit

import actions
import api_spec
import lan_guard
import lan_interfaces
import link_provision
import link_ubuntu_limit
import latency_stats
import cast_first_paint
import portal_upload_reuse
import portal_command_ack
import portal_commands
import volume_ceiling
import room_policy
from portal_errors import PortalError as PortalError, PortalRequestError as PortalRequestError
import command_trace
import demo_mode
import design_tokens
import donate
import ui_tokens
import smoothcast_assets
import error_log
import exporters
import failure_boundary
from http_listener import ThreadingHTTPServer
import task_runtime
import peer_discovery
import participant_panel
import paths
import portal_room
import portal_find_suggest
import portal_find_watch
import portal_host_receivers
import portal_transcript
import portal_live_poster
import portal_local_preview
import portal_open_local
import portal_brand_scene
import portal_toasts
import portal_page_css
import portal_page_scale_css
import ui_scale
import portal_page_js
import portal_mix_project_ui
import portal_update_reload
import portal_room_access
import portal_reduce_motion
import room_presence
from mdns_names import FRIENDLY_NAME_MAX as FRIENDLY_NAME_MAX, friendly_name, valid_friendly_name
import room_activity
import room_event_replay
import portal_screen_page
import portal_library_http
import mesh_upload_cache
import portal_mesh_http
import portal_update_http
import portal_pwa
import portal_host_welcome
import portal_accents
import portal_mesh_panel
import portal_network_panel
import portal_pool
import portal_share_http
import portal_flows
import portal_survey_panel
import portal_audio_panel
import portal_audio_scope
import portal_page_template
import portal_pane_builds
import portal_video_panel
import portal_pool_panel
import portal_queue_http
import queue_duplicate
import portal_cover
import portal_preview
from browser_range_transport import RangeRegistry
from growing_file import Stalled
import settings_catalog
import portal_routing
import portal_screens_http
import portal_external_identify
import find_classify
from portal_external_memory import ConfirmedMatches
import portal_identify_panel
import portal_sender_http
import portal_uploads
import shortcut_map
import version

if TYPE_CHECKING:
    import portal_sign_ins


PIN_DIGITS = "0123456789"
PIN_LENGTH = 6
MAX_BODY = 2048
IMPORT_MAX_BODY = 12 * 1024 * 1024  # base64 of a watched-state export (#2094)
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
SEARCH_STREAMS_TOTAL = 16  # each stream fans out to every mesh peer
SEARCH_STREAMS_PER_PARTICIPANT = 2
EVENT_POLL_SECONDS = 0.25
EVENT_PING_SECONDS = 15.0
EVENT_RESEND_SECONDS = 10.0
# #4000: transport changes reach each open page at once, coalesced to at most ten
# state frames a second; a playhead off its projection by more than this is a seek.
EVENT_MIN_FRAME_SECONDS = 0.1
EVENT_SEEK_TOLERANCE_SECONDS = 1.0
QUEUE_COMMAND_TTL = 120.0
QUEUE_COMMAND_CAPACITY = 512
CLIENT_SCHEMA = 1
MIN_PORT = 49152
MAX_PORT = 65535
DEFAULT_ROOM_PORT = 666
FALLBACK_ROOM_PORT = 8080
NODE_HELPER_BUDGET_S = 2.5
# A restart can overlap the previous generation still releasing the preferred port (#4076).
PREFERRED_PORT_WAIT_S = 3.0
PREFERRED_PORT_POLL_S = 0.25


def preferred_room_port(value: int, *, pick=secrets.randbelow) -> int:
    """Automatic startup uses the canonical port; fixed high ports remain supported."""
    if type(value) is not int:
        raise ValueError("Room port must be an integer")
    if value == 0:
        return DEFAULT_ROOM_PORT
    if not MIN_PORT <= value <= MAX_PORT:
        raise ValueError("Room port must be between 49152 and 65535")
    return value


# Windows reports a port held by another listener as WSAEACCES (10013) as well as
# WSAEADDRINUSE (10048). Python gives those OSErrors errno EACCES / EADDRINUSE and keeps
# the Windows code in ``winerror``, so check that field; elsewhere only EADDRINUSE counts.
_WINDOWS_PORT_TAKEN = frozenset({10013, 10048})


# The loopback mirror's own addresses (portal_loopback.LOOPBACK_ADDRESSES).
LOOPBACK_HOST_PEERS = frozenset({"127.0.0.1", "::1"})


def _port_is_taken(exc: OSError) -> bool:
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in _WINDOWS_PORT_TAKEN


def bind_room_server(address, pin, dispatch, **kwargs):
    """Atomic automatic bind from 666; preserve the explicit high-port path.

    Privileged ports on Linux use the fixed-ABI descriptor helper only when
    ordinary bind is denied. Never elevate the daemon or change global policy.
    """
    if address[1] != DEFAULT_ROOM_PORT:
        try:
            return _PortalHTTPServer(address, pin, dispatch, **kwargs), False
        except OSError as exc:
            if not _port_is_taken(exc):
                raise
            return _PortalHTTPServer((address[0], 0), pin, dispatch, **kwargs), True

    room, fallback = _scan_node_ports(address, pin, dispatch, **kwargs)
    if fallback and PREFERRED_PORT_WAIT_S > 0:
        preferred = _await_preferred_port(address, pin, dispatch, **kwargs)
        if preferred is not None:
            room.server_close()
            return preferred, False
    return room, fallback


def _await_preferred_port(address, pin, dispatch, **kwargs):
    """Briefly retry only the preferred port; None leaves the stand-in listener serving.

    Start-up only: the old generation is releasing it, so adopt it as soon as it frees
    rather than staying on a fallback until the next launch. Never elevates or changes policy.
    """
    from lan80_provider import bind_private_port, node_helper_available
    deadline = time.monotonic() + PREFERRED_PORT_WAIT_S
    while True:
        try:
            return _PortalHTTPServer((address[0], DEFAULT_ROOM_PORT), pin, dispatch, **kwargs)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM) and node_helper_available(address[0]):
                listener = bind_private_port(address[0], DEFAULT_ROOM_PORT,
                                             timeout=min(NODE_HELPER_BUDGET_S, deadline - time.monotonic()))
                if listener is not None:
                    try:
                        return _PortalHTTPServer((address[0], DEFAULT_ROOM_PORT), pin, dispatch,
                                                 listener=listener, **kwargs)
                    except BaseException:  # noqa: BLE001 - close helper listener before re-raising
                        listener.close()
                        raise
            elif not _port_is_taken(exc):
                if exc.errno not in (errno.EACCES, errno.EPERM):
                    raise
                return None  # not allowed, and no helper to ask: waiting cannot change that (#10798)
        if time.monotonic() + PREFERRED_PORT_POLL_S >= deadline:
            return None
        time.sleep(PREFERRED_PORT_POLL_S)


def _scan_node_ports(address, pin, dispatch, **kwargs):
    from lan80_provider import bind_private_port, node_helper_available
    denied = False
    helper_deadline = None
    helper_available = None
    for port in range(DEFAULT_ROOM_PORT, DEFAULT_ROOM_PORT + 10):
        try:
            return _PortalHTTPServer((address[0], port), pin, dispatch, **kwargs), port != DEFAULT_ROOM_PORT
        except OSError as exc:
            if _port_is_taken(exc):
                continue
            if exc.errno not in (errno.EACCES, errno.EPERM):
                raise
            denied = True
            # A missing v2 helper cannot bind any of the ten node ports.
            # A slow or wedged helper must not multiply startup delay by ten.
            if helper_available is None:
                helper_available = node_helper_available(address[0])
                helper_deadline = time.monotonic() + NODE_HELPER_BUDGET_S
            if not helper_available:
                continue
            remaining = helper_deadline - time.monotonic()
            if remaining <= 0:
                continue
            listener = bind_private_port(address[0], port, timeout=remaining)
            if listener is not None:
                try:
                    return _PortalHTTPServer((address[0], port), pin, dispatch,
                                             listener=listener, **kwargs), port != DEFAULT_ROOM_PORT
                except BaseException:  # noqa: BLE001 - close helper listener before re-raising
                    listener.close()
                    raise
    if denied:
        error_log.log("Automatic node ports 666–675 require LAN listener setup; using an unprivileged fallback.",
                      code="entry.node_port_needs_setup")
    for port in range(FALLBACK_ROOM_PORT, FALLBACK_ROOM_PORT + 10):
        try:
            return _PortalHTTPServer((address[0], port), pin, dispatch, **kwargs), True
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
    name: str = ""
    entered: float = 0.0    # wall clock, kept over a restart
    limited: bool = False   # back after a restart (#10860): may read and search, nothing else
    was_host: bool = False  # a limited session has no host rights until it is exchanged


def new_pin(*, choice=secrets.choice) -> str:
    """Return a six-digit PIN using a cryptographically secure chooser."""
    return "".join(choice(PIN_DIGITS) for _ in range(PIN_LENGTH))


@lru_cache(maxsize=1)
def page_build() -> str:
    """Version plus the served page's hash, never a duplicated release constant."""
    import sender_companion_files  # first use: keep it off the start-up import path
    return version.__version__ + "-" + hashlib.sha256(
        (_page_template() + portal_screen_page.panel_html() + portal_mesh_panel.panel_html()
         + portal_network_panel.panel_html() + portal_pool_panel.panel_html()
         + portal_audio_panel.panel_html() + portal_audio_scope.panel_html() + portal_video_panel.panel_html()
         + portal_survey_panel.panel_html() + shortcut_map.browser_json()
         + portal_pwa.REGISTER_HEAD + portal_accents.literal()
         + sender_companion_files.OFFER_SCRIPT).encode("utf-8")
    ).hexdigest()[:12]


def _same_page_build(client: str | None, current: str) -> bool:
    """Same executable document across release-only bumps; schema is checked by caller."""
    if client == current:
        return True
    pattern = r"[0-9]+\.[0-9]+\.[0-9]+-([0-9a-f]{12})"
    old = re.fullmatch(pattern, client) if isinstance(client, str) else None
    new = re.fullmatch(pattern, current)
    return bool(old and new and old[1] == new[1])


def _display_version() -> str:
    import applied_identity
    return applied_identity.public_identity()["label"]


def _build_label() -> str:
    """Room update-button build line: version and codename, no commit date."""
    import commit_identity
    return commit_identity.without_date(_display_version())


def _page(*, room_name: object = None, pin_required: bool | None = None,
          host_client: bool = False) -> bytes:
    # Keep optional panels inside #dashboard: their grid placement and login
    # visibility must follow the rest of the authenticated room controls.
    dashboard_close = '</div>\n<dialog id="shortcutsHelp"'
    scaled = ui_scale.snapped  # pane styles join the page's one scale; cached per pane
    markup = _page_template().replace("<!--SC_MESH_DETAILS-->", scaled(portal_mesh_panel.panel_html()), 1)
    markup = markup.replace("<!--SC_NETWORK_PANEL-->", scaled(portal_network_panel.panel_html()), 1)
    markup = markup.replace("<!--SC_SCREENS_PANEL-->", scaled(portal_screen_page.panel_html()), 1)
    markup = markup.replace(dashboard_close, scaled(portal_pool_panel.panel_html() + portal_audio_panel.panel_html()
                            + portal_audio_scope.panel_html() + portal_video_panel.panel_html() + portal_survey_panel.panel_html())
                            + dashboard_close, 1)
    markup = markup.replace("</head><body>", portal_pwa.REGISTER_HEAD + "</head><body>", 1)
    # With a House PIN the owner's page stays byte-identical to a guest's (#3421), so no offer there.
    if host_client and not pin_required:
        import sender_companion_files  # first use: keep it off the start-up import path
        if sender_companion_files.offer_pending():
            markup = markup.replace("</head><body>", sender_companion_files.OFFER_SCRIPT + "</head><body>", 1)
    markup = (markup.replace("__SC_BUILD__", page_build())
            .replace("__SC_PANES__", json.dumps(portal_pane_builds.pane_builds()))
            .replace("__SC_VERSION__", _build_label())
            .replace("<!--SC_DEMO-->", _demo_badge())
            .replace("__SC_SCHEMA__", str(CLIENT_SCHEMA))
            .replace("__SC_SHORTCUTS__", shortcut_map.browser_json())
            .replace("__SC_ACCENTS__", portal_accents.literal())
            )
    if pin_required is not None:
        markup = markup.replace("__PIN_REQUIRED__", "1" if pin_required else "0")
    # Copy only: the same address check login() uses picks the owner's first-run screen (#3421).
    # With a House PIN the owner keeps the PIN form: this page cannot show them the PIN.
    markup = portal_host_welcome.apply(markup, host_client=bool(host_client and not pin_required))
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
    # Winsock SO_REUSEADDR allows a second listener to steal/share a live
    # port. Room ownership and authentication require exclusive binding.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    request_queue_size = MAX_HTTP_CONNECTIONS

    def __init__(self, address, pin: str, dispatch: Callable, *, clock=time.monotonic,
                 pin_required: bool = True,
                 status_snapshot: Callable[[], dict | None] | None = None,
                 uploads: portal_uploads.UploadManager | None = None,
                 hostname: str | None = None,
                 commands: portal_commands.CommandDispatcher | None = None,
                 fence: portal_commands.CommandFence | None = None,
                 ack: portal_command_ack.PortalCommandAck | None = None,
                 peer_directory: peer_discovery.PeerDirectory | None = None,
                 room: portal_room.PortalRoom | None = None, room_name: object = None,
                 listener=None) -> None:
        # Bound accepted sockets before ThreadingHTTPServer allocates a worker,
        # including clients that stall while sending request headers.
        self._connection_slots = threading.BoundedSemaphore(MAX_HTTP_CONNECTIONS)
        if listener is None:
            super().__init__(address, _Handler)
        else:
            # The provider has already checked family, address and SO_ACCEPTCONN.
            # Adopt the open socket; never rebind or reserve then release the port.
            super().__init__(address, _Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = listener
            self.server_address = listener.getsockname()
            self.server_name, self.server_port = self.server_address
        self.pin = pin
        self.dispatch = dispatch
        self.uploads = uploads
        if uploads is not None:
            uploads.forget_copy = self._forget_mesh_copy
            uploads.forget_prepared = self._forget_prepared
        self.link_jobs = None
        self.youtube_queue_enabled: Callable[[], bool] | None = None
        self.mesh_acquisition_activity = None
        self.room = room or portal_room.PortalRoom(clock=clock)
        if room_name is not None:  # the saved name; a host without a status publish relies on it (#3148)
            self.room.set_name(room_name)
        # Re-read per guest join so a host lock takes effect at once (#2840).
        self.guest_policy_path = paths.config_dir() / "room_policy.json"
        self.capability_policy_path = paths.config_dir() / room_policy.FILE_NAME
        self.peer_directory = peer_directory
        self.clock = clock
        self.fence = fence or portal_commands.CommandFence(clock=clock)
        self.commands = commands or portal_commands.CommandDispatcher(
            self._apply_default_command, fence=self.fence, clock=clock, ack=ack)
        self.request_limiter = portal_commands.ParticipantRateLimiter(clock=clock)
        self.pin_required = bool(pin_required)
        self.status_snapshot = status_snapshot
        self.status_peek: Callable[[], tuple[int, dict] | None] | None = None
        # Optional ``PublishedStatus.wait_newer``: wakes event streams on a new revision.
        self.status_wait: Callable[[int, float], int] | None = None
        # Republishes the status after a command rotated the fence (headless host), so the next
        # status read carries the new session id and revision, not the pre-command ones.
        self.after_command: Callable[[], object] | None = None
        self.stopping = threading.Event()
        self._early_cast_slot = threading.BoundedSemaphore(1)
        self.browser_ranges = RangeRegistry()
        self._upload_indexes: dict[str, str] = {}
        self._upload_index_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._event_streams: dict[str, int] = {}
        self._page_seen: float | None = None  # last page status read or stream close (#9009)
        self._search_streams: dict[str, int] = {}
        self.room_events = room_event_replay.RoomEventLedger()
        self.external_matches = ConfirmedMatches()
        self.external_candidates = {}
        self.external_candidates_lock = threading.RLock()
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
        self.sign_ins: portal_sign_ins.SignIns | None = None  # set by SignIns.attach
        # Keys of cookies the host ended, so a tab can tell revocation from idle expiry (#7029).
        self._revoked_keys: OrderedDict[str, None] = OrderedDict()
        self.queue_ids: set[str] = set()
        portal_screens_http.attach(self)
        self.update_runner = None   # UpdateRunner, attached by the app (#711)
        self.update_allow_remote = False
        self.mesh_feed = None       # set by the app when the mesh runs (#402/#405)
        self.survey_receivers = None  # callable -> (cast, dlna) from the app's discovery (#710)
        self.room_survey = None
        self.survey_sweeper = None   # lan_sweep.Sweeper (host-toggled light scan)
        self.survey_prefs_save = None
        # Installed host supplies an off-owner-thread durable config receipt.
        self.confirm_room_name: Callable[[str], bool] | None = None
        self._room_rename_lock = threading.Lock()
        self._attempts: dict[str, deque[float]] = {}
        self._lockouts: dict[str, float] = {}
        self.failures = failure_boundary.Notifier()
        port = self.server_address[1]
        self._allowed_hosts = {
            f"{self.server_address[0]}:{port}".lower(),
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",  # the loopback mirror (#4075) serves this room on ::1 too
        }
        if hostname:
            self._allowed_hosts.update({f"{hostname}.local:{port}", f"{hostname}.local"})
        self._allowed_hosts.update({f"{lan_guard.ENTRY_NAME}:{port}", lan_guard.ENTRY_NAME})
        self.secure = None          # the HTTPS listener (#340), set by portal_https.attach when switched on
        self.secure_problem = ""
        # Last, so a bind that fails or retries never pays for it; before serving, so the first
        # visitor after a restart does not wait about a second for the page to be built (#10243).
        try:
            page_build()
        except Exception:  # noqa: BLE001 - the room still starts; the request that needs the page reports it
            error_log.log("The room page could not be built at start-up", exc_info=True, code="internal.unexpected")

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # noqa: BLE001 - release admission if worker creation fails
            self._connection_slots.release()
            raise

    def finish_request(self, request, client_address):
        secure = self.secure
        if secure is None or not secure.carries(request):
            return super().finish_request(request, client_address)
        if secure.greet(request):
            try:
                super().finish_request(request, client_address)
            except ConnectionError:
                pass                # a browser that opened a spare connection and never used it
            finally:
                secure.farewell(request)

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
                503, "SmoothCast could not accept that command. Retry the action.",
                code="internal.unexpected") from exc
        session_id, revision, _owner = self.fence.rotate()
        if self.after_command is not None:
            try:
                self.after_command()
            except Exception:  # noqa: BLE001 - the status publish is best-effort after an applied command
                pass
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

    def include_upload_index(self, owner: str, upload_id: str, result: dict) -> None:
        """Recover an existing range source on authenticated upload receipts.

        A lost chunk acknowledgement or a paused browser must not strand an
        active decoder. Never allocate a new source or replay Cast Now here.
        """
        if (result.get("queue_only") or result.get("early_cast_state") not in {"requested", "active", "awaiting_index"}
                or result["received"] >= result["size"]):
            return
        key = self._session_key(owner)
        with self._upload_index_lock:
            source_id = self._upload_indexes.get(upload_id)
            if source_id is not None and self.browser_ranges.get(key, source_id) is not None:
                result["index_source"] = source_id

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
                   "duration": cast_first_paint.upload_seconds(self, upload_id),
                   "client": result.get("client", ""), "_portal_auth_key": key}

        started = []

        def work(_scope):
            started.append(True)
            accepted = transient = False
            try:
                if not self.stopping.is_set() and self.session_key_active(key):
                    payload["cast_target"] = uploads.cast_target(owner, upload_id)
                    self.dispatch("cast_upload", payload)
                    accepted = True
            except Exception as exc:  # noqa: BLE001 - leave completion eligible
                transient = isinstance(exc, PortalRequestError) and exc.status in (409, 503)
            finally:
                if not accepted:
                    with command_trace.scope("portal", "early_cast"):
                        command_trace.stage("early_cast_declined")
                try:
                    uploads.mark_early_cast(upload_id, accepted=accepted, transient=transient)
                finally:
                    self._early_cast_slot.release()

        # Run on the bounded task runtime, not a raw thread: a shutting-down or
        # unavailable runtime declines the early cast exactly like a failed start.
        runtime = task_runtime.shared()
        def expired(_result, _error):
            # Deadline hit while queued: work never ran, so release its slot here.
            if not started:
                uploads.mark_early_cast(upload_id, accepted=False, transient=True)
                self._early_cast_slot.release()

        if runtime.submit("network", runtime.scope(deadline=120.0), work, expired) is None:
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
        self.note_page()

    def note_page(self) -> None:
        self._page_seen = self.clock()

    def page_open(self) -> bool:
        """Is a joined page visible? Hidden tabs close their stream and stop polling."""
        with self._event_lock:
            if self._event_streams:
                return True
        # The linger covers reloads, stream reconnects (15 s) and backed-off polls (30 s).
        return self._page_seen is not None and self.clock() - self._page_seen < 60.0

    def acquire_search_stream(self, participant_id: str) -> bool:
        """Admit one more house-search stream: at most 16 in total and 2 per participant."""
        with self._event_lock:
            if (sum(self._search_streams.values()) >= SEARCH_STREAMS_TOTAL
                    or self._search_streams.get(participant_id, 0) >= SEARCH_STREAMS_PER_PARTICIPANT):
                return False
            self._search_streams[participant_id] = self._search_streams.get(participant_id, 0) + 1
            return True

    def release_search_stream(self, participant_id: str) -> None:
        with self._event_lock:
            left = self._search_streams.get(participant_id, 0) - 1
            if left > 0:
                self._search_streams[participant_id] = left
            else:
                self._search_streams.pop(participant_id, None)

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
            renditions = getattr(self, "local_renditions", None)
            if renditions is not None:
                renditions.close()
            commands = getattr(self, "commands", None)
            if commands is not None:
                commands.close()
        finally:
            super().server_close()

    def _forget_mesh_copy(self, key: str) -> bool:
        import mesh_cache_forget  # first use: keep it off the start-up import path
        return self.library_browser is not None and mesh_cache_forget.forgotten(self, key)

    def _forget_prepared(self, sources) -> bool:
        return self.local_renditions.forget(sources)

    def service_actions(self) -> None:
        """Expire sessions and stale presence on the server's regular poll."""
        with self._lock:
            self._expire_sessions(self.clock())
            live = frozenset(self._sessions)
        self.screens.retain_owner_keys(live.__contains__)
        self.browser_ranges.retain_owner_keys(live.__contains__)
        self.room.expire_inactive(self.clock())
        if self.uploads is not None:
            self.uploads.sweep_stale_soon()  # hourly, and with every page closed too
        kept = getattr(self, "sign_ins", None)
        if kept is not None:
            kept.save_soon(self)

    def host_allowed(self, host: str) -> bool:
        import superquiz_name  # first use: keep it off the start-up import path
        return bool(host) and (host.lower() in self._allowed_hosts or self._secure_host(host) or lan_guard.is_entry_host(host)
                               or superquiz_name.is_superquiz_host(host))

    def _secure_host(self, host: str) -> bool:
        return self.secure is not None and self.secure.serves(host)

    def origin_allowed(self, origin: str, host: str) -> bool:
        try:
            parsed = urlsplit(origin)
            return (parsed.scheme == ("https" if self._secure_host(host) else "http") and parsed.netloc.lower() == host.lower()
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
                wait = self.lockout_remaining(client)
                if wait > 0:
                    raise PortalRequestError(
                        401, f"Too many incorrect PINs. Wait {wait} second{'' if wait == 1 else 's'}, "
                             "then enter the House PIN again.")
                raise PortalRequestError(401, "Incorrect PIN. Check the House PIN on the SmoothCast computer.")
            is_host = self.is_host_client(client)
            token, csrf, participant = (self.create_session(name, is_host=True) if is_host
                                         else self.create_session(name))
            self._sessions[self._session_key(token)].is_host = is_host
        if self.sign_ins is not None:
            self.sign_ins.save(self)
        return token, csrf, participant

    def is_host_client(self, client: str) -> bool:
        """Use the accepted TCP peer and current local OS interface ownership."""
        try:
            remote = ipaddress.ip_address(client.split("%", 1)[0])
            bound = ipaddress.ip_address(str(self.server_address[0]).split("%", 1)[0])
            if isinstance(remote, ipaddress.IPv6Address) and remote.ipv4_mapped:
                remote = remote.ipv4_mapped
            if isinstance(bound, ipaddress.IPv6Address) and bound.ipv4_mapped:
                bound = bound.ipv4_mapped
            if bound.is_unspecified:
                return False
            if remote == bound:
                return True
            # Only the two actual mirror addresses; never all of 127/8.
            if str(remote) in LOOPBACK_HOST_PEERS:
                return True
            # On multihomed pnodes, the browser can use another live local
            # interface as its source. No hostname or HTTP header is authority.
            return lan_interfaces.owns_live_peer_address(client)
        except ValueError:
            return False

    def session_is_host(self, token: str | None) -> bool:
        """Whether this live session was authenticated by a browser on this host."""
        return self.session_key_is_host(self._session_key(token) if token else None)

    def host_session_key(self) -> str | None:
        """Key of one live host-computer session, or None; owner of host-initiated prefetch."""
        with self._lock:
            self._expire_sessions(self.clock())
            return next((key for key, s in self._sessions.items() if s.is_host), None)

    def host_participant_ids(self) -> set[str]:
        """Participant ids of live sessions opened from the host computer."""
        with self._lock:
            self._expire_sessions(self.clock())
            return {s.participant_id for s in self._sessions.values() if s.is_host}

    def session_key_is_host(self, key: str | None) -> bool:
        if not isinstance(key, str) or len(key) != 64:
            return False
        with self._lock:
            self._expire_sessions(self.clock())
            session = self._sessions.get(key)
            return bool(session and session.is_host)

    def _sign_ins_lock(self):
        """The saved sign-ins' lock, when this room keeps them, goes before the server's own locks."""
        return self.sign_ins.lock if self.sign_ins is not None else nullcontext()

    def _note_revoked(self, keys) -> None:
        for key in keys:
            self._revoked_keys[key] = None
        while len(self._revoked_keys) > 256:
            self._revoked_keys.popitem(last=False)

    def was_revoked(self, token: str | None) -> bool:
        """True when the host ended this cookie; false for idle expiry or a restart."""
        with self._lock:
            return bool(token) and self._session_key(token) in self._revoked_keys

    def revoke_participant(self, participant_id: str) -> int:
        """Host-only: drop every session for one room identity, not playback."""
        with self._sign_ins_lock(), self._queue_command_lock, self._lock:
            keys = [key for key, value in self._sessions.items()
                    if value.participant_id == participant_id]
            if keys and self.sign_ins is not None:
                self.sign_ins.save(self, without=frozenset(keys))
            for key in keys:
                self._sessions.pop(key, None)
            self._note_revoked(keys)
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
        with self._sign_ins_lock(), self._queue_command_lock, self._lock:
            with self.external_candidates_lock:
                self.external_matches.reset()
                self.external_candidates.clear()
            old_pin = self.pin
            new_pin_value = new_pin()
            while new_pin_value == old_pin:
                new_pin_value = new_pin()
            owner_keys = set(self._sessions)
            if self.sign_ins is not None:
                waiting = frozenset(self.sign_ins.waiting)
                self.sign_ins.save(self, without=owner_keys | waiting, pin=new_pin_value)
                self.sign_ins.pin = new_pin_value
                self.sign_ins.waiting.clear()
                self._note_revoked(waiting)
            participants = {session.participant_id for session in self._sessions.values()}
            self._sessions.clear()
            self._note_revoked(owner_keys)
            self.room_events.clear()
            for participant_id in participants:
                self.room.leave(participant_id)
            # A new PIN starts a new room: previous participants and titles
            # must never appear in a new guest's activity feed.
            self.room.reset_history()
            self._queue_command_cache.clear()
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

    def create_session(self, name: object = "Guest", *,
                       is_host: bool = False) -> tuple[str, str, portal_room.Participant]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        now = self.clock()

        def register(_role: str) -> portal_room.Participant:
            while len(self._sessions) >= MAX_SESSIONS:
                key, session = self._sessions.popitem(last=False)
                self.room.leave(session.participant_id)
                self.room_events.forget(session.participant_id)
            # Move stale clients to the dormant roster before checking capacity.
            self.room.expire_inactive(now)
            participant = self.room.join(name, now=now)
            self._sessions[self._session_key(token)] = _Session(
                csrf, now + SESSION_SECONDS, participant.id, is_host=is_host, name=participant.name,
                entered=self.sign_ins.now() if self.sign_ins is not None else 0.0,
            )
            return participant

        with self._lock:
            self._expire_sessions(now)
            if is_host:
                participant = register("host")
            else:
                # A locked room or unreadable policy refuses before anything is
                # registered or evicted (#2840, #2818); the host is never locked out.
                try:
                    policy = participant_panel.Policy(self.guest_policy_path)
                except Exception:  # noqa: BLE001 - fail closed on any policy fault
                    policy = None
                try:
                    participant = participant_panel.admit_guest(policy, register)
                except participant_panel.GuestRefused as exc:
                    raise PortalRequestError(exc.status, exc.message, code=exc.code) from exc
        return token, csrf, participant

    def return_sign_in(self, key: str, one: portal_sign_ins.SignIn, seconds_left: float) -> bool:
        """Give a saved sign-in a limited session, under the rules for anyone who joins now."""
        now = self.clock()

        def register(_role: str) -> portal_room.Participant:
            self.room.expire_inactive(now)
            return self.room.join(one.name, now=now, returning=True)

        with self._lock:
            self._expire_sessions(now)
            if len(self._sessions) >= MAX_SESSIONS:
                return False
            try:
                participant = (register("host") if one.is_host else participant_panel.admit_guest(
                    participant_panel.Policy(self.guest_policy_path), register))
            except (participant_panel.GuestRefused, portal_room.RoomError):
                return False        # locked or full: the sign-in keeps waiting
            self._sessions[key] = _Session(
                secrets.token_urlsafe(24), now + seconds_left, participant.id, name=participant.name,
                entered=one.entered, limited=True, was_host=one.is_host)
            return True

    def session_is_limited(self, token: str | None) -> bool:
        """Whether this live session came back after a restart and was not exchanged yet."""
        with self._lock:
            session = self._sessions.get(self._session_key(token)) if token else None
            return bool(session and session.limited)

    def session_was_host(self, token: str | None) -> bool:
        with self._lock:
            session = self._sessions.get(self._session_key(token)) if token else None
            return bool(session and session.was_host)

    def session_seconds_left(self, token: str) -> int:
        with self._lock:
            session = self._sessions.get(self._session_key(token))
            return 0 if session is None else max(0, math.ceil(session.expiry - self.clock()))

    def session_key_active(self, key: object) -> bool:
        """Verify an internal opaque hashed cookie at the execution boundary."""
        if not isinstance(key, str) or len(key) != 64:
            return False
        with self._lock:
            self._expire_sessions(self.clock())
            return key in self._sessions

    def session_key_has_capability(self, key: object, capability: str) -> bool:
        """Recheck a live session's capability at the owner execution boundary."""
        if not isinstance(key, str) or len(key) != 64:
            return False
        with self._lock:
            self._expire_sessions(self.clock())
            session = self._sessions.get(key)
            if session is None:
                return False
            return capability in self.participant_capabilities(
                session.participant_id, host=session.is_host)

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

    def session_key_participant(self, key: object) -> str | None:
        """The room identity behind a live internal session key."""
        with self._lock:
            session = self._sessions.get(key) if self.session_key_active(key) else None
            return None if session is None else session.participant_id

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

        The host is unrestricted. Guests hold the room's capability preset
        (default ``house_guest``: the full guest set, never ``room:host``).
        """
        del participant_id  # Room roles are shared; host authority comes from the local connection.
        if host:
            return {cap for cap in api_spec.ROUTE_CAPABILITIES.values() if cap is not None}
        preset = room_policy.load(self.capability_policy_path)
        return {cap for cap in room_policy.capabilities_for(preset)
                if cap in room_policy.CAPABILITIES and cap != "room:host"}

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
        # A neighbour move is resolved when it commits, so it needs no fence (#9371).
        neighbour_move = portal_queue_http.is_neighbour_move(body)
        if not (neighbour_move and revision is None) and (
                isinstance(revision, bool) or not isinstance(revision, int)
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
                    if neighbour_move:
                        # With no fence to refuse a late retry, the store must know it too.
                        payload = {**payload, "_portal_command_key": hashlib.sha256(
                            f"{participant_id}\n{command_id}".encode()).hexdigest()}
                    message = self.dispatch(action, payload)
                    status, result = 202, (
                        message if isinstance(message, (queue_duplicate.QueueNotice, portal_queue_http.MoveNotice))
                        else str(message or "Queue updated"))
                except PortalRequestError as exc:
                    status, result = exc.status, exc.message
                except Exception:  # noqa: BLE001 - any queue edit failure becomes a 503
                    status, result = 503, "SmoothCast could not accept that queue edit. Retry the action."
                if status >= 400:
                    command_trace.stage("rejected", code=status)
            if getattr(result, "moved", True):  # a move that kept its place is not news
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

    def lockout_remaining(self, client: str) -> int:
        """Whole seconds left on this address's PIN lockout; 0 when not locked out."""
        with self._lock:
            return max(0, math.ceil(self._lockouts.get(client, 0.0) - self.clock()))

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
            if _secret_equal(pin, self.pin):
                attempts.clear()
                self._lockouts.pop(client, None)
                return True
            attempts.append(now)
            return False


def _playhead_motion(state: object, sent_at: float) -> tuple[float, float, float] | None:
    """(position, rate, anchor time) of a sent frame's playhead; rate 0 while it stands still.

    The anchor is when the published position was read, so the snapshot's age is
    taken off the send time; another app's cast moves only while neither paused
    nor buffering."""
    if not isinstance(state, dict):
        return None
    position = state.get("position")
    if not isinstance(position, (int, float)) or isinstance(position, bool):
        return None
    try:
        if not math.isfinite(position):
            return None
    except OverflowError:  # a huge integer cannot be a playhead
        return None
    external = state.get("external") if state.get("state") == "EXTERNAL" else None
    moving = (state.get("state") == "PLAYING" if external is None else
              isinstance(external, dict) and not external.get("paused") and not external.get("buffering"))
    rate = state.get("rate") if external is None else (external.get("rate") if isinstance(external, dict) else None)
    speed = rate if isinstance(rate, (int, float)) and 0.05 <= rate <= 4 else 1.0
    age = state.get("snapshot_age_ms")
    age = age / 1000 if isinstance(age, (int, float)) and age >= 0 else 0.0
    return float(position), (float(speed) if moving else 0.0), sent_at - age


def _playhead_jumped(motion: tuple[float, float, float] | None, state: object, now: float) -> bool:
    """True when the published playhead left the sent frame's projection: a seek,
    a restart or a receiver correcting the clock, not ordinary playback."""
    current = _playhead_motion(state, now)
    if motion is None or current is None:
        return False
    position, rate, at = motion
    expected = position + max(0.0, now - at) * rate
    return abs(current[0] - expected) > EVENT_SEEK_TOLERANCE_SECONDS


def _meter_envelope_deadline(state: object, now: float) -> float | None:
    """When a sent frame's level envelope is about to run out on a playing page, else None.

    A first envelope is often only seconds long (the analyser has just started), and
    the page blanks its meters past the last frame, so it must not wait for the resend."""
    if not isinstance(state, dict) or state.get("state") != "PLAYING":
        return None
    levels = state.get("levels")
    frames = levels.get("frames") if isinstance(levels, dict) else None
    if not frames:
        return None
    rate, age = state.get("rate"), state.get("snapshot_age_ms")
    speed = rate if isinstance(rate, (int, float)) and 0.05 <= rate <= 4 else 1.0
    old = age / 1000 if isinstance(age, (int, float)) and age >= 0 else 0.0
    # One second early; never more than one such frame a second.
    return now + max(1.0, (len(frames) * levels.get("frame_s", 0.0) - old) / speed - 1.0)


def _secret_equal(supplied: str, expected: str) -> bool:
    """Constant-time text compare that tolerates lone surrogates from JSON ``\\ud800`` escapes."""
    return hmac.compare_digest(supplied.encode("utf-8", "surrogatepass"),
                               expected.encode("utf-8", "surrogatepass"))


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
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError):
            # The caller went away, or a dependency dropped or timed out (#9436): a
            # listener still waiting is told so, a gone one makes the write fail quietly.
            self.close_connection = True
            if not self._started:
                try:
                    self._error(503, "SmoothCast lost a connection it needed. Retry the action.",
                                code="internal.unexpected")
                except OSError:
                    pass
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
        self._req_t0 = time.monotonic()  # request line read: idle keep-alive wait is excluded
        if not lan_guard.is_lan_address(self.client_address[0]):
            self.send_error(403)
            return False
        import superquiz_name
        return superquiz_name.admit(self)

    def handle_one_request(self) -> None:
        import portal_route_label
        uploads = getattr(self.server, "uploads", None)
        if uploads is not None:
            uploads.sweep_stale_soon()  # hourly directory scan runs off the request thread
        self._req_t0 = None
        self._is_stream = False
        try:
            super().handle_one_request()
        finally:
            t0 = self._req_t0
            if t0 is not None:   # skip idle keep-alive timeouts; numbers only, no path/peer
                name = "portal.stream" if self._is_stream else "portal.request"
                portal_route_label.record(latency_stats.shared(), name, getattr(self, "command", None),
                                          getattr(self, "path", None), (time.monotonic() - t0) * 1000.0)

    def log_message(self, _format: str, *_args: object) -> None:
        # Request paths, cookies, PINs, and remote addresses can contain secrets
        # or private LAN details; the portal deliberately emits no access log.
        return

    def _send(self, status: int, payload: dict | bytes, *, content_type="application/json",
              cookie: str | None = None, extra_headers: dict[str, str] | None = None,
              csp: str | None = None) -> None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         csp or "default-src 'self'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; worker-src 'self' blob:; connect-src 'self'; "
                         # A file opened on this device plays from an object URL (#5586): media only.
                         "media-src 'self' blob:; "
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
        self._settle_unread_request()

    def _send_sse_start(self) -> None:
        self.send_response(200)
        self._is_stream = True
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Connection", "close")
        self.end_headers()

    def _send_sse_event(self, event: str, payload: dict) -> bool:
        try:
            data = json.dumps(payload, separators=(",", ":"))
            self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode("utf-8"))
            self.wfile.flush()
            return True
        except (OSError, ValueError):
            self.close_connection = True
            return False

    def _settle_unread_request(self, limit: int = 65536) -> None:
        """Close after a reply without resetting the peer when its body went unread.

        Windows turns a close with unread request bytes into a reset, so a client that
        posted a refused request sees ``ConnectionAbortedError`` instead of the 4xx.
        Send FIN, then swallow what is already queued (bounded, never waits long).
        """
        try:
            self.wfile.flush()
            conn = self.connection
            if self._secure():
                self.server.secure.farewell(conn)
            conn.shutdown(socket.SHUT_WR)
            left = limit
            while left > 0 and select.select([conn], [], [], 0.05)[0]:
                chunk = conn.recv(min(left, 8192))
                if not chunk:
                    break
                left -= len(chunk)
        except (OSError, ValueError):
            return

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
                .replace("/*STANDALONE_BUTTONS*/", portal_screen_page.STANDALONE_BUTTON_CSS)
                .replace("__SC_NODES_BRAND__", smoothcast_assets.brand_svg("scNodes"))
                .replace("__MINE__", mine).replace("__ROWS__", rows)
                .replace("__SC_VERSION__", _display_version())
                .replace("<!--SC_DEMO-->", _demo_badge()))
        return self._send(200, body.encode("utf-8"), content_type="text/html; charset=utf-8")

    def _room_payload(self, participant_id: str, *, host: bool = False) -> dict:
        """The authenticated status document shared by /api/status and /api/events."""
        import activity_feed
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
        if not host:  # other receivers' activity is owner-local (#8567)
            state.pop("external_devices", None)
            state["volume_limit"] = volume_ceiling.GUEST_LIMIT
        uploads = self.server.uploads
        state["room_transfers"] = uploads.room_transfers() if uploads is not None else []
        receipts = uploads.room_queue_receipts(live_ids) if uploads is not None else {}
        for copy in state.get("library_copies") or []:
            if (isinstance(copy, dict) and copy.get("stage") == "ready"
                    and isinstance(copy.get("queue_id"), str) and copy["queue_id"] in live_ids):
                receipts.setdefault(copy["queue_id"], {
                    "stage": "ready", "size": copy.get("size"),
                    "received": copy.get("received"), "source": copy.get("origin"),
                })
        for item in merged:
            if item["id"] in receipts:
                item["transfer_receipt"] = receipts[item["id"]]
        state["room"] = self.server.room.snapshot(participant_id)
        state["room"]["can_rename"] = host
        capabilities = self.server.participant_capabilities(participant_id, host=host)
        state["room"]["can_manage_receivers"] = "room:write" in capabilities
        # Role only (#708): which people are the host computer's own browser, never an address.
        host_ids = self.server.host_participant_ids()
        for person in state["room"].get("participants", []):
            person["host"] = person.get("id") in host_ids
        feed = getattr(self.server, "activity_feed", None)
        if feed is None:
            feed = self.server.activity_feed = activity_feed.ActivityFeed()
        feed.observe({"title": state.get("title"), "state": state.get("state"),
                      "recovery": state.get("recovery"), "transfers": state["room_transfers"]})
        state["activity"] = feed.snapshot()[-25:]
        jobs = self.server.link_jobs
        state["link_capabilities"] = jobs.capabilities() if jobs is not None else {"youtube": False, "magnet": False}
        native = getattr(self.server, "youtube_queue_enabled", None)
        state["youtube_playback_available"] = bool("link:acquire" in capabilities and callable(native) and native())
        discovery = jobs if jobs is not None else getattr(self.server, "link_readiness_provider", None)
        state["link_search_available"] = (discovery.search_available() if discovery is not None
                                          and callable(getattr(discovery, "search_available", None))
                                          else bool(state["link_capabilities"].get("youtube")))
        state["magnet_search_available"] = bool(discovery is not None
            and callable(getattr(discovery, "magnet_search_available", None)) and discovery.magnet_search_available())
        import find_extras
        state["find_auto_search"] = find_extras.switch_on("auto_search")  # Find after a pause in typing (#10772)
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
            # Only an owner's own launcher can work where none is bundled.
            state["link_worker_unsupported"] = "" if provider.launcher else link_provision.unsupported_platform()
            # The Windows package's launcher is for YouTube only.
            state["link_magnet_unsupported"] = ("" if provider.launcher and provider.launcher != link_provision.packaged_launcher()
                                                else link_provision.magnets_unsupported())
            # What Ubuntu's AppArmor setting rules out: "", "downloads" or "all".
            state["link_worker_blocked"] = link_ubuntu_limit.namespace_block()
            # "", "preparing", "ready" or "failed": only the word, the reason is for the host's Settings.
            import link_auto  # first use: not at daemon import (import budget)
            state["link_magnet_setup"] = link_auto.status()["state"]
        if host:
            deferred = getattr(self.server, "link_deferred_kinds", ())
            state["link_deferred_kinds"] = [kind for kind in ("youtube", "magnet") if kind in deferred]
        state["link_jobs"] = portal_queue_http.acquisition_rows(
            jobs, self.server._session_key(self._cookie_token() or ""), capabilities, host=host)
        activity = getattr(self.server, "mesh_acquisition_activity", None)
        state["mesh_link_activity"] = (activity.snapshot() if activity is not None else
                                       {"available": False, "nodes": [], "omitted_jobs": 0})
        directory = self.server.peer_directory
        state["screens"] = self.server.screens.snapshot()
        state["peers"] = directory.snapshot() if directory is not None else []
        state["peer_discovery_available"] = directory is not None
        return {"ok": True, "state": state, "build": page_build(),
                "client_schema": CLIENT_SCHEMA, "pane_builds": portal_pane_builds.pane_builds(),
                "stream_epoch": self.server.room_events.epoch}

    def _peeked_state(self) -> dict | None:
        peeked = self.server.status_peek() if self.server.status_peek is not None else None
        return peeked[1] if peeked is not None else None

    def _status_version(self) -> int | None:
        peeked = self.server.status_peek() if self.server.status_peek is not None else None
        return peeked[0] if peeked is not None else None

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
            "title", "state", "receiver", "duration", "volume", "muted", "can_seek", "active", "busy",
            "duration_provisional", "starting",
            "session_id", "revision", "queue_revision", "queue_total", "music_autogain",
            "preview_id", "can_preview", "cover_id", "cover_title", "cover_year",
            "can_delay_subtitles", "can_toggle_subtitles", "subtitle_info",
            "length_label", "media_size", "media_details", "media_kind", "rich_metadata", "industry_links",
            "preparing", "cast_feedback", "cast_recovery", "cast_takeover", "library_copies",
            "can_stop", "can_play_pause", "audio_tracks", "selected_audio_track",
            "can_select_audio_track", "subtitle_tracks", "selected_subtitle_track",
            "can_select_subtitle_track", "picture", "picture_bounds",
            "can_adjust_picture", "accent", "audio_revision"))
        # Rate and another app's transport (paused, buffering, seekable...) are
        # transport changes too; only the moving playhead itself is left out.
        rate = state.get("rate")
        external = state.get("external")
        fields += (state.get("external_app_presence"),)
        if getattr(self, "_stream_is_host", False):  # guests are never woken by these (#8567)
            fields += ([{k: v for k, v in row.items() if k != "observed_age_ms"}
                        for row in state.get("external_devices") or ()],)
        fields += (round(rate, 2) if isinstance(rate, (int, float)) else rate,
                   {k: v for k, v in external.items() if k != "position"}
                   if isinstance(external, dict) else external)
        # Meters appearing, going or naming another analysed source (never the frames).
        levels = state.get("levels")
        fence = levels.get("fence") if isinstance(levels, dict) else None
        fields += (isinstance(levels, dict), state.get("levels_note"),
                   (fence.get("source"), fence.get("generation")) if isinstance(fence, dict) else None)
        rec = state.get("recovery")
        recovery = (rec.get("stage"), rec.get("detail")) if isinstance(rec, dict) else None
        jobs = self.server.link_jobs
        activity = getattr(self.server, "mesh_acquisition_activity", None)
        screens = getattr(self.server, "screens", None)
        # Screens joining, leaving or changing state must reach open pages; the
        # moving playhead is ignored like the room's own.
        screen_rows = tuple(tuple((k, v) for k, v in row.items() if k != "position")
                            for row in screens.snapshot()) if screens is not None else ()
        # PeerDirectory snapshots are part of /api/status and /api/events too.
        # Include their bounded public records so joins, endpoint/capability
        # changes and departures wake SSE without waiting for the resend timer.
        directory = getattr(self.server, "peer_directory", None)
        peer_rows = tuple(
            tuple((name, tuple(value) if isinstance(value, list) else value)
                  for name, value in sorted(row.items()))
            for row in (directory.snapshot() if directory is not None else ())
            if isinstance(row, dict))
        if getattr(self, "_stream_is_host", False):
            fields += (jobs is not None, tuple(sorted(getattr(self.server, "link_deferred_kinds", ()))))
        return (fields, recovery, items, self.server.room.seq, jobs.revision() if jobs is not None else 0,
                activity.revision() if activity is not None else 0, transfers, screen_rows,
                directory is not None, peer_rows)

    def _events(self) -> None:
        """GET /api/events: server-sent room state, one event per change (#316 slice 1)."""
        if not self._authorized("/api/events", "GET"):
            return
        session_token = self._cookie_token()
        participant_id = self.server.session_participant(session_token)
        if participant_id is None:
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA,
                               pane_builds=portal_pane_builds.pane_builds())
        if not self.server.acquire_event_stream(participant_id):
            return self._send(429, {"ok": False, "error": "Too many room streams are open. Close one and retry.",
                                    "code": "room.rate_limited"}, extra_headers={"Retry-After": "5"})
        # The admitted slot is returned exactly once, on every exit below.
        try:
            return self._serve_events(session_token, participant_id)
        finally:
            self.server.release_event_stream(participant_id)

    def _client_gone(self) -> bool:
        """Has the event-stream client closed its end? A stream sends nothing after its request.

        Without this a vanished phone holds its slot until the next ping write fails
        (EVENT_PING_SECONDS), and its immediate reconnect is refused with 429.
        Over HTTPS only a goodbye can arrive, and peeking raises ValueError then: gone too.
        """
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _serve_events(self, session_token: str | None, participant_id: str) -> None:
        # Capture the wake cursor BEFORE building the first payload. A newer
        # publication during enrichment must wake the stream after first paint,
        # not be mistaken for a revision already delivered to the browser.
        version = self._status_version()
        try:
            is_host = self._stream_is_host = self.server.session_is_host(session_token)
            key = self._event_key()
            first = self._room_payload(participant_id, host=is_host)
        except PortalRequestError as exc:
            return self._error(exc.status, exc.message)
        # Last-Event-ID is an untrusted hint; authentication has already passed.
        # Replay is scoped to the participant, then a full current snapshot
        # reconciles any changes made during the disconnected interval.
        replay, resync = self.server.room_events.replay(
            participant_id, self.headers.get("Last-Event-ID"))
        self.send_response(200)
        self._is_stream = True
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        clock, server = self.server.clock, self.server
        last_write = last_state = clock()
        payload = first
        wait = getattr(server, "status_wait", None)
        motion = envelope = None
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
                    motion = _playhead_motion(payload.get("state"), last_state)
                    envelope = _meter_envelope_deadline(payload.get("state"), last_state)
                    payload = None
                if wait is not None and version is not None:
                    # A new published revision wakes this stream at once (#4000).
                    wait(version, EVENT_POLL_SECONDS)
                    if server.stopping.is_set():
                        return self._say_restarting()
                elif server.stopping.wait(EVENT_POLL_SECONDS):
                    return self._say_restarting()
                if server.session_participant(self._cookie_token()) is None or self._client_gone():
                    return
                now = clock()
                seen, version = version, self._status_version()
                current = self._event_key()
                moved = seen != version and _playhead_jumped(motion, self._peeked_state(), now)
                ending = envelope is not None and now >= envelope
                if current != key or moved or ending or now - last_state >= EVENT_RESEND_SECONDS:
                    # Coalesce bursts: never more than one state frame per
                    # EVENT_MIN_FRAME_SECONDS; the frame then carries the latest state.
                    gap = EVENT_MIN_FRAME_SECONDS - (now - last_state)
                    if gap > 0:
                        if server.stopping.wait(gap):
                            return self._say_restarting()
                        version = self._status_version()
                        current = self._event_key()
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

    def _say_restarting(self) -> None:
        """Last words of a room stream when an update restarts the service (#8352).

        The page polls the update state every 5 s and the service is gone within one, so
        without this it cannot tell an update from a fault. A plain stop says nothing."""
        runner = self.server.update_runner
        if runner is not None and runner.snapshot().get("state") == "restarting":
            self.wfile.write(b'event: restarting\ndata: {"state":"restarting"}\n\n')
            self.wfile.flush()

    def _search_stream(self) -> None:
        """Server-sent events: cached results at once, late origins as they answer."""
        if not self._authorized("/api/search/stream", "GET"):
            return
        # EventSource cannot read an error body, so "off" travels as an event.
        stream = getattr(self.server, "library_search_stream", None) or (lambda *_: iter((("off", {}),)))
        text = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0]
        if not text.strip():
            return self._error(400, "Type something to search.")
        if self._throttle("read"):
            return
        participant = self.server.session_participant(self._cookie_token())
        if participant is None or not self.server.acquire_search_stream(participant):
            return self._send(429, {"ok": False, "error": "Too many searches are running. Try again shortly.",
                                    "code": "room.rate_limited"}, extra_headers={"Retry-After": "2"})
        try:
            self._serve_search_stream(stream, text)
        finally:
            self.server.release_search_stream(participant)

    def _serve_search_stream(self, stream: Callable, text: str) -> None:
        self.send_response(200)
        self._is_stream = True
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        events = stream(text, 50)
        try:
            for event, payload in events:
                self.wfile.write(f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode("utf-8"))
                self.wfile.flush()
                if self.server.stopping.is_set():
                    break
        except (OSError, ValueError):
            pass
        finally:
            close = getattr(events, "close", None)
            if close is not None:
                close()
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

    def _body(self, *, allow_queue_batch: bool = False, max_bytes: int | None = None) -> dict:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or "0")
        except ValueError as exc:
            raise PortalRequestError(400, "Request could not be read. Retry the action.") from exc
        if length < 0:
            raise PortalRequestError(400, "Request could not be read. Retry the action.")
        if length > (max_bytes or (16_384 if allow_queue_batch else MAX_BODY)):
            raise PortalRequestError(413, "Request is too large")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8") if length else "{}")
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise PortalRequestError(400, "Request must be JSON") from exc
        if not isinstance(value, dict):
            raise PortalRequestError(400, "Request must be a JSON object")
        if length > MAX_BODY and not max_bytes and not (
                allow_queue_batch and value.get("action") in ("queue_move", "queue_remove")
                and "ids" in value):
            raise PortalRequestError(413, "Request is too large")
        return value

    def _secure(self) -> bool:
        """Whether this request came over HTTPS."""
        secure = getattr(getattr(self, "server", None), "secure", None)
        return secure is not None and secure.carries(self.connection)

    def _cookie_name(self) -> str:
        if not self._secure():
            return "sc_portal_session"
        import portal_https
        return portal_https.COOKIE

    def _cookie_token(self) -> str | None:
        wanted = self._cookie_name()
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == wanted:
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
            return _secret_equal(supplied, expected)
        return True

    def _discard_denied_body(self) -> None:
        """Drain only a small fixed-length body before closing a denied request.

        Unread TCP payload can reset the connection on Windows and lose the
        403. Never parse or dispatch it; bound both bytes and total wait.
        """
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            return
        try:
            remaining = int(lengths[0])
        except ValueError:
            return
        if not 0 < remaining <= MAX_BODY:
            return
        deadline = time.monotonic() + 0.25
        previous = self.connection.gettimeout()
        try:
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    break
                self.connection.settimeout(budget)
                data = self.rfile.read1(remaining)
                if not data:
                    break
                remaining -= len(data)
        except OSError:
            return  # incomplete/misbehaving clients still get a denial if writable
        finally:
            self.connection.settimeout(previous)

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
                self._discard_denied_body()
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
            self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA,
                        pane_builds=portal_pane_builds.pane_builds())

    def _throttle(self, route_class: str, *, body_read: bool = False) -> bool:
        """Bound authenticated traffic; internal desktop callbacks bypass HTTP."""
        participant = self.server.session_participant(self._cookie_token())
        if participant is None:
            self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            return True
        delay = self.server.request_limiter.retry_after(participant, route_class)
        if delay <= 0:
            return False
        # The rate gate precedes body parsing. A small unread POST body can
        # reset TCP on Windows and discard the 429, just as for denied 403s.
        # Reuse the bounded drain; large/chunked bodies are never consumed.
        # BODY_THROTTLED routes parse first to pick the bucket (#9022).
        if self.command in {"POST", "PUT", "DELETE"} and not body_read:
            self._discard_denied_body()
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
        if schema == str(CLIENT_SCHEMA) and (
                _same_page_build(build, page_build()) or (build and self._limited_may_search())):
            return True
        return self._reload_required()

    def _limited_may_search(self) -> bool:
        """An older page that came back after an update may search, and sign in no one (#10860)."""
        if not self.server.session_is_limited(self._cookie_token()):
            return False
        from portal_sign_ins import LIMITED_ROUTES
        return self._path() != "/api/login" and self._path() in LIMITED_ROUTES

    def _limited_refused(self) -> bool:
        """The one check before every changing route: a limited session may search, sign in and play the quiz."""
        if not self.server.session_is_limited(self._cookie_token()):
            return False
        from portal_sign_ins import LIMITED_ROUTES
        if self._path() in LIMITED_ROUTES:
            return False
        if self._path().startswith("/superquiz/") and self.command == "POST":
            import portal_superquiz_http
            if portal_superquiz_http.is_post(self._path()):
                return False        # the quiz needs no room session and uses none
        self._discard_denied_body()
        self._reload_required()
        return True

    def _page_is_current(self) -> bool:
        """Whether the page that asks says it is the one this host serves."""
        return (self.headers.get("X-SmoothCast-Client-Schema") == str(CLIENT_SCHEMA)
                and _same_page_build(self.headers.get("X-SmoothCast-Client-Build"), page_build()))

    def _session_cookie(self, token: str, seconds: int = SESSION_SECONDS) -> str:
        return (f"{self._cookie_name()}={token}; Path=/; HttpOnly; SameSite=Strict; "
                f"Max-Age={seconds}" + ("; Secure" if self._secure() else ""))

    def _reload_required(self) -> bool:
        self._error(
            409, "SmoothCast was updated. Reload this page to continue.",
            code="client_reload_required",
            build=page_build(), client_schema=CLIENT_SCHEMA, pane_builds=portal_pane_builds.pane_builds(),
        )
        return False

    def _public_page(self) -> None:
        page = _page(room_name=self.server.room.name, pin_required=self.server.pin_required,
                     host_client=self.server.is_host_client(self.client_address[0]))
        import portal_page_lean  # with the page, not at daemon import (import budget)
        page, how = portal_page_lean.as_sent(page, getattr(self, "headers", {}).get("Accept-Encoding", ""))
        return self._send(200, page, content_type="text/html; charset=utf-8", extra_headers=how)

    def _public_config(self) -> None:
        payload = {"pin_required": self.server.pin_required,
                   "name": self.server.hostname_label,
                   "build": page_build(), "client_schema": CLIENT_SCHEMA,
                   "pane_builds": portal_pane_builds.pane_builds()}
        token = self.headers.get("X-SmoothCast-Launch-Tab", "")
        if token and self.server.is_host_client(self.client_address[0]):
            from browser_single_open import heartbeat
            request = heartbeat(token)
            if request is not None:
                payload["launch_refresh"] = request
        return self._send(200, payload)

    _PUBLIC_GET = {
        "page": _public_page,
        "nodes_page": lambda self: self._nodes_page(),
        "donate_page": lambda self: self._send(200, donate.holding_page(), content_type="text/html; charset=utf-8",
                                              csp=donate.PAGE_CSP),
        "openapi": lambda self: self._send(200, api_spec.spec()),
        "silence": lambda self: self._send(200, SILENT_WAV, content_type="audio/wav"),
        "config": _public_config,
    }

    def _get_session(self) -> None:
        token, cookie, client = self._cookie_token(), None, self.client_address[0]
        kept = self.server.sign_ins
        if kept is not None:
            kept.wake(self.server, token, client)
        resumed = self.server.resume_session(token)

        def signed_out() -> None:
            # The stream epoch is new per server run, so a tab can tell a restart from an expiry (#2279).
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA,
                               pane_builds=portal_pane_builds.pane_builds(),  # first answer after a restart (#8352)
                               stream_epoch=self.server.room_events.epoch,
                               revoked=self.server.was_revoked(token),
                               renewed=kept is not None and kept.was_replaced(self.server, token))
        if resumed is None:
            return signed_out()
        if self._throttle("read"):
            return
        if kept is not None and self.server.session_is_limited(token) and self._page_is_current():
            fresh = kept.exchange(self.server, token, client)
            resumed = self.server.resume_session(fresh)
            if fresh is None or resumed is None:
                return signed_out()     # another tab was given the new cookie while this one asked
            token = fresh
            cookie = self._session_cookie(token, self.server.session_seconds_left(token))
        csrf, participant = resumed
        return self._send(200, {
            "ok": True, "csrf": csrf, "limited": self.server.session_is_limited(token),
            "participant": participant.public(self.server.clock()),
            "room": {"name": self.server.room.name,
                     "can_rename": self.server.session_is_host(token)},
            "local_host": self.server.is_host_client(client),
            "build": page_build(), "client_schema": CLIENT_SCHEMA,
            "pane_builds": portal_pane_builds.pane_builds(),
            "stream_epoch": self.server.room_events.epoch,
        }, cookie=cookie)

    def _get_status(self) -> None:
        if not self._authorized("/api/status", "GET"):
            return
        if self._throttle("read"):
            return
        session_token = self._cookie_token()
        participant_id = self.server.session_participant(session_token)
        if participant_id is None:
            return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA,
                               pane_builds=portal_pane_builds.pane_builds())
        self.server.note_page()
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
        if self.server.secure is not None or self.server.secure_problem:
            import portal_https
            result = {**result, "https": portal_https.state(self.server)}
        return self._send(200, {"ok": True, "settings": result})

    def _get_shared_settings(self) -> None:
        """Guest-readable shared media settings; admin keys stay on the host route (#7615)."""
        if not self._authorized("/api/settings/shared", "GET") or self._throttle("read"):
            return
        try:
            result = self.server.dispatch("settings_shared_read", {
                "_portal_auth_key": self.server._session_key(self._cookie_token() or ""),
            })
        except PortalRequestError as exc:
            return self._exception_error(exc)
        if not isinstance(result, dict):
            return self._error(503, "Shared settings are unavailable")
        return self._send(200, {"ok": True, "settings": result})

    def _get_magnet_settings(self) -> None:
        import magnet_sources
        if not self._authorized("/api/settings/magnets", "GET") or self._throttle("read"):
            return
        refresh = getattr(getattr(self.server, "link_readiness_provider", None), "refresh_daily", None)
        if callable(refresh):
            refresh()
        return self._send(200, {"ok": True, **magnet_sources.settings_snapshot()})

    def _get_find_links(self) -> None:
        import magnet_sources
        if not self._authorized("/api/find/links", "GET") or self._throttle("read"):
            return
        return self._send(200, {"ok": True, **magnet_sources.shared_snapshot()})

    def _get_tmdb_settings(self) -> None:
        if not self._authorized("/api/settings/tmdb", "GET") or self._throttle("read"):
            return
        return portal_find_watch.read_key(self)

    def _post_state_import(self, body: dict) -> None:
        """Host-only watched-state import; dry run unless ``apply`` is true (#2094, #435)."""
        import base64
        import binascii
        import importers
        source, data, apply_changes = body.get("source"), body.get("data"), body.get("apply", False)
        if (source not in importers.PARSERS or not isinstance(data, str)
                or type(apply_changes) is not bool):
            return self._error(400, "Choose a source and attach its export file")
        try:
            payload = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return self._error(400, "The export file could not be read")
        try:
            result = importers.run_upload(source, payload, apply_changes=apply_changes)
        except importers.ImportError_ as exc:
            return self._error(400, str(exc))
        except OSError:
            return self._error(503, "Import is unavailable")
        return self._send(200, {"ok": True, **result})

    def _get_export(self) -> None:
        """Host-only plain-file export (#2094, #435); same secret scrubbing as the CLI."""
        if not self._authorized("/api/export", "GET") or self._throttle("read"):
            return
        try:
            files = exporters.local_bundle()
        except (exporters.ExportError, OSError):
            return self._error(503, "Your data could not be read for export. Try again.", code="internal.unexpected")
        return self._send(200, {"ok": True, "files": files})

    _ROUTED_GET = {
        "share_download": lambda self, path: portal_share_http.route(self, "GET", path),
        "link_jobs_watch": lambda self, path: self._watch_link(path),
        "youtube_queue_image": lambda self, path: self._youtube_queue_image(path),
        "external_candidate_art": lambda self, path: portal_external_identify.get_art(self, path),
        "share_pull_status": lambda self, path: portal_share_http.pull_status(self, path),
        "export_bundle": lambda self, path: self._get_export(),
        "libraries": lambda self, path: portal_library_http.libraries(self),
        "search_stream": lambda self, path: self._search_stream(),
        "search": lambda self, path: self._search(),
        "mesh_library": lambda self, path: portal_library_http.mesh_library(self, path),
        "mesh_file": lambda self, path: portal_library_http.mesh_file(self, path, head=False),
        "session": lambda self, path: self._get_session(),
        "settings": lambda self, path: self._get_host_settings(),
        "settings_shared": lambda self, path: self._get_shared_settings(),
        "magnet_settings": lambda self, path: self._get_magnet_settings(),
        "tmdb_settings": lambda self, path: self._get_tmdb_settings(),
        "find_links": lambda self, path: self._get_find_links(),
        "status": lambda self, path: self._get_status(),
        "pool": lambda self, path: self._pool_read(path),
        "network": lambda self, path: self._pool_read(path),
        "survey": lambda self, path: self._survey_read(path),
        "flows": lambda self, path: self._flows_read(path),
    }

    def _youtube_queue_image(self, path: str) -> None:
        """Serve prepared image bytes only, never accept a remote URL from a client."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        try:
            fields = parse_qs(urlsplit(self.path).query, max_num_fields=4)
        except ValueError:
            return self._error(400, "Invalid queue artwork identity.")
        ids, tokens = fields.get("id", []), fields.get("v", [])
        if (len(ids) != 1 or len(tokens) != 1 or not re.fullmatch(r"[0-9a-f]{12}", ids[0])
                or not re.fullmatch(r"[0-9a-f]{16}", tokens[0])):
            return self._error(400, "Invalid queue artwork identity.")
        lookup = getattr(self.server, "youtube_queue_image", None)
        art = lookup(ids[0], tokens[0]) if callable(lookup) else None
        if art is None:
            return self._error(404, "Queue artwork is no longer available.")
        return self._send(200, art.data, content_type=art.mime)

    def _watch_link(self, path: str) -> None:
        """Navigate only to a canonical YouTube watch page after an explicit click."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        owner = self.server._session_key(self._cookie_token() or "")
        import link_acquisition
        try:
            fields = parse_qs(urlsplit(self.path).query, max_num_fields=4, keep_blank_values=True)
            ids, queued = fields.get("id", []), fields.get("queue_id", [])
            reveal = "format" in fields
            if reveal and (set(fields) != {"queue_id", "format"} or fields["format"] != ["url"]
                           or len(queued) != 1 or not re.fullmatch(r"[0-9a-f]{12}", queued[0])):
                return self._error(400, "Invalid queue link request.")
            if queued and not ids and len(queued) == 1 and re.fullmatch(r"[0-9a-f]{12}", queued[0]):
                url = self.server.dispatch("youtube_watch", {"id": queued[0], "_portal_auth_key": owner})
            else:
                if queued or len(ids) != 1 or not link_acquisition.JOB_ID.fullmatch(ids[0]):
                    return self._error(400, "Invalid download identifier.")
                jobs = self.server.link_jobs
                if jobs is None:
                    return self._error(404, "That YouTube playback link is no longer available.")
                url = jobs.watch_url(owner, ids[0])
            source = link_acquisition.parse_link(url)
            if source.kind != "youtube":
                return self._error(404, "That YouTube playback link is no longer available.")
        except link_acquisition.LinkError as exc:
            return self._error(exc.status, exc.message)
        except PortalRequestError as exc:
            return self._exception_error(exc)
        except ValueError:
            return self._error(400, "Invalid download identifier.")
        if reveal:
            return self._send(200, {"url": source.url})
        return self._send(303, b"", extra_headers={"Location": source.url})

    def _queue_native_youtube(self, body: dict) -> None:
        import link_acquisition
        native = getattr(self.server, "youtube_queue_enabled", None)
        if not callable(native) or not native():
            return self._error(409, "Select a compatible Cast TV and enable YouTube in room settings.")
        request = body.get("request_id")
        if not isinstance(request, str) or not link_acquisition.REQUEST_ID.fullmatch(request):
            return self._error(400, "Submission identifier is invalid.")
        if ("url" in body) == ("id" in body):
            return self._error(400, "Choose one YouTube link or failed download.")
        owner = self.server._session_key(self._cookie_token() or "")
        jobs, ident = self.server.link_jobs, body.get("id")
        try:
            if "id" in body:
                if jobs is None:
                    return self._error(404, "That failed download is no longer available.")
                url = jobs.watch_url(owner, ident)
            else:
                url = body.get("url")
            message = self.server.dispatch("queue_youtube", {
                "url": url, "title": body.get("title"), "_portal_auth_key": owner})
        except link_acquisition.LinkError as exc:
            return self._error(exc.status, exc.message)
        except PortalRequestError as exc:
            return self._exception_error(exc)
        if ident is not None and jobs is not None:
            # Only retire the failed receipt after the queue owner confirms durability.
            try:
                jobs.remove_failed(owner, ident, host=self.server.session_key_is_host(owner))
            except link_acquisition.LinkError:
                message += " The old failed download receipt may remain."
        return self._send(200, {"ok": True, "message": message})

    def _survey_read(self, path: str) -> None:
        """Passive site survey, redacted by role (#710)."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        import portal_survey  # first use: keep it off the start-up import path
        portal_survey.get(self, path)

    def _flows_read(self, path: str) -> None:
        """Host-only recent media-flow summary (#8096)."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        portal_flows.get(self, path)

    def _pool_read(self, path: str) -> None:
        """Media pool and network facts for paired room members (#2093)."""
        if not self._authorized(path, "GET") or self._throttle("read"):
            return
        portal_pool.get(self, path)

    def do_GET(self) -> None:  # noqa: N802
        import portal_browser_ranges
        path = self._path()
        # The companion extension has its own origin rule; see portal_sender_http.
        if portal_sender_http.route(self, "GET", path):
            return
        if not self._safe_origin(required=False):
            return self._error(400, "Invalid host")
        if path.startswith("/superquiz"):  # easter egg (#9442): self-contained, no session
            import portal_superquiz_http
            if portal_superquiz_http.route(self, "GET", path):
                return
        public = portal_routing.match("GET", path)
        if public is not None and not public.auth and not public.prefix:
            handler = self._PUBLIC_GET.get(public.handler)
            if handler is not None:
                return handler(self)
        if portal_pwa.route(self, "GET", path):
            return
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
                owner = self._cookie_token() or ""
                result = self.server.uploads.status(owner, upload_id)
                self.server.include_upload_index(owner, upload_id, result)
                return self._send(200, {"ok": True, **result})
            except portal_uploads.UploadError as exc:
                return self._exception_error(exc)
        return self._error(404, "Not found")

    def _room_rename_reply(self, token, participant_id, name):
        """Run the rename and return the reply to send; never sends while the save lock is held."""
        try:
            renamed = self.server.dispatch("room_rename", {
                "name": name, "_portal_auth_key": self.server._session_key(token or ""),
            })
            if isinstance(renamed, dict):
                saved_name = renamed.get("name")
                confirm = self.server.confirm_room_name
                if confirm is not None:
                    # Wait here on the HTTP worker, never on the owner loop.
                    if not isinstance(saved_name, str) or not confirm(saved_name):
                        return lambda: self._error(503, "Room name save not confirmed. Retry before restarting.")
                    # A concurrently superseded rename is not a success.
                    if not self.server.session_is_host(token):
                        return lambda: self._error(401, "Session expired")
                self.server.room.set_name(saved_name)
        except (PortalRequestError, portal_room.RoomError) as exc:
            return lambda exc=exc: self._exception_error(exc)
        except OSError:
            return lambda: self._error(500, "Could not save the room name")
        room = self.server.room.snapshot(participant_id)
        room["can_rename"] = True
        return lambda: self._send(200, {"ok": True, "room": room})

    def do_POST(self) -> None:  # noqa: N802
        import magnet_sources
        # The companion extension has its own origin rule; see portal_sender_http.
        import upload_probe
        import find_lookup
        import torrent_intake
        if self._limited_refused() or portal_sender_http.route(self, "POST", self._path()):
            return
        if not self._safe_origin(required=True):
            return self._error(403, guest_messages.WRONG_ORIGIN)
        path = self._path()
        if path.startswith("/superquiz/"):  # easter egg (#9442): same-origin JSON only, no session
            import portal_superquiz_http
            if portal_superquiz_http.route(self, "POST", path):
                return
        route = portal_routing.match("POST", path)
        if route is None:
            return self._error(404, "Not found")
        handler_name = route.handler
        if handler_name == "preview":
            portal_preview.route(self, "POST", path)
            return
        if handler_name == "cover":
            portal_cover.route(self, "POST", path)
            return
        if (handler_name in {"login", "action", "profile", "room_rename", "room_access", "survey_prefs", "host_receivers", "transcript", "subtitle_open", "settings_update", "state_import",
                             "link_jobs", "link_jobs_cancel", "link_jobs_retry", "link_jobs_remove", "link_jobs_playback", "link_jobs_inspect", "magnet_settings_update", "find_watch", "find_playlist", "tmdb_settings_update",
                             "search_youtube", "search_magnets", "search_magnets_stream"}
                or path.startswith("/api/uploads")) and not self._client_compatible():
            return
        # The route declaration is the policy source for local POST handlers.
        # Delegated modules retain their own guard until they accept this boundary. /api/update
        # re-checks itself but is authorized here too, so a request without the session's CSRF
        # token is refused (403) before it can spend the host's mutation budget (#3148).
        delegated_guards = {"screen_create", "screen_command"}
        if route.auth and handler_name not in delegated_guards:
            if not self._authorized(path, "POST", csrf=route.csrf):
                return
        if route.throttle and handler_name not in portal_routing.BODY_THROTTLED and self._throttle(route.throttle):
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
        if handler_name == "subtitle_open":
            import subtitle_open  # larger body than the generic parse allows
            return subtitle_open.respond(self)
        if handler_name == "share_create":
            try:
                return portal_share_http.create(self, self._body())
            except PortalRequestError as exc:
                return self._exception_error(exc)
        if handler_name == "share_pull":
            try:
                return portal_share_http.pull_start(self, self._body())
            except PortalRequestError as exc:
                return self._exception_error(exc)
        if handler_name == "share_pull_pause":
            return portal_share_http.pull_pause(self, path)
        if handler_name == "upload_probe":
            try:
                body = self._body()
                token = self._cookie_token() or ""
                participant = self.server.session_participant(token)
                caps = self.server.participant_capabilities(
                    participant, host=self.server.session_is_host(token)) if participant else set()
                answer = upload_probe.for_server(self.server).probe(
                    token, body.get("key"), body.get("size"), can_read_library="media:read" in caps)
                return self._send(200, {"ok": True, **answer})
            except upload_probe.ProbeError as exc:
                return self._error(400, str(exc))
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
                storage_only = body.get("storage_only", False)
                digest = body.get("expected_sha256")
                if (type(storage_only) is not bool
                        or (not storage_only and "expected_sha256" in body)
                        or (storage_only and (any(field in body for field in
                            ("queue", "cast_target", "fingerprint"))
                            or not isinstance(digest, str)
                            or not re.fullmatch(r"[0-9a-f]{64}", digest)))):
                    raise PortalRequestError(400, "Invalid storage-only upload intent or checksum")
                if storage_only and not self.server.session_key_active(self.server._session_key(token)):
                    return self._error(403, guest_messages.ACCESS_REMOVED)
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
                if not storage_only:
                    existing = portal_upload_reuse.reuse_existing(
                        self.server, token, body, queue_only=queue_only,
                        cast_target=cast_target if not queue_only else None,
                        client=self.client_address[0])
                    if existing is not None:
                        return self._send(200, {"ok": True, **existing})
                bi, bt = body.get("batch_index"), body.get("batch_total")
                batch = (bi, bt) if type(bi) is int and type(bt) is int else None
                created = self.server.uploads.create(
                    token, body.get("name"), body.get("size"),
                    self.client_address[0], queue_only=queue_only, cast_target=cast_target if not queue_only else None,
                    batch=batch, supersede_pending=bool(cast_target and not queue_only),
                    storage_only=storage_only, expected_sha256=digest,
                    mp4_boxes=body.get("mp4_boxes"), guest_upload=not self.server.session_is_host(token))
                key = self.server._session_key(token)
                if not self.server.session_key_active(key):
                    self.server.uploads.revoke_owner_keys({key})
                    return self._error(403, guest_messages.ACCESS_REMOVED)
                if created.get("reused") or created.get("resumed"):
                    return self._send(200, {"ok": True, **created})
                with command_trace.scope("portal", "upload_create"):
                    command_trace.stage(
                        "upload_lane_busy" if created.get("queue_reason") == "cast_lane_busy"
                        else "upload_queue_requested" if created.get("queue_only")
                        else "upload_cast_lane")
                portal_pool.note_started(self.server, created.get("id"), token, storage_only=storage_only)
                # #4000 ruling 3: the browser's media-header length, until the host's probe confirms it.
                cast_first_paint.remember_upload(self.server, created.get("id"), body.get("duration"))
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
                storage_only = body.get("storage_only", False)
                if (type(storage_only) is not bool
                        or (storage_only and any(field in body for field in
                            ("queue", "cast_target", "fingerprint", "expected_sha256")))):
                    raise PortalRequestError(400, "Invalid storage-only completion intent")
                if storage_only:
                    token = self._cookie_token() or ""
                    key = self.server._session_key(token)
                    if not self.server.session_key_active(key):
                        return self._error(403, guest_messages.ACCESS_REMOVED)
                    media_path, _, dispatch = self.server.uploads.finalize(
                        token, upload_id, storage_only=True)
                    if dispatch:
                        raise PortalRequestError(503, "Storage-only upload cannot dispatch")
                    if not self.server.session_key_active(key):
                        self.server.uploads.revoke_owner_keys({key})
                        return self._error(403, guest_messages.ACCESS_REMOVED)
                    receipt = self.server.uploads.status(token, upload_id)
                    if (receipt.get("storage_only") is not True
                            or receipt.get("complete") is not True
                            or receipt.get("receipt_saved") is not True
                            or receipt.get("dispatch_state") != "stored"):
                        raise PortalRequestError(503, "Storage receipt is not committed")
                    portal_pool.note_finished(self.server, upload_id, complete=True)
                    upload_probe.for_server(self.server).warm(media_path)
                    return self._send(202, {"ok": True, "storage_only": True,
                                            "receipt_saved": True, "dispatch_state": "stored",
                                            "message": "Media stored and verified."})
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
                            "duration": cast_first_paint.upload_seconds(self.server, upload_id),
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
                upload_probe.for_server(self.server).warm(media_path)
                mesh_upload_cache.offer(
                    self.server, media_path,
                    on_outcome=lambda outcome, _s=self.server, _u=upload_id:
                    mesh_upload_cache.note_outcome(_s, _u, outcome))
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
            body = self._body(allow_queue_batch=handler_name == "action",
                              max_bytes=(IMPORT_MAX_BODY if handler_name == "state_import" else
                                         magnet_sources.SETTINGS_MAX_BODY
                                         if handler_name == "magnet_settings_update" else
                                         torrent_intake.MAX_BODY
                                         if handler_name == "link_jobs_inspect" else
                                         portal_find_suggest.PLAYLIST_MAX_BODY
                                         if handler_name == "find_playlist" else None))
        except PortalRequestError as exc:
            if handler_name == "mix_projects" and self._throttle("mutation"):
                return
            return self._exception_error(exc)
        if handler_name == "mix_projects" and self._throttle(
                portal_routing.body_throttle(handler_name, body), body_read=True):
            return
        if handler_name in portal_external_identify.HANDLERS:
            return portal_external_identify.post(self, handler_name, body)
        if handler_name == "pool_action":
            return portal_pool.post(self, body)
        if handler_name == "launch_tab_release":
            from browser_single_open import release
            if self.server.is_host_client(self.client_address[0]):
                release(body.get("token"))
            return self._send(200, {"ok": True})
        if handler_name == "mix_projects":
            import portal_mix_projects
            def apply_project_choices(sections):
                token = self._cookie_token()
                return self.server.dispatch("settings_update", {
                    "settings": sections,
                    "_portal_auth_key": self.server._session_key(token or ""),
                })
            queue_state = portal_screens_http._cached_queue_state(self)
            queue = queue_state.get("queue") if queue_state is not None else None
            available = (None if queue is None else
                         [item["id"] for item in queue
                          if isinstance(item, dict) and isinstance(item.get("id"), str)
                          and item["id"]])
            queue_revision = (queue_state.get("queue_revision")
                              if queue_state is not None
                              and type(queue_state.get("queue_revision")) is int else None)
            code, answer = portal_mix_projects.handle(
                portal_mix_projects.shared_store(), body,
                host=self.server.session_is_host(self._cookie_token()),
                available=available,
                queue_revision=queue_revision,
                apply_choices=apply_project_choices)
            return self._send(code, answer)
        if handler_name == "login":
            pin = body.get("pin")
            if not isinstance(pin, str):
                pin = ""
            client = self.client_address[0]
            name = body.get("name", "Guest")
            if not isinstance(name, str):
                return self._error(400, "Your name must be text")
            token = previous_token = self._cookie_token()
            kept = self.server.sign_ins
            if kept is not None:
                kept.wake(self.server, token, client)
                # A guest's cookie on the host computer is left alone: signing in below may still fail.
                if self.server.session_is_limited(token) and (
                        self.server.session_was_host(token) or not self.server.is_host_client(client)):
                    token = kept.exchange(self.server, token, client) or token
            resumed = self.server.resume_session(token)
            try:
                # Explicit login on the recognised host may replace a guest
                # cookie, but it must pass the ordinary PIN check and mint a
                # fresh session. Never upgrade a guest's existing credential.
                local_reauth = (resumed is not None and self.server.is_host_client(client)
                                and not self.server.session_is_host(token))
                if resumed is not None and not local_reauth:
                    csrf, participant = resumed
                    assert token is not None
                else:
                    token, csrf, participant = self.server.login(client, pin, name)
                    # Rebind only expired-session checkpoints, not a live guest
                    # credential being replaced by local host authentication.
                    if resumed is None and previous_token and self.server.uploads is not None:
                        self.server.uploads.rebind_recovered_owner(previous_token, token)
            except (portal_room.RoomError, PortalRequestError) as exc:
                return self._exception_error(exc)
            cookie = self._session_cookie(token)
            return self._send(200, {
                "ok": True, "csrf": csrf,
                "participant": participant.public(self.server.clock()),
                "room": {**self.server.room.snapshot(participant.id),
                         "can_rename": self.server.session_is_host(token)},
                "build": page_build(), "client_schema": CLIENT_SCHEMA,
                "pane_builds": portal_pane_builds.pane_builds(),
                "stream_epoch": self.server.room_events.epoch,
                "local_host": self.server.session_is_host(token),
            }, cookie=cookie)
        if handler_name == "room_rename":
            name = body.get("name")
            if not isinstance(name, str) or len(name) > portal_room.MAX_NAME:
                return self._error(400, "Room name must be 40 characters or fewer")
            token = self._cookie_token()
            participant_id = self.server.session_participant(token)
            if participant_id is None:
                return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            # A slow disk receipt must not let concurrent HTTP renames
            # publish an earlier label over a newer one.
            if not self.server._room_rename_lock.acquire(blocking=False):
                return self._error(409, "Another room name save is in progress. Retry shortly.")
            # Decide under the lock, reply after releasing it: the client sees the
            # response the moment it is sent, and an immediate retry must not find
            # the lock still held by this handler (409).
            try:
                reply = self._room_rename_reply(token, participant_id, name)
            finally:
                self.server._room_rename_lock.release()
            return reply()
        if handler_name == "host_receivers":
            return portal_host_receivers.respond(self, body)
        if handler_name == "transcript":
            return portal_transcript.respond(self, body)
        if handler_name == "room_access":
            return portal_room_access.respond(self, body)
        if handler_name == "survey_prefs":
            import portal_survey  # first use: keep it off the start-up import path
            return portal_survey.post(self, body)
        if handler_name == "magnet_settings_update":
            if isinstance(body, dict) and set(body) == {"addon"}:   # one addon action, saved at once (#9462)
                import stremio_addons
                fetch = getattr(getattr(self.server, "link_readiness_provider", None), "addon_manifest", None)
                try:
                    if not callable(fetch):
                        raise OSError("Addons are unavailable on this computer.")
                    tested = stremio_addons.change(body["addon"], fetch)
                except ValueError as exc:   # includes a manifest that could not be fetched or read
                    return self._error(getattr(exc, "status", 400), str(exc))
                except OSError as exc:
                    return self._error(503, str(exc) or "Could not save the addon list.")
                return self._send(200, {"ok": True, **magnet_sources.settings_snapshot(),
                                        **({"addon_test": tested} if tested else {})})
            if isinstance(body, dict) and set(body) == {"indexer"}:   # one indexer action, saved at once (#10479)
                import prowlarr_local
                try:
                    tested = prowlarr_local.change(body["indexer"])
                except ValueError as exc:
                    return self._error(400, str(exc))
                except OSError as exc:
                    return self._error(503, str(exc))
                return self._send(200, {"ok": True, **magnet_sources.settings_snapshot(),
                                        **({"indexer_test": tested} if tested else {})})
            if isinstance(body, dict) and body == {"test_dht": True}:
                import tracker_probe
                return self._send(200, {"ok": True, "dht_test": tracker_probe.dht_check()})
            test = isinstance(body, dict) and body.get("test_trackers") is True
            try:
                saved = magnet_sources.save_settings(body)
            except ValueError as exc:
                return self._error(400, str(exc))
            except OSError:
                return self._error(503, "Could not save magnet settings.")
            started = False
            if test:   # the owner asked to measure their own trackers now; off the request path
                measure = getattr(getattr(self.server, "link_readiness_provider", None), "test_trackers", None)
                started = bool(callable(measure) and measure(saved["trackers"]))
            return self._send(200, {"ok": True, **magnet_sources.settings_snapshot(),
                                    **({"tracker_test_started": started} if test else {})})
        if handler_name in portal_find_suggest.HANDLERS:
            return portal_find_suggest.dispatch(self, handler_name, body)
        if handler_name == "state_import":
            return self._post_state_import(body)
        if handler_name == "settings_update":
            name = body.get("key")
            if not (isinstance(name, str) and name in settings_catalog.AUDIO_KEYS
                    or self.server.session_is_host(self._cookie_token())):
                return self._error(403, "This action requires the room:host capability",
                                   code="portal.missing_capability")
            # Dicts are for the owner boundary; from a browser they skip the text cap and can break round trips.
            if name == "language_overrides" and isinstance(body.get("value"), dict):
                return self._error(400, "Enter overrides like: some show: audio=fr; subs=en")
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
        if handler_name in {"search_magnets", "search_magnets_stream", "search_youtube"}:
            import link_acquisition
            import youtube_order
            jobs = self.server.link_jobs
            provider = getattr(self.server, "link_readiness_provider", None)
            owner = self.server._session_key(self._cookie_token() or "")
            target = jobs if jobs is not None else provider
            search_name = "search_magnets" if handler_name == "search_magnets_stream" else handler_name
            search = getattr(target, search_name, None)
            unavailable = ("Magnet discovery is unavailable in this room."
                           if handler_name in {"search_magnets", "search_magnets_stream"}
                           else guest_messages.YOUTUBE_OFF)
            if not callable(search) and handler_name == "search_youtube":
                return self._error(503, unavailable)
            stream_gone = [False]
            stream_lock = threading.Lock()  # #8820: early works and source events share the stream
            def send_event(event, data):
                with stream_lock:
                    if not stream_gone[0] and not self._send_sse_event(event, data):
                        stream_gone[0] = True
            def cancelled():
                # A search the page dropped must not hold the house's one search slot (#10772).
                return stream_gone[0] or not self.server.session_key_active(owner) or self._client_gone()
            progressive = handler_name == "search_magnets_stream"
            if progressive:
                self._send_sse_start()
            try:
                if cancelled():
                    raise link_acquisition.LinkError(403, guest_messages.ACCESS_REMOVED)
                def on_source(source, rows):
                    if not cancelled():
                        send_event("source", {"source": source, "results": rows, "seed_clock": time.time()})

                # Read-only discovery can use a qualified HTTPS provider even
                # if there is no peer-capable or storage-backed download worker.
                def discover():
                    if not callable(search):
                        query = body.get("q")
                        if not isinstance(query, str) or not 3 <= len(query.strip()) <= 200:
                            raise link_acquisition.LinkError(400, "Enter a search of 3 to 200 characters.")
                        raise link_acquisition.LinkError(503, unavailable)
                    if handler_name == "search_youtube" and body.get("offset"):
                        offset = link_acquisition._search_offset(body["offset"])
                        return (search(owner, body.get("q"), offset) if jobs is not None
                                else search(body.get("q"), cancelled, offset=offset))
                    options = {}
                    if progressive:
                        options["on_source"] = on_source
                    if jobs is not None:
                        return search(owner, body.get("q"), **options)
                    return search(body.get("q"), cancelled, **options)

                if handler_name in {"search_magnets", "search_magnets_stream"}:
                    lookup = getattr(self.server, "find_lookup", None)
                    verified = getattr(provider, "_read_only_verified", None)
                    live_identity = None
                    catalogue_ready = callable(verified) and verified("curl", getattr(provider, "search_curl", None))
                    tmdb_search = None
                    if (portal_find_watch._title_lookup_allowed(self.server)
                            and portal_find_watch.available(self.server)):
                        tmdb_search = portal_find_watch.service(self.server).search_films
                    if catalogue_ready or tmdb_search:
                        def live_identity(name, stopped, deadline):
                            fetch = (portal_external_identify._fetcher(provider, stopped, deadline)
                                     if catalogue_ready else None)
                            if tmdb_search:
                                return find_lookup.live_candidates(name, fetch, stopped, deadline,
                                                                   extra_films=tmdb_search)
                            return find_lookup.live_candidates(name, fetch, stopped, deadline)
                    lookup = find_lookup.with_live_fallback(lookup, live_identity, cancelled, broad=True)
                    query, finish = body.get("q"), None
                    if progressive and isinstance(query, str) and 3 <= len(query.strip()) <= 200:
                        def classify(once, coverage):
                            return portal_find_watch.catalogue_art(self.server, owner, find_classify.classify_with_works(
                                query, once, body.get("kind"), coverage=coverage)[2])
                        lookup, finish = find_lookup.publish_early(
                            lookup, classify, lambda data: send_event("works", data),
                            partial(portal_find_watch.enrich_works, self.server, owner))
                    try:
                        payload = link_acquisition.magnet_discovery_response(
                            discover, query, body.get("kind"), lookup, cancelled,
                            host=self.server.session_key_is_host(owner))
                    finally:
                        if finish is not None:
                            finish()
                else:
                    results = discover()
                    if cancelled():
                        raise link_acquisition.LinkError(403, guest_messages.ACCESS_REMOVED)
                    more = getattr(results, "more", False)  # #9510; lost once rows are reordered
                    seed = getattr(self.server, "youtube_metadata_seed", None)
                    if callable(seed):
                        seed(results)
                    results = youtube_order.ranked(body.get("q"), results)
                    payload = {"results": results, **({"more": True} if more else {})}
                if cancelled():
                    raise link_acquisition.LinkError(403, guest_messages.ACCESS_REMOVED)
                portal_find_watch.decorate(self.server, owner, handler_name, payload)
                if handler_name in {"search_magnets", "search_magnets_stream"}:
                    payload["seed_clock"] = time.time()
                if progressive:
                    self._send_sse_event("final", payload)
                    self._send_sse_event("done", {})
                    self.close_connection = True
                    return
                return self._send(200, payload)
            except link_acquisition.LinkError as exc:
                if progressive:
                    self._send_sse_event("error", {"status": exc.status, "error": exc.message})
                    self.close_connection = True
                    return
                return self._error(exc.status, exc.message)
        if handler_name == "link_jobs_inspect":
            return torrent_intake.post(self, body)
        if handler_name == "link_jobs_playback":
            return self._queue_native_youtube(body)
        if handler_name in {"link_jobs", "link_jobs_cancel", "link_jobs_retry", "link_jobs_remove"}:
            import link_acquisition
            jobs = self.server.link_jobs
            if jobs is None:
                return self._error(503, guest_messages.LINK_DOWNLOADS_OFF)
            owner = self.server._session_key(self._cookie_token() or "")
            try:
                if handler_name == "link_jobs_cancel":
                    jobs.cancel(owner, body.get("id"))
                    return self._send(202, {"ok": True, "message": "Cancellation requested"})
                if handler_name == "link_jobs_remove":
                    jobs.remove_failed(owner, body.get("id"), host=self.server.session_key_is_host(owner))
                    return self._send(200, {"ok": True, "message": "Failed download removed"})
                if handler_name == "link_jobs_retry":
                    job_id = jobs.retry(owner, body.get("id"), host=self.server.session_key_is_host(owner))
                    return self._send(202, {"ok": True, "id": job_id, "message": jobs.receipt_message(
                        job_id, "Retry accepted; Up Next updates when the media is ready")})
                cast = body.get("cast_when_ready")
                if cast is not None and "room:write" not in self.server.participant_capabilities(
                        self.server.session_participant(self._cookie_token()) or "",
                        host=self.server.session_key_is_host(owner)):
                    return self._error(403, "This action requires the room:write capability",
                                       code="portal.missing_capability")
                url = body.get("url")
                if isinstance(url, str) and url.startswith("file-"):   # an indexer result with only a .torrent (#10479)
                    if not jobs.admits("magnet"):   # refused, so the indexer is not asked for the file
                        return self._error(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
                    url = torrent_intake.listed(url)
                job_id = jobs.submit(owner, url, body.get("request_id"), cast=cast)
                return self._send(202, {"ok": True, "id": job_id, "message": jobs.receipt_message(
                    job_id, "Download accepted; Up Next updates when the media is ready")})
            except link_acquisition.LinkError as exc:
                return self._error(exc.status, exc.message)
        if handler_name == "profile":
            name = body.get("name")
            if not isinstance(name, str):
                return self._error(400, "Your name must be text")
            participant_id = self.server.session_participant(self._cookie_token())
            if participant_id is None:
                return self._error(401, "Session expired", build=page_build(), client_schema=CLIENT_SCHEMA)
            before = self.server.room.label(participant_id)
            try:
                participant = self.server.room.rename(participant_id, name)
            except portal_room.RoomError as exc:
                return self._exception_error(exc)
            if self.server.sign_ins is not None and participant.name != before:
                self.server.sign_ins.renamed()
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
                    if action in {"queue_add_key", "play_key"} and not (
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
                                  "queue_add_key", "play_key"}:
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
                            **({"duplicate": queue_reply.duplicate}
                               if queue_reply.duplicate else {}),
                            **({"moved": queue_reply.moved}
                               if queue_reply.moved is not None else {}),
                            **({"queue_revision": queue_reply.revision}
                               if queue_reply.revision is not None else {}),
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
                            return self._error(503, "SmoothCast could not accept that command. Retry the action.",
                                               code="internal.unexpected")
                        if result != room_activity.IGNORED_PRESS:  # it moved nothing (#9832)
                            self.server.room.record(participant_id, "action", {
                                "action": action, "id": body.get("id"), "outcome": "accepted"})
                        return self._send(202, {"ok": True, "message": result or "Command received; checking receiver state."})
                    if action == "seek":
                        value = body.get("value")
                        if isinstance(value, bool) or not isinstance(value, (float, int)):
                            return self._error(400, "Seek position must be a number")
                        # Compare before float(): NaN fails the chain and an
                        # oversized integer would overflow float().
                        if not 0 <= value <= 24 * 60 * 60:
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
                if envelope.action == "volume" and not self.server.session_is_host(self._cookie_token()):
                    envelope = with_fields(envelope, payload={**envelope.payload, "guest": True})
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
        import portal_browser_ranges
        path = self._path()
        if self._limited_refused() or portal_browser_ranges.route(self, "PUT", path):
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
            owner = self._cookie_token() or ""
            result = self.server.uploads.append(
                owner, upload_id, self.headers.get("Content-Range", ""), length, self.rfile)
            if result.get("ready_to_cast") or result.get("early_cast_state") == "awaiting_index":
                source_id = self.server.open_upload_index(owner, upload_id, result["size"])
                if not result.get("ready_to_cast"):
                    pass  # holding for the uploader's range channel; the next chunk re-checks it
                elif result.get("tail_index") and source_id is None:
                    # The index sits after mdat: without the uploader's range session it cannot start.
                    self.server.uploads.mark_early_cast(upload_id, accepted=False)
                    result["ready_to_cast"] = False
                    result["early_cast_pending"] = False
                else:
                    result["early_cast_pending"] = self.server.schedule_early_cast(owner, upload_id, result)
            if result.get("complete"):
                self.server.close_upload_index(upload_id)
            self.server.include_upload_index(owner, upload_id, result)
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
        if self._limited_refused():
            return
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
            return portal_library_http.mesh_file(self, self._path(), head=True)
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
        import link_acquisition
        provider = link_acquisition.CommandProvider(link_sources)
        self.server.link_readiness_provider = provider
        if any(provider.capabilities().values()):
            self.server.link_jobs = link_acquisition.LinkJobs(
                self.uploads.root / "link-acquisitions", provider, mesh_upload_cache.link_delivery(self.server),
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
                instance_id=peer_discovery.stable_instance_id(),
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
        """Best-effort mDNS advertisement so the friendly name resolves (``room_presence``)."""
        self._zeroconf, self._service_info = room_presence.advertise(self.name, self.bind_ip, self.port)

    def _unadvertise(self) -> None:
        zeroconf, info = self._zeroconf, self._service_info
        self._zeroconf = self._service_info = None
        room_presence.unadvertise(zeroconf, info)

    def stop(self) -> None:
        peers, self.peers = self.peers, None
        if peers is not None:
            peers.close()
        # The mDNS goodbye waits for its broadcasts (~250 ms); run it beside the server stop (#5955).
        goodbye = None
        if self._zeroconf is not None:
            try:
                goodbye = task_runtime.shared().submit(
                    "network", task_runtime.shared().scope(deadline=10.0), lambda _scope: self._unadvertise())
            except Exception:  # noqa: BLE001 - fall back to the serial goodbye
                error_log.log_throttled("portal.goodbye.submit", "Portal mDNS goodbye could not start",
                                        code="discovery.cleanup_failed")
                goodbye = None
            if goodbye is None:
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
        if goodbye is not None:
            try:
                goodbye.result(timeout=1.0)
            except Exception:  # noqa: BLE001 - the goodbye is a courtesy; never block or fail exit
                error_log.log_throttled("portal.goodbye.wait", "Portal mDNS goodbye did not finish",
                                        code="discovery.cleanup_failed")


# Fallback computer list (#591): same tokens and permanent Home control as the room.
def _demo_badge() -> str:
    """A visible DEMO marker on every page of an isolated demo host (#454), else nothing."""
    if not demo_mode.active():
        return ""
    return ('<span class="sc-demo" role="status" aria-label="Demo mode: no real receivers" '
            'style="font-size:.74rem;font-weight:700;letter-spacing:.06em;color:#fff;'
            'background:#b45309;border-radius:var(--sc-radius-pill);padding:2px 9px;margin-left:6px">DEMO</span>')


_NODES_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><meta name="theme-color" content="#141A21" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="#F5F7F8" media="(prefers-color-scheme: light)">
<meta name="color-scheme" content="light dark"><title>SmoothCast computers</title>
<style>/*TOKENS*/
:root{font:16px ui-rounded,"SF Pro Rounded","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}
.update-btn{margin-left:auto;min-height:44px;padding:0 var(--sc-space-lg);border-radius:var(--sc-radius-pill);border:2px solid var(--accent);background:var(--bg);color:var(--accent);font-weight:750;cursor:pointer}.update-btn:disabled{opacity:.7;cursor:progress}
.app-bar{position:sticky;top:0;display:flex;align-items:center;gap:var(--sc-space-md);height:64px;padding:0 var(--sc-space-lg);border-bottom:1px solid var(--line);background:var(--bg)}
.home-btn{display:inline-flex;align-items:center;gap:var(--sc-space-sm);min-height:44px;padding:0 18px 0 13px;border-radius:var(--sc-radius-pill);background:var(--accent);color:var(--on-accent);font-weight:750;text-decoration:none}
.home-btn svg{width:22px;height:22px;fill:currentColor}
.app-bar strong{font-size:1.2rem;letter-spacing:-.02em;font-weight:800}
.nodes-mark{display:grid;place-items:center;width:38px;height:38px;flex:none;background:var(--media-surface);border-radius:var(--sc-radius-sm)}
.nodes-mark svg{width:28px;height:28px}
@media(max-width:360px){.nodes-mark{display:none}}
.sc-version{font-size:.74rem;font-weight:650;color:var(--muted);border:1px solid var(--line);border-radius:var(--sc-radius-pill);padding:2px var(--sc-space-sm);white-space:normal;line-height:1.2;text-align:center}
main{max-width:640px;margin:auto;padding:24px var(--sc-space-lg)}
h1{font-size:clamp(1.5rem,5vw,2rem);letter-spacing:-.025em;margin:var(--sc-space-sm) 0}p{color:var(--muted);line-height:1.5}
ul{list-style:none;padding:0;display:grid;gap:10px}
li a{display:flex;align-items:center;min-height:56px;padding:0 18px;border-radius:var(--sc-radius-md);border:1px solid var(--line);background:var(--card);color:var(--text);font-weight:650;text-decoration:none;overflow-wrap:anywhere}
li a:hover{border-color:var(--accent)}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
@media(max-width:560px){.app-bar{gap:var(--sc-space-sm);padding:0 var(--sc-space-md)}.home-btn{padding:0 15px 0 11px}.app-bar strong{display:none}}
@media(forced-colors:active){.home-btn{border:2px solid ButtonText}}
/*STANDALONE_BUTTONS*/
</style></head><body>
<header class="app-bar"><span class="nodes-mark" aria-hidden="true">__SC_NODES_BRAND__</span><a class="home-btn" href="/" title="Back to this computer's room"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24"><path d="M12 3.2 2.6 11a1 1 0 0 0 1.3 1.5l.8-.7V20a1 1 0 0 0 1 1h4.3v-5.5h4v5.5h4.3a1 1 0 0 0 1-1v-8.2l.8.7a1 1 0 1 0 1.3-1.5z"/></svg><span>Home</span></a><strong>SmoothCast</strong><span class="sc-version" id="scVersion" aria-label="Host version __SC_VERSION__">__SC_VERSION__</span><!--SC_DEMO--></header>
<main><h1>SmoothCast in this house</h1><p>Open any computer to join its room.</p>
<ul><li><a href="/">__MINE__ (this one)</a></li>__ROWS__</ul></main></body></html>"""


_HTML_RAW = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><meta name="theme-color" content="#141A21" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="#F5F7F8" media="(prefers-color-scheme: light)">
<meta name="color-scheme" content="light dark"><meta name="smoothcast-portal" content="1"><title>SmoothCast</title>
<style>
__SC_PAGE_CSS__
</style><script id="scBootInit">
(function(){
  const root=document.documentElement;
  // #4445: apply an explicit per-browser "Reduce motion" choice before first paint,
  // so the splash, meters and playhead are calm even when the OS does not ask.
  // Guarded: storage can throw (private mode) and the attribute is optional.
  try{if(root.setAttribute&&localStorage.getItem("sc_reduce_motion")==="1")root.setAttribute("data-sc-reduce-motion","1")}catch(_){}
  let pending=false,noticeTimer=null,recoveryTimer=null,fadeTimer=null,tickTimer=null,revealTimer=null,updateAt=0,routed=false,quiet=false,samePane=false;
  const UPDATE_SPLASH_GRACE_MS=350,SAME_PANE_GRACE_MS=10000;
  // #6927: a silent build roll keeps the splash hidden; a slow load still shows it.
  try{quiet=sessionStorage.getItem("sc_silent_roll")==="1";sessionStorage.removeItem("sc_silent_roll");
    // #8352: the pane on screen did not change, so its header stays and nothing covers the room.
    const at=/^at:(\d+)$/.exec(sessionStorage.getItem("sc_same_pane")||"");sessionStorage.removeItem("sc_same_pane");
    samePane=quiet&&!!at&&Math.abs(Date.now()-at[1])<30000}catch(_){}
  if(samePane)root.classList.add("sc-same-pane");
  const endQuiet=()=>{quiet=false;root.classList.remove("sc-same-pane")};
  const node=id=>document.getElementById(id);
  const clear=()=>{clearTimeout(noticeTimer);clearTimeout(recoveryTimer);clearTimeout(fadeTimer);clearTimeout(tickTimer);clearTimeout(revealTimer);tickTimer=null;updateAt=0};
  function paint(){
    const splash=node("scBoot");
    if(splash){splash.hidden=quiet;splash.classList.remove("sc-boot-fade");splash.classList.remove("sc-boot-late")}
    const state=node("scBootState");
    if(state)state.textContent=routed?"Reconnecting to your room":"Connecting to your room";
    const hint=node("scBootHint"),retry=node("scBootRetry");
    if(hint){hint.hidden=true;hint.textContent=""}
    if(retry)retry.hidden=true;
    const reload=node("scBootReload");if(reload)reload.hidden=true;
  }
  window.scBootPending=()=>pending;
  window.scBootQuiet=()=>quiet;
  window.scBootShow=()=>{
    if(pending)return;
    // The readiness barrier is only for a document without a usable surface.
    // A live room or an explicit sign-in must not be covered by background work.
    if(routed&&(node("dashboard")?.hidden===false||node("login")?.hidden===false))return;
    pending=true;clear();root.classList.add("sc-boot");paint();
    const reveal=()=>{
      if(!pending)return;
      endQuiet();
      const splash=node("scBoot");if(splash)splash.hidden=false;
    };
    if(quiet&&samePane)revealTimer=setTimeout(reveal,SAME_PANE_GRACE_MS);
    else if(quiet)revealTimer=setTimeout(()=>{reveal()},UPDATE_SPLASH_GRACE_MS);
    noticeTimer=setTimeout(()=>{
      if(!pending||tickTimer)return;
      const hint=node("scBootHint");
      if(hint){hint.textContent="This page reconnects automatically.";hint.hidden=false}
    },3000);
    recoveryTimer=setTimeout(()=>{
      if(!pending)return;
      endQuiet();
      const hint=node("scBootHint"),retry=node("scBootRetry"),state=node("scBootState"),splash=node("scBoot");
      if(splash){splash.hidden=false;splash.classList.add("sc-boot-late")}
      if(!tickTimer){
        if(state)state.textContent="Taking a little longer";
        if(hint){hint.textContent="Still trying to reach your room. You can retry or check the connection below.";hint.hidden=false}
      }
      if(retry)retry.hidden=false;
      const reload=node("scBootReload");if(reload)reload.hidden=false;
    },30000);
  };
  // #3932: an update restart says so and counts up, so the wait is never an unexplained spinner.
  // The caller's reload-when-back loop is bounded and ends the splash through scBootReady.
  function paintUpdate(){
    const hint=node("scBootHint");
    if(hint){hint.textContent=Math.max(0,Math.floor((Date.now()-updateAt)/1000))+" s elapsed · Reconnecting automatically";hint.hidden=false}
    tickTimer=setTimeout(paintUpdate,1000);
  }
  window.scBootUpdate=()=>{
    if(!pending)window.scBootShow();
    if(!pending||tickTimer)return;
    updateAt=Date.now();clearTimeout(noticeTimer);
    const state=node("scBootState");if(state)state.textContent="Applying an update";
    paintUpdate();
  };
  window.scBootReady=()=>{
    if(!pending)return;
    pending=false;endQuiet();clear();
    // Select the correct pane and restore its scroll before revealing the room.
    if(!routed){
      routed=true;
      try{if(window.scBootRoute)window.scBootRoute()}catch(_){/* Optional navigation must never trap the room behind the splash. */}
    }
    root.classList.remove("sc-boot");
    const splash=node("scBoot");
    if(!splash||splash.hidden)return;
    if(root.hasAttribute?.("data-sc-reduce-motion")||(typeof matchMedia==="function"&&matchMedia("(prefers-reduced-motion: reduce)").matches)){splash.hidden=true;return}
    splash.classList.add("sc-boot-fade");
    fadeTimer=setTimeout(()=>{if(!pending)splash.hidden=true},150);
  };
  window.scBootShow();
})();
</script></head><body><div id="scBoot" hidden role="status" aria-label="Loading SmoothCast">__SC_BOOT_SCENE____SC_BOOT_BRAND__<strong>SmoothCast</strong><span>__SC_TAGLINE__</span><div class="sc-boot-status"><div class="sc-boot-track" aria-hidden="true"><i></i></div><p id="scBootState" aria-live="polite">Connecting to your room</p><p id="scBootHint" hidden></p></div><button id="scBootRetry" type="button" hidden>Retry connection</button><a id="scBootReload" href="/" style="position:relative;color:inherit;margin:12px auto" hidden>Reload SmoothCast</a><div id="recoveryStrip" class="recovery-strip" role="status" aria-live="polite" hidden><div class="recovery-row"><p id="recoveryLine"></p><button id="recoveryRetry" type="button" class="secondary">Try again now</button><details class="help"><summary>Details</summary><div class="help-body"><p id="recoveryDetail"></p><a id="recoveryDirect" hidden>Open direct address</a></div></details></div></div></div><script id="scBootPaint">(function(){
  var splash=document.getElementById("scBoot"),retry=document.getElementById("scBootRetry"),reload=document.getElementById("scBootReload");
  if(window.scBootPending&&window.scBootPending()&&!(window.scBootQuiet&&window.scBootQuiet()))splash.hidden=false;
  retry.addEventListener("click",function(){if(typeof window.scRetrySession!=="function")location.reload()});
  window.addEventListener("error",function(){
    if(!window.scBootPending||!window.scBootPending())return;
    splash.hidden=false;
    reload.hidden=false;
  });
})();</script><noscript><p style="margin:0;padding:14px 16px;text-align:center;font:16px/1.4 system-ui,sans-serif">SmoothCast needs JavaScript to work. Turn it on in your browser settings, then reload this page.</p></noscript><header class="app-bar" id="appBar">__SC_HEADER_SCENE__<a class="home-btn" id="homeButton" href="#roomTop" title="Back to the top of the room"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24"><path d="M12 3.2 2.6 11a1 1 0 0 0 1.3 1.5l.8-.7V20a1 1 0 0 0 1 1h4.3v-5.5h4v5.5h4.3a1 1 0 0 0 1-1v-8.2l.8.7a1 1 0 1 0 1.3-1.5z"/></svg><span>Home</span></a><div class="brand"><a class="site-mark" id="homeLogo" href="#roomTop" aria-label="SmoothCast home" title="SmoothCast home">__SC_HEADER_BRAND__</a><div class="brand-text"><h1>SmoothCast</h1></div><span class="site-tagline">__SC_TAGLINE__</span><!--SC_DEMO--></div><a id="donateButton" class="donate-btn" href="/donate" target="_blank" rel="noopener" title="Support SmoothCast" aria-label="Donate"><span class="donate-label">Donate…</span><span class="donate-heart" aria-hidden="true">♥</span></a><div id="projectHeaderControl" class="project-header-control" hidden><label for="projectHeaderSelect" class="sr-only">Project</label><select id="projectHeaderSelect" aria-label="Switch saved project" title="Open a saved project" disabled hidden><option value="">No saved projects</option></select><a id="projectHeaderEdit" href="#projectsPanel" title="Open project controls"><span class="project-header-edit-full">Projects</span><span class="project-header-edit-compact">Projects</span></a><span id="projectHeaderStatus" role="status" aria-live="polite"></span></div><a id="barTransfers" href="#queuePanel" class="bar-transfers" hidden aria-label="File transfers"><span id="barTransferCount"></span><span id="barTransferProgress"></span></a><button type="button" class="update-btn" id="updateBtn" data-build="__SC_VERSION__" hidden></button><a class="bar-now" id="barNow" href="#playback" hidden><span class="bar-dot" aria-hidden="true"></span><span class="bar-now-text"><span class="bar-now-label">Now playing</span> <span id="barNowTitle"></span></span></a></header><main><p class="update-status" id="updateStatus" role="status" hidden></p><p class="site-intro" id="roomTop" tabindex="-1">Watch, listen and build the queue together, on your own Wi-Fi.</p>
<div id="updateNotice" role="alert" hidden><strong>SmoothCast was updated</strong><p>This page reloads by itself once your upload or unsaved changes are finished.</p><button id="reloadNow" type="button">Reload page</button></div>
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
<section id="localFileRecovery" aria-label="Independent local playback during room reconnection" hidden><p class="field-hint" role="status">Your local file stays on this device. Keep watching or use its controls while reconnecting to the room.</p></section>
<section id="roomInvite" class="invite" aria-labelledby="inviteHeading"><div class="invite-text"><h2 id="inviteHeading">Invite someone</h2><p class="invite-how" id="inviteHow">Scan to join · same Wi-Fi only.</p><div class="room-link"><label for="roomLinkText">Room link</label><input id="roomLinkText" type="text" readonly aria-describedby="roomLinkHint" title="Local address guests can open in their browser"><button id="roomLinkCopy" type="button">Copy link</button><p id="roomLinkHint" class="field-hint">The link contains no PIN or account information.</p><p id="roomLinkStatus" role="status" aria-live="polite"></p></div></div><figure class="invite-qr"><button id="inviteQrZoom" type="button" aria-expanded="false" aria-label="Enlarge the QR code" title="Enlarge the code so people across the room can scan it" disabled><img id="inviteQr" width="144" height="144" alt="QR code that opens this SmoothCast room" hidden></button><figcaption id="inviteQrFallback" hidden>The code isn't available right now. Send the link instead.</figcaption></figure></section>
<div id="pasteNotice" role="status" aria-live="polite" hidden><span id="pasteNoticeText"></span> <a href="#queuePanel">Open Queue</a></div>
<div id="dashboard" hidden>
__SC_ROOM_NAV__
<p id="errorDash" role="status" aria-live="polite"></p>
__SC_PROJECT_PANEL__
<section id="homePanel" aria-labelledby="homeHeading">
<div class="room-heading"><div class="home-room-title" id="roomIdentityBox"><span id="roomIdentityPrefix">In Room:</span><h2 id="homeHeading" class="pane-title" tabindex="-1">Your room</h2><a id="roomRenameLink" href="#roomNameForm" title="Rename this room" hidden><span class="sr-only">Rename room</span></a></div><span class="home-lead"><span id="joinedAs" aria-live="polite"></span> · <a href="#nameForm">Change my display name</a></span></div>
<dialog id="subtitlesDialog" aria-labelledby="subtitlesHeading">
<h2 id="subtitlesHeading">Smart Subtitles</h2>
<p id="subtitleAvailability" class="field-hint" role="status">Caption controls depend on the current playback destination.</p>
<div id="subtitleTrackRow" hidden><label for="subtitleTrackJump">Subtitles</label><select id="subtitleTrackJump" disabled title="Choose subtitles for the current film"></select></div>
<p class="field-hint">YouTube videos on the TV can turn captions on or off here. A film cast from this computer offers its embedded tracks and a subtitle file next to it; they are drawn into the picture, so a change restarts it at the same point. You can also open an .srt or .vtt file from this device. Changing caption appearance is not available from this dialog yet.</p>
<div class="actions"><button data-entry-action="true" id="subtitleFileOpen" type="button" hidden>Open subtitle file…</button></div>
<div class="actions"><button data-entry-action="true" id="subtitlesToggle" type="button" disabled>Toggle captions</button><button data-entry-action="true" id="captionsOn" type="button" hidden disabled>Captions on</button><button data-entry-action="true" id="captionsOff" type="button" hidden disabled>Captions off</button></div>
<p>Adjust subtitle timing in 100 ms steps.</p>
<div class="actions"><button data-entry-action="true" type="button" data-subtitle-delay="-1" disabled>Earlier</button><button data-entry-action="true" type="button" data-subtitle-delay="1" disabled>Later</button><button data-entry-action="true" type="button" data-subtitle-delay="0" disabled>Reset timing</button></div>
<p id="subtitleFeedback" role="status"></p>
__SC_TRANSCRIPT_PANEL__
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
<div class="room-heading"><h2 id="playbackHeading" class="pane-title" tabindex="-1">Now Playing</h2><span id="state" class="muted" title="Playback state reported by the TV or speaker; other apps may support only limited controls.">—</span><button id="subtitlesOpen" data-entry-action="true" type="button" class="secondary" aria-haspopup="dialog" aria-controls="subtitlesDialog" title="Open caption controls for the current cast" hidden>Smart Subtitles…</button>__SC_TRANSCRIPT_OPEN__</div>
<p id="recoveryBanner" role="status" aria-live="polite" hidden></p><button type="button" id="recoverCast" class="secondary" hidden></button>
<p id="takeoverWaiting" class="field-hint" role="timer" hidden></p><p id="takeoverAnnounce" class="sr-only" role="status" aria-live="polite"></p><p id="takeoverFailed" class="field-hint" role="status" aria-live="polite" hidden></p><div id="takeoverRemembered" hidden><p id="takeoverName" class="field-hint" role="status" aria-live="polite"></p><button type="button" id="takeoverPlayNow" class="secondary" title="Cast this remembered film or track now; it starts again from the beginning of the request.">Play now</button></div>
<div id="quickCastCard" role="group" aria-label="Cast and add media">
<form id="liveLinkForm" novalidate><input id="liveLinkInput" type="text" inputmode="url" autocomplete="off" spellcheck="false" aria-label="Paste a YouTube or magnet link" aria-describedby="liveLinkStatus" placeholder="Paste a link" title="Paste a YouTube or magnet link and it is added at once. If you type one, press Enter."><button id="liveLinkGo" data-entry-action="true" type="submit" class="primary-action" aria-label="Add this link to Up Next" title="Add this link to Up Next">Add</button><div id="liveLinkFeedback" hidden><p id="liveLinkStatus" class="field-hint" role="status" aria-live="polite" hidden></p><details id="liveLinkDetails" hidden><summary>Setup details</summary><p id="liveLinkExplanation"></p></details></div></form>
<div class="actions"><button id="uploadCastNow" data-entry-action="true" class="primary-action" type="button" aria-describedby="quickCastStatus" title="Choose a local media file, then confirm the destination before requesting immediate playback.">Choose a file to cast</button>__SC_OPEN_LOCAL_BUTTON__<button id="homeAddToggle" data-entry-action="true" class="secondary" type="button" aria-expanded="false" aria-controls="homeActions" title="Add files, links or media from the library to Up Next">Add to Up Next</button><a href="#screensPanel" id="homeChooseScreen" data-entry-action="true" title="Open Screens in Mesh to inspect and select the room's playback destination.">Choose a TV or speaker</a><button id="identifyExternal" data-entry-action="true" aria-label="ID External Stream &amp; Download Automatically" class="secondary" type="button" aria-describedby="externalAcquireStatus" disabled title="Identify the media playing from another app and find an exact available copy or authorised download; choose a match if more than one is possible.">ID Stream &amp; Download</button></div>
<p id="externalAcquireStatus" class="field-hint" role="status" aria-live="polite" hidden title="Result of identifying media from another app or requesting a download; this does not confirm the download is complete."></p>
<p id="quickCastStatus" class="field-hint" role="status" aria-live="polite" title="The selected destination is checked before a file is sent.">Choose a file or add media. Casting confirms the destination before sending.</p>
</div>
<div class="home-actions" id="homeActions" role="group" aria-label="Add to Up Next options" hidden>
<a class="home-action" id="homeUpload" href="#uploadCard" title="Send a file from this phone or computer to the room"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16"/></svg></span><strong>Upload or transfer</strong><span>Send a file from this device</span></a>
<a class="home-action" id="homeYoutube" href="#queuePanel" data-home-link="youtube" title="Open the add-link box to paste a YouTube video URL"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><rect x="3" y="5" width="18" height="14" rx="4"/><path d="m10 9 5 3-5 3z"/></svg></span><strong>Cast a YouTube link</strong><span>Paste a YouTube video URL</span></a>
<a class="home-action" id="homeMagnet" href="#queuePanel" data-home-link="magnet" title="Open the add-link box to paste a magnet link"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><path d="M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1"/></svg></span><strong>Cast a magnet link</strong><span>Paste a torrent magnet link</span></a>
<a class="home-action" id="homeFind" href="#findPanel" title="Search the house libraries and YouTube"><span class="home-icon" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg></span><strong>Find something</strong><span>Search the house and YouTube</span></a>
</div>
__SC_OPEN_LOCAL__
<div class="np-overview"><div id="skipMarkRow" class="np-skip-mark" hidden><button data-entry-action="true" id="skipMark" type="button" title="Jump past this part for everyone.">Skip intro</button></div><div class="np-description"><p id="title" class="big" title="Current media identity reported or resolved by SmoothCast.">Nothing playing</p><p id="nowSummary" hidden title="Reported release year and known or estimated runtime."></p><p id="nowTech" hidden title="Technical release tags reported in the media filename"></p><p id="nowFilename" hidden title="Original media identity as reported by the source"></p><p id="nowApp" class="np-app" hidden></p><p id="receiver" title="Current playback destination as reported by the room.">Playing on: —</p><p id="nowDetails" class="muted" hidden title="Known source, duration or media details. Missing evidence is not guessed."></p><p id="nowLinks" class="muted" hidden aria-label="Verified media information links"></p><p id="externalAppPresence" class="field-hint" role="status" hidden></p><p id="idleHint" class="field-hint">Find media or cast a file to get started.</p></div><figure id="livePoster" hidden></figure>__SC_LIVE_POSTER__<img id="nowArt" class="np-art" width="320" height="180" alt="" decoding="async" hidden></div>
__SC_LIVE_SUBTITLES__
__SC_TRANSCRIPT_LINE__
<div class="np-timeline">
<div class="row np-time-labels"><span><small id="timelineStartLabel">Start</small><strong id="timelineStart" title="Zero-based origin of a known source timeline.">—</strong></span><span><small id="timelinePositionLabel">Play</small><strong id="elapsed" title="Current playback position, updated from the TV or speaker and estimated between updates.">0:00</strong></span><span><small id="timelineDurationLabel">End</small><strong id="duration" title="Known or estimated running time; unavailable values are not fabricated.">—</strong></span></div>
<div id="timelineTrack">
<progress id="progress" max="1" value="0" aria-label="Playback progress" title="Playback position relative to a known duration."></progress>
<input id="seek" type="range" min="0" max="1" step="any" value="0" aria-label="Playback position" aria-describedby="seekHelp" title="Seek within the current film or track" disabled hidden>
<span id="timelineResumeMarker" aria-hidden="true" hidden></span>
</div>
<p id="seekHelp" class="field-hint">Seeking needs a connected TV or speaker and a known length.</p>
<p id="sourceTabHint" class="field-hint" hidden><span id="sourceTabText"></span> <a id="sourceTabLink" href="/companion" target="_blank" rel="noopener">Show the real title, artwork and length</a></p>
<!--SC_IDENTIFY--><details id="scrubPreview" hidden title="Open the frame preview when the current source supports it."><summary>Frame preview</summary><canvas id="scrubFrame" width="320" height="180" role="img" aria-label="Preview of the current video" hidden></canvas><p id="scrubPreviewStatus" role="status" aria-live="polite">Move the playback position to preview a frame.</p></details>
</div>
<div class="np-control-deck"><div class="np-move"><div class="actions np-transport" role="group" aria-label="Playback controls"><button data-entry-action="true" data-action="previous" data-entry-paint="persistent" title="Go to the previous item for everyone">Previous</button><button data-entry-action="true" data-action="play_pause" data-entry-paint="persistent" title="Play or pause for everyone watching this TV or speaker">Play / pause</button><button data-entry-action="true" data-action="stop" data-entry-paint="persistent" title="Stop playing on the TV or speaker">Stop</button><button data-entry-action="true" data-action="next" data-entry-paint="persistent" title="Skip to the next item for everyone">Next</button></div>
<div class="actions np-skip" role="group" aria-label="Skip ten seconds"><button data-entry-action="true" id="seekBackTen" type="button" class="secondary" disabled aria-label="Seek back 10 seconds" title="Move playback ten seconds earlier when the TV or speaker supports seeking.">−10 s</button><button data-entry-action="true" id="seekForwardTen" type="button" class="secondary" disabled aria-label="Seek forward 10 seconds" title="Move playback ten seconds later when the TV or speaker supports seeking.">+10 s</button></div></div>

<div class="np-audio"><div class="row"><label for="volume">TV or speaker volume</label><p id="volumeText" class="muted" title="Volume reported by the TV or speaker; unavailable volume is shown as unknown, not zero.">—</p><button data-entry-action="true" id="toggleMute" type="button" class="secondary" disabled title="Mute or unmute the selected TV or speaker, not this browser.">Mute</button></div><span class="field-hint" id="volumeHelp" hidden>Changes the volume on the TV or speaker, not this device.</span>
<input id="volume" type="range" min="0" max="100" value="0" aria-describedby="volumeHelp" title="Change the TV or speaker volume" disabled></div>
<div class="np-levels" id="masterLevels" hidden role="group" aria-labelledby="levelsLabel"><span class="np-levels-label" id="levelsLabel">Output level</span><span class="np-levels-pair"><span class="np-levels-track"><span class="np-levels-fill" id="levelsL"></span><span class="np-levels-peak" id="levelsPeakL"></span></span><span class="np-levels-track"><span class="np-levels-fill" id="levelsR"></span><span class="np-levels-peak" id="levelsPeakR"></span></span></span><span class="np-levels-clip" id="levelsClip" hidden>Clip</span><p class="np-levels-text" id="levelsText" title="Master output level measured from the file being sent to the TV or speaker; unavailable levels are shown as unavailable, never as zero.">Metering unavailable</p></div>
</div>
__SC_LIVE_TONE__
<div id="livePlaybackExtras" role="group" aria-label="Additional playback controls">
__SC_LOCAL_PREVIEW__
<details id="npFine" class="help np-fine"><summary title="A–B loop, 30 second skips, soundtrack, chapters, and picture controls.">Looper</summary><div class="help-body"><div id="chapterRow" hidden><label for="chapterJump">Chapter</label><select id="chapterJump" disabled title="Jump to a chapter of the current film"></select></div><div id="audioTrackRow" hidden><label for="audioTrackJump">Soundtrack</label><select id="audioTrackJump" disabled title="Change the soundtrack on the current TV or speaker"></select></div><div class="actions np-secondary" role="group" aria-label="Fine playback controls"><button data-entry-action="true" id="pictureOpen" type="button" class="secondary" disabled title="Adjust supported picture settings for the current film.">Picture</button></div></div></details>
<details id="nowMore" class="help np-diagnostics np-more"><summary title="View media information, playback guidance and a link to Mesh diagnostics.">Media info &amp; help</summary><div class="help-body"><p id="nowSynopsis" class="muted" hidden></p>
<p class="quick-links"><a id="liveDiagnosticsLink" href="#meshStreamDiagnostics">Stream activity &amp; health in Mesh</a></p>
<details class="help np-diagnostics"><summary>Explain playback controls</summary><div class="help-body"><p><strong>Play / pause</strong> resumes or pauses the TV or speaker. <strong>Stop</strong> ends its current playback. <strong>Previous</strong> and <strong>Next</strong> change what everybody hears or sees.</p><p><strong>Seek</strong> changes the current position without changing the shared queue. If a control is dimmed, the TV or speaker is not ready or cannot do that. When another app is casting, only the controls that TV or speaker allows are available.</p></div></details>
</div></details>
</div>
<div id="homeInviteSlot"></div>
</section>
</div>
</div>
__SC_TRANSCRIPT_VIEW__
__SC_ROOM_GLANCE__
<div class="home-grid" id="homeFooter">
<details class="home-card"><summary>In the room</summary><div id="homePeople" class="participants"></div><div class="quick-links"><a href="#peoplePanel">See everyone</a></div></details>
<details class="home-card help"><summary>How the room works</summary><div class="help-body"><p><strong>1. Pick a device.</strong> SmoothCast plays on the TV or speaker selected above; use the playback controls to move it.</p><p><strong>2. Add media.</strong> Upload a file, paste a YouTube or magnet link, or find something already in the house. New items go to <strong>Up Next</strong> without interrupting what is playing.</p><p><strong>3. Share the room.</strong> Everyone here sees the same queue and can vote, reorder or remove waiting items. See who is here under <strong>In the room</strong>.</p></div></details>
<details id="castEntry" class="home-card help"><summary id="castEntryHeading">Casting compatibility</summary><div class="help-body"><p>Use SmoothCast room controls to send media to the selected TV or speaker. Chrome’s own Cast button is not yet supported. If simultaneous Play now requests overlap, the first takes priority; other files go to Up Next.</p></div></details>
</div>
</section>

<section id="queuePanel" aria-labelledby="queueHeading">
<div class="room-heading"><h2 id="queueHeading" class="pane-title" tabindex="-1" title="Shared playback order and active media transfers. Drag a numbered row or use its move buttons to change the order.">Queue</h2></div>
<section id="linkAcquisition" aria-labelledby="linkHeading">
<h3 id="linkHeading" tabindex="-1">Paste a YouTube or magnet link</h3>
<form id="linkForm">
<label for="linkInput" class="sr-only">YouTube video or magnet link</label>
<input id="linkInput" type="text" inputmode="url" maxlength="1500" autocomplete="off" spellcheck="false" placeholder="Paste here" aria-describedby="linkAvailability" required title="Paste a YouTube or magnet link and it is added at once. If you type one, press Enter.">
<button id="linkSubmit" data-entry-action="true" type="submit" disabled title="Add this link to Up Next. Only add media you have permission to use.">Add</button>
</form>
<p class="field-hint" id="linkPermission">Only add media you have permission to use.</p>
<p id="linkAvailability" class="field-hint" role="status" aria-live="polite">Checking whether downloads are available…</p>
<p id="linkFeedback" class="field-hint" role="status" aria-live="polite"></p>
</section>
<div id="queueAddToolbar" class="contribute" role="group" aria-labelledby="contributeHeading"><div class="queue-add-meta"><strong id="contributeHeading" title="Choose a file, paste a link or find media. Up Next keeps current playback uninterrupted.">Add media</strong><span id="queueCount" class="muted" title="Number of accepted queue items; incoming transfers are shown separately in the list."></span></div><div class="queue-add-links"><button type="button" id="openUploadEntry" data-entry-action="true" aria-controls="uploadCard" title="Choose audio or video files on this device to add to Up Next. What is playing is not interrupted."><strong>Choose Files</strong></button><a href="#findPanel" id="openFindEntry" data-entry-action="true" title="Open Find to search the room libraries and supported external sources."><strong>Find Media</strong></a><a href="#hostFolders" id="queueShareFolder" data-entry-action="true" hidden aria-label="Add a library folder as a mesh shared source" title="Select a library folder on this computer and enable sharing in Settings."><strong>Share Library Folder</strong></a><details id="queueHelp" class="help"><summary title="Upload, playback and shared queue guidance" aria-label="Queue help">Help</summary><div class="help-body"><p><strong>Add to Up Next:</strong> files join the waiting queue without interrupting playback. Untick for Play now: compatible video may start playing during transfer. Audio always goes into Up Next. Keep this page open to pause or resume your upload.</p><p><strong>Reorder:</strong> drag a title or use move buttons. Vote expresses preference; Next changes playback order. Remove and Clear Up Next edit waiting items without stopping the currently playing item.</p><p>Everyone in the room can edit waiting items. If the queue changes while you edit, refresh and retry.</p></div></details></div></div><div id="queueContribution" class="queue-contribution" role="group" aria-label="Media input and transfer controls">
<section id="uploadCard" aria-labelledby="uploadHeading" data-review="idle" hidden><h3 id="uploadHeading" tabindex="-1">Add files from this device</h3>
<p class="section-desc">Choose music or video stored on your phone or computer; SmoothCast sends it to the SmoothCast computer over your Wi-Fi.</p>
<label for="videoFile">Audio or video files</label><input id="videoFile" type="file" accept=".mp4,.m4v,.mkv,.mov,.avi,.webm,.ts,.mpeg,.mpg,.wmv,.mp3,.aac,.m4a,.flac,.ogg,.opus,.wav,.aiff,.aif,.m2ts,.mts,.vob,.flv,.ogv,.3gp,.3g2,.wma,.oga,.mka,.torrent" multiple title="Choose media or a .torrent file stored on this device">
<p id="uploadSelectionHint" class="field-hint">Choose files or drop them anywhere in Queue. Filenames and transfer progress are visible to the room.</p>
<p id="uploadSelectionSummary" class="field-hint" aria-live="polite">No files selected. Choose a video or audio file to begin.</p>
<label class="toggle" for="uploadQueue"><input id="uploadQueue" type="checkbox" checked title="Keep existing playback uninterrupted by adding files to Up Next. Untick to request Play now for video. Audio always goes into Up Next."><span><strong>Add to Up Next</strong><span class="field-hint"> · untick for Play now (video only)</span></span></label>
<p id="uploadStatus" role="status" aria-live="polite"></p>
<div class="actions"><button id="uploadButton" type="button" title="Transfer the selected files to the room" aria-describedby="uploadSelectionHint" disabled>Upload and add</button><button id="clearUploadSelection" class="secondary" type="button" hidden title="Discard only the files selected on this device before upload. Does not remove any queued media or cancel transfers.">Clear selection</button><button id="pauseUpload" class="secondary" type="button" hidden title="Pause sending bytes while retaining the current resumable transfer.">Pause transfer</button><button id="cancelUpload" class="secondary" type="button" hidden title="Cancel your current upload or remaining batch; already accepted media is not removed here.">Cancel upload</button></div>

<details id="queueTransferDiagnostics" class="help" hidden aria-hidden="true"><summary>Internal transfer monitor</summary><div id="transferJourney" class="transfer-journey" aria-label="File transfer stages">
<ol id="transferSteps" class="transfer-steps" aria-label="Transfer stages">
<li data-stage="choose" class="done"><span class="stage-dot">1</span><span>Choose file</span></li>
<li data-stage="prepare"><span class="stage-dot">2</span><span>Prepare</span></li>
<li data-stage="transfer"><span class="stage-dot">3</span><span>Transfer</span></li>
<li data-stage="verify"><span class="stage-dot">4</span><span>Check media</span></li>
<li data-stage="deliver"><span class="stage-dot">5</span><span>Queue / play</span></li>
</ol>
<div class="transfer-route" aria-label="Current file route"><span>Your device</span><span aria-hidden="true">→</span><strong id="transferHost">SmoothCast computer</strong><span aria-hidden="true">→</span><strong id="transferDestination">Up Next</strong></div>
<div class="transfer-meter"><strong id="transferStage" aria-live="polite">Ready to choose</strong><span id="transferPercent" title="Percentage of the selected file received by the SmoothCast computer.">0%</span></div>
<progress id="uploadProgress" max="1" value="0" aria-label="File transfer bytes received" title="Bytes received by the SmoothCast computer; this is not proof that the file has been verified or added to the queue."></progress>
<div class="transfer-stats"><span id="transferBytes" title="Confirmed bytes received versus the selected file size.">0 B of 0 B</span><span id="transferRate" title="Estimated transfer rate from recent confirmed progress.">—</span><span id="transferEta" title="Estimated remaining transfer time; may change with network conditions.">—</span></div>
<details class="tech-details" id="transferTech" title="Inspect transfer stages, durable offsets and delivery confirmation."><summary>Technical details</summary><div class="transfer-live" aria-labelledby="transferLiveHeading">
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
</div></details>
</section>
<p id="queueTransferSummary" class="sr-only" role="status" aria-live="polite">No pending items</p>
</div>
<ul id="queue" aria-label="Playback queue" tabindex="-1"><li class="empty">Queue is empty. Add media above.</li></ul>
<div id="queueManagement" class="queue-management" role="group" aria-label="Queue management"><div class="queue-management-row">
<div class="queue-toolbar" role="group" aria-label="Manage shared queue selection">
<span id="queueSelectionCount" role="status" aria-live="polite" title="Number of accepted queue items selected for bulk actions.">No items selected</span>
<button id="selectVisibleQueue" data-entry-action="true" type="button" disabled title="Select every currently shown accepted queue item for a bulk move or removal.">Select all shown</button>
<button id="clearQueueSelection" class="secondary tiny" type="button" disabled title="Deselect the items without changing playback or queue order.">Clear selection</button>
<button id="moveSelectedEarlier" class="secondary tiny" type="button" disabled title="Move selected items one place earlier together, preserving their relative order.">↑ Move selected</button>
<button id="moveSelectedLater" class="secondary tiny" type="button" disabled title="Move selected items one place later together, preserving their relative order.">↓ Move selected</button>
<button id="removeSelectedQueue" class="secondary tiny" type="button" disabled title="Remove selected accepted items from the shared queue after confirmation.">Remove selected (0)</button>
<button id="clearQueue" class="secondary tiny" type="button" title="Remove every waiting item from Up Next for everyone, without stopping current playback." disabled>Clear Up Next</button>
</div>
<div class="quick-links"><a href="#meshPanel" id="queueMeshLink" data-entry-action="true" hidden title="Open Mesh to inspect connected computers and casting targets.">Mesh targets</a></div>
</div>
<p id="queueFeedback" class="field-hint" role="status" aria-live="polite"></p>
</div>

<section id="queueIncomingPanel" aria-labelledby="queueIncomingHeading" hidden><h3 id="queueIncomingHeading">Incoming media</h3><ul id="queueIncomingRows" aria-label="Files arriving before queue acceptance"></ul><p class="field-hint">Files appear here immediately, then move into playback or Up Next when accepted.</p></section>
<section id="libraryCopiesPanel" aria-labelledby="libraryCopiesHeading" hidden><h3 id="libraryCopiesHeading">Shared-library transfers</h3><ul id="libraryCopyRows" aria-label="Shared library transfer activity"></ul></section>

</section>
<section id="findPanel" aria-labelledby="findHeading"><div class="find-intro"><h2 id="findHeading" class="pane-title" tabindex="-1">Find &amp; Play</h2><a href="#queuePanel">View Up Next</a></div>
<div class="find-search">
<form id="findForm" role="search" aria-label="Search shared libraries">
<label for="findInput" class="sr-only">Search films, shows, music, books and online sources</label><div class="find-field"><input id="findInput" type="search" placeholder="Title, artist or keyword" autocomplete="off" maxlength="200" enterkeyhint="search"><button id="findClear" type="button" class="find-icon" aria-label="Clear search and filters" title="Clear (Esc)" hidden><svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button><button type="submit" id="findSubmit" data-entry-action="true" aria-describedby="smartFindHint">SmartFind</button></div>
</form>
<div class="find-pills"><div id="findSourcePills" role="group" aria-label="Online sources"><button id="magnetSearch" type="button" class="tiny secondary" aria-describedby="magnetAvailability" aria-pressed="true">Magnet</button><button id="youtubeSearch" type="button" class="tiny secondary" aria-describedby="youtubeAvailability" aria-pressed="true">YouTube</button></div><div id="findChips" role="group" aria-label="Filter search results"><button type="button" class="tiny secondary" data-kind="film" aria-pressed="false">Films</button><button type="button" class="tiny secondary" data-kind="show" aria-pressed="false">Shows</button><button type="button" class="tiny secondary" data-kind="music" aria-pressed="false">Music</button><button type="button" class="tiny secondary" data-kind="book" aria-pressed="false" title="Books known from the online catalogue. They cannot be opened or played here.">Books</button><button type="button" class="tiny secondary" data-kind="audiobook" aria-pressed="false" title="Audiobooks known from the online catalogue. They cannot be played here.">Audiobooks</button><button type="button" class="tiny secondary" data-kind="video" aria-pressed="false">Videos</button><button type="button" class="tiny secondary" data-available="1" aria-pressed="false">Available now</button></div><button id="findMoreKinds" type="button" class="tiny secondary" aria-expanded="false" aria-controls="findChips">More filters</button><button id="findInfo" type="button" class="find-icon" aria-label="Online sources and what SmartFind sends" aria-expanded="false" aria-controls="findInfoPop"><svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/></svg></button><div id="findInfoPop" class="find-popover" hidden><fieldset id="findSourceChoices"><legend>SmartFind also searches</legend><label for="findUseMagnet"><input id="findUseMagnet" type="checkbox" checked> Magnet catalogues</label><label for="findUseYoutube"><input id="findUseYoutube" type="checkbox" checked> YouTube</label></fieldset><p id="smartFindHint" class="field-hint">SmartFind searches shared libraries, configured torrent catalogues and YouTube in parallel. Find does the same by itself when you stop typing for a second, unless automatic search is switched off for this room. These searches send your words to those providers. Links, and filters such as artist:name, are not sent. Suggestions may send 3 or more typed characters to Wikidata while online title lookup is on.</p><p id="magnetAvailability" class="field-hint" hidden>Checking magnet search availability…</p><p id="youtubeAvailability" class="field-hint" hidden>Checking YouTube search availability…</p></div></div>
</div>
<p id="findOnlineStatus" role="status" aria-live="polite" hidden></p>
<button id="findRefresh" class="secondary" type="button" hidden>Refresh this page</button>
<p id="findDownloadNote" class="field-hint" hidden><span id="findDownloadText"></span> <button id="findDownloadWhy" type="button" class="tiny secondary">Why?</button></p>
<div class="find-results-head"><h3>In your shared libraries</h3><button id="findReset" class="tiny secondary" type="button" hidden>Reset filters</button></div>
<p id="findStatus" class="muted" role="status" aria-live="polite"></p><div id="findEmpty"><div class="quick-links"><a href="#libraries" id="findBrowse" data-entry-action="true">Browse shared libraries</a><a href="#uploadCard" data-entry-action="true">Add your own files</a><a href="#linkAcquisition" data-entry-action="true">Paste a video link</a><button id="findPlaylistOpen" type="button" data-entry-action="true" title="Why use it: play an M3U, PLS or XSPF playlist you already have. Its entries are matched by file name to the shared library; nothing is uploaded or downloaded.">Open a playlist file</button><input id="findPlaylistFile" type="file" accept=".m3u,.m3u8,.pls,.xspf" hidden tabindex="-1" aria-hidden="true"></div><section id="findRecent" aria-labelledby="findRecentHead" hidden><h3 id="findRecentHead">Recently added</h3><ul id="findRecentList" class="find-list" aria-labelledby="findRecentHead"></ul></section></div><div id="findResults" aria-label="House search results"></div>
<section id="magnetResultsPanel" aria-labelledby="magnetResultsHeading" hidden><h3 id="magnetResultsHeading">Magnet videos</h3><p id="magnetSearchStatus" class="sr-only" role="status" aria-live="polite"></p><p id="magnetLiveSummary" class="field-hint"></p><ul id="magnetResults" class="find-list" aria-label="Open torrent results"></ul></section>
<section id="youtubeResultsPanel" aria-labelledby="youtubeResultsHeading" hidden><h3 id="youtubeResultsHeading">YouTube</h3>
<p id="youtubeSearchStatus" role="status" aria-live="polite"></p>
<ul id="youtubeResults" class="find-list" aria-label="YouTube videos"></ul>
<button id="youtubeMore" type="button" class="secondary" hidden>More YouTube results</button>
<p id="youtubeEnd" class="field-hint" hidden></p></section>
<section id="findMusicPanel" aria-labelledby="findMusicHeading" hidden><h3 id="findMusicHeading" class="sr-only">Music</h3><ul id="findMusicResults" class="find-list find-rows" aria-label="Music downloads"></ul><div id="findMusicTitles" class="find-titles"></div><p id="findMusicNone" class="muted" hidden>No music found online.</p></section>
<section id="findBooksPanel" aria-labelledby="findBooksHeading" hidden><h3 id="findBooksHeading" class="sr-only">Books</h3><ul id="findBooksResults" class="find-list find-rows" aria-label="Book downloads"></ul><div id="findBooksTitles" class="find-titles"></div><p id="findBooksNone" class="muted" hidden>No books found online.</p></section>
<section id="findOnlineOffers" aria-label="Online viewing availability"><p id="findOnlineSummary" class="field-hint"></p><div id="findOnlineWatch" class="find-watch" role="group" aria-label="Where to watch"></div></section>
<!--SC_FIND_LISTS--><details id="libraries" class="help"><summary>Browse libraries on the network</summary><button id="libRefresh" type="button" class="tiny secondary">Refresh shared libraries</button><p id="libStatus" class="field-hint" role="status" aria-live="polite"></p><div id="libBody" class="muted">Loading libraries...</div></details>
<details class="help"><summary>How search and availability work</summary><div class="help-body"><p>Search finds films and music on the SmoothCast computers in your home. <strong>Available now</strong> limits results to items that can currently be reached; a computer that is switched off may come back later.</p><p><strong>Books</strong> and <strong>Audiobooks</strong> show titles known from an online catalogue, with a link to their page there. Shared libraries do not list books, and SmoothCast cannot open or play these titles.</p><p>Use a house result to add it to Up Next, or select <strong>YouTube</strong> to search YouTube at once. Find also searches online when you stop typing for a second, unless automatic search is switched off for this room; SmartFind does not wait. YouTube results are downloaded and checked before they enter Up Next. If you have a file on your own device, use <a href="#uploadCard">Add files in Queue</a> instead.</p></div></details>
</section>
<section id="peoplePanel" aria-labelledby="peopleHeading"><div class="room-heading"><h2 id="peopleHeading" class="pane-title" tabindex="-1">Room</h2><span id="roomLive" class="room-live muted" role="status" aria-live="polite"></span></div>
<p class="section-desc">Who is here right now. This list updates by itself. <a href="#advancedPanel">Change your name in Settings</a>.</p>
<ul id="people" class="room-cards" aria-label="Who is in the room"></ul>
<p id="peopleEmpty" class="empty muted" hidden>Just you so far. Share the room link and people will appear here.</p>
<section id="roomRecentBox" aria-labelledby="roomRecentHeading"><h3 id="roomRecentHeading">Recent</h3><ol id="roomRecent" class="room-recent" aria-label="Recent room activity"></ol><p id="roomRecentEmpty" class="muted" hidden>Nothing has happened yet. Adds, votes and joins show up here.</p><a href="#localLivePanel">Full activity</a></section>
__SC_PEOPLE_ACCESS__
<!-- Survey slot (lane T, #3756): the network site survey renders into this empty container; Room never writes to it. -->
<div id="roomSurvey" class="room-survey" data-owner="site-survey"></div>
<details class="help"><summary>Who can see my name and actions?</summary><div class="help-body"><p>Your display name and activity such as joining, voting and queue changes can be seen by people in this shared room. Only you can change your display name. Addresses, PINs and file locations are never shown here.</p></div></details>
</section>
<section id="advancedPanel" aria-labelledby="roomSettingsHeading"><h2 id="roomSettingsHeading" class="pane-title" tabindex="-1">Settings</h2>__SC_SETTINGS_NAV__<div id="settingsYou" class="advanced-grid">
<section aria-labelledby="profileHeading"><h3 id="profileHeading">Your profile</h3><p class="field-hint">Your display name is shown to people in this room. Changing it does not change the room name.</p><form id="nameForm"><label for="displayName">Your display name</label><div class="actions"><input id="displayName" maxlength="40" autocomplete="nickname" aria-describedby="profileStatus" required><button id="saveDisplayName" class="secondary" type="submit">Update name</button></div><p id="profileStatus" class="field-hint" role="status" aria-live="polite"></p></form></section>
<section aria-labelledby="phoneHeading"><h3 id="phoneHeading">This browser only</h3>
<label class="host-setting" for="lockControls"><strong>Lock-screen controls</strong><input id="lockControls" type="checkbox" checked aria-describedby="lockControlsHelp"><span id="lockControlsHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: pause, skip and play from your phone's lock screen or headphone buttons without unlocking. Applies while this page is open.</span></label>
<label class="host-setting" for="keepScreenOn"><strong>Keep screen on</strong><input id="keepScreenOn" type="checkbox" aria-describedby="keepScreenOnHelp"><span id="keepScreenOnHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: stops the display sleeping while this device is your remote, for example an iPad on a stand. Your browser or device may not support it.</span></label>
<label class="host-setting" for="reduceMotion"><strong>Reduce motion</strong><input id="reduceMotion" type="checkbox" aria-describedby="reduceMotionHelp"><span id="reduceMotionHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: calms the splash, level meters and playhead animation if motion is uncomfortable or distracting. It never changes what plays.</span></label>
<h4>Playback jumps</h4>
<label class="host-setting" for="browserJumpBack"><strong>Short rewind</strong><select id="browserJumpBack" aria-describedby="browserJumpBackHelp"><option value="5">5 seconds</option><option value="10" selected>10 seconds</option><option value="15">15 seconds</option><option value="20">20 seconds</option><option value="30">30 seconds</option><option value="60">60 seconds</option></select><span id="browserJumpBackHelp" class="field-hint setting-tooltip" role="tooltip">Sets the short rewind button, Left arrow and media-key fallback on this browser. Why use it: replay missed dialogue or choose a larger jump for long recordings. Default: 10 seconds. Applies immediately; fixed 30-second controls and explicit OS offsets are unchanged.</span></label>
<label class="host-setting" for="browserJumpForward"><strong>Short fast-forward</strong><select id="browserJumpForward" aria-describedby="browserJumpForwardHelp"><option value="5">5 seconds</option><option value="10" selected>10 seconds</option><option value="15">15 seconds</option><option value="20">20 seconds</option><option value="30">30 seconds</option><option value="60">60 seconds</option></select><span id="browserJumpForwardHelp" class="field-hint setting-tooltip" role="tooltip">Sets the short forward button, Right arrow and media-key fallback on this browser. Why use it: skip a brief passage or move faster through long recordings. Default: 10 seconds. Applies immediately; fixed 30-second controls and explicit OS offsets are unchanged.</span></label>
<p id="browserJumpStatus" class="field-hint" role="status" aria-live="polite"></p>
<p id="remoteDimHint" role="status" hidden>Your browser may still dim the screen. For an iPad on a stand, turn on Guided Access in its Settings to keep it awake.</p>
</section>
<section aria-labelledby="roomNameHeading"><h3 id="roomNameHeading">Shared room</h3>
<form id="roomNameForm" hidden><label for="roomNameInput">Room name</label><p class="field-hint">This name appears to everyone in the room. Rename is available only in a browser on the computer running SmoothCast.</p><div class="actions"><input id="roomNameInput" maxlength="40" autocomplete="off" aria-describedby="roomNameStatus" required><button id="saveRoomName" class="secondary" type="submit">Save room name</button></div><p id="roomNameStatus" class="field-hint" role="status" aria-live="polite"></p></form>
<section aria-labelledby="musicHeading"><h3 id="musicHeading">Shared room audio</h3>
<label class="host-setting" for="musicAutogain"><strong>Normalise audio-only tracks</strong><input id="musicAutogain" type="checkbox" aria-describedby="musicAutogainHelp"><span id="musicAutogainHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: evens out big volume differences between songs so you are not adjusting volume. Existing programme or album normalisation takes precedence.</span></label>
<details class="help"><summary>Audio normalisation details</summary><div class="help-body"><p>Targets -16 LUFS with a -1.5 dBTP true-peak ceiling. This applies to music and other audio-only playback when the SmoothCast computer supports it.</p></div></details>
</section>
</section></div>
<section id="hostHttps" aria-labelledby="hostHttpsHeading" hidden><h3 id="hostHttpsHeading">HTTPS</h3><p id="hostHttpsLine"></p></section>
<section id="hostStorageReadout" aria-labelledby="hostStorageHeading" hidden><h3 id="hostStorageHeading">Upload storage on this computer</h3><p>New room uploads are saved in <code id="hostStoragePath"></code>.</p></section><section id="hostAccessRecovery" aria-labelledby="hostAccessHeading" hidden><h3 id="hostAccessHeading">Host settings are locked in this guest session</h3><p class="field-hint">Host access is granted only to a browser recognised on this room's computer. If this connection is not recognised, check which SmoothCast node is serving the room.</p><p id="hostAccessLocal" hidden class="field-hint">This connection is not recognised as local to this node. Open the installed application on the room host; no redirect is required.</p><form id="hostAccessLogin" hidden><p class="field-hint">This computer is recognised. Sign in again to recover host access. This reloads this tab and may stop browser-local playback; room playback is not stopped.</p><label id="hostAccessPinLabel" for="hostAccessPin">House PIN</label><input id="hostAccessPin" type="password" autocomplete="off" inputmode="numeric" maxlength="12"><button id="hostAccessSubmit" type="submit" class="secondary">Unlock host settings</button><p id="hostAccessStatus" role="status" class="field-hint"></p></form></section><p class="preference-note">Every desktop Preference is available to the room host; guests see this read-only map. Host file locations stay on the computer.</p><div class="preference-catalog">__SC_SETTINGS_CATALOG__</div><p class="settings-egg" style="margin:var(--sc-space-lg) 0 0;text-align:right;font-size:.85rem;opacity:.7"><a id="superQuizLink" href="/superquiz/" target="_blank" rel="noopener" title="A quiz for the room. Solo, round the table, or everyone on this Wi-Fi.">SuperQuiz?...</a></p></section>
<section id="meshPanel" aria-labelledby="meshTitle"><h2 id="meshTitle" class="pane-title" tabindex="-1">Mesh</h2><p class="section-desc">Live room and network activity, transfers, playback targets, connected computers and mesh health in one place.</p><p id="meshAvailability" class="field-hint" role="status">Checking mesh availability…</p><section id="meshExternalBox" hidden aria-labelledby="meshExternalHeading"><h3 id="meshExternalHeading">On your TVs and speakers</h3><ul id="meshExternalRows" aria-label="Observed external devices, not SmoothCast nodes"></ul><p class="field-hint">Reported by each receiver itself. Network traffic is not measured.</p></section><!--SC_SCREENS_PANEL--><!--SC_NETWORK_PANEL--><section id="localLivePanel" aria-labelledby="localLiveHeading"><h2 id="localLiveHeading" tabindex="-1">This room · live activity</h2><p class="section-desc">Local activity remains available even when the mesh service is offline.</p><div class="advanced-grid"><section aria-labelledby="livePlaybackHeading"><h3 id="livePlaybackHeading">Current playback</h3><p id="liveRoomTarget">TV or speaker status unavailable</p><p id="liveRoomPlayback">Playback state unavailable</p><div class="quick-links"><a href="#playback">Playback controls</a><a href="#queuePanel">Shared queue</a><a href="#uploadCard">Transfer monitor</a></div></section><section aria-label="Recent room activity"><h3 style="margin:18px 0 8px;font-size:1rem">Recent activity</h3><label for="activityFilter" class="muted">Show</label> <select id="activityFilter" aria-controls="activity"><option value="all">Everything</option><option value="playback">Playback</option><option value="queue">Up Next</option><option value="people">Room</option><option value="problems">Problems</option></select><p id="activityEmpty" class="muted" hidden>Nothing here yet for this filter.</p><div id="activity" class="activity" role="log" aria-live="polite" aria-relevant="additions" aria-label="Room activity"></div></section><section aria-labelledby="peerHeading"><h3 id="peerHeading">Other SmoothCast computers</h3><p class="section-desc">Open another SmoothCast computer's room to switch to it. It has its own House PIN and settings; seeing it here does not give you access.</p><ul id="peers"><li class="empty">No other SmoothCast computers found</li></ul></section>
<section id="networkActivity" aria-labelledby="networkHeading"><h3 id="networkHeading">On your network</h3><p class="section-desc">Shows what is playing on other TVs and speakers in your home, updated every 15 seconds. Nothing here controls them.</p><p id="networkActivitySummary" class="muted" role="status" aria-live="polite">Looking for other TVs and speakers…</p><ul id="networkActivityRows"><li>Nothing is playing on other TVs or speakers</li></ul></section>
</div><section id="meshStreamDiagnostics" aria-labelledby="meshStreamDiagnosticsHeading"><h3 id="meshStreamDiagnosticsHeading">Stream activity &amp; health</h3><div class="mesh-stream-grid">
<details id="streamHealth" class="help np-diagnostics" title="Inspect measured server throughput, latency, decoder evidence and recovery counts."><summary>Stream health</summary><div class="help-body">
<p class="field-hint">Recent measurements from the SmoothCast streaming server. Direct or external playback may not produce these measurements.</p>
<dl aria-label="Stream measurements">
<div class="row"><dt>Throughput</dt><dd id="healthThroughput">Not measured</dd></div>
<div class="row"><dt>HLS request latency</dt><dd id="healthLatency">Not measured</dd></div>
<div class="row"><dt>TV or speaker decoder</dt><dd id="healthDecoder">Not measured</dd></div>
<div class="row"><dt>Segments served / failed</dt><dd id="healthSegments">Not measured</dd></div>
<div class="row"><dt>Recoveries</dt><dd id="healthRecoveries">Not measured</dd></div>
</dl></div></details>
<details id="meshPlaybackActivity" class="help np-diagnostics"><summary>Playback activity</summary><ol id="activityLog" aria-label="Activity" aria-live="off"></ol></details>
</div></section></section><!--SC_MESH_DETAILS--></section></div>
<dialog id="shortcutsHelp" aria-labelledby="shortcutsHeading"><h2 id="shortcutsHeading">Keyboard shortcuts</h2><p>Available when you are not typing in a field.</p><ul id="shortcutsList"></ul><button id="shortcutsClose" type="button">Close</button></dialog></main>
<script>
__SC_PAGE_JS__

</script><!--SC_REDUCE_MOTION--><script>__SC_RELOAD_WHEN_BACK__</script></body></html>"""
_HTML_BUILT: str | None = None
_HTML_LOCK = threading.Lock()


def _page_template() -> str:
    """The assembled page template, built on first use rather than at import (#5675)."""
    global _HTML_BUILT
    if _HTML_BUILT is None:
        with _HTML_LOCK:
            if _HTML_BUILT is None:
                import magnet_sources
                import portal_button_tags
                import portal_float_transport
                import portal_live_subtitles
                import portal_karaoke_queue_js
                import portal_transcript_view
                template = (_HTML_RAW.replace("__SC_PAGE_JS__", portal_page_js.JS.strip("\n"))
                         # Its own classic script after the page script: same globals, separate source slice.
                         .replace("</script><!--SC_REDUCE_MOTION-->",
                                  "</script><script>" + portal_identify_panel.JS + "</script><script>" + portal_mix_project_ui.JS
                                  + "</script><script>" + portal_float_transport.JS
                                  + "</script><script>" + portal_button_tags.JS + "</script><!--SC_REDUCE_MOTION-->")
                         .replace("</header><main>", "</header>" + portal_float_transport.HTML + "<main>", 1)
                         .replace("<!--SC_IDENTIFY-->", portal_identify_panel.HTML)
                         .replace("__SC_PAGE_CSS__", portal_page_css.CSS.strip("\n") + portal_identify_panel.CSS + portal_mix_project_ui.CSS
                                  + portal_float_transport.CSS + portal_live_subtitles.CSS + portal_page_scale_css.CSS)
                         .replace("__SC_RELOAD_WHEN_BACK__", portal_update_reload.SCRIPT)
                         .replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
                         .replace("__SC_TRANSCRIPT_PANEL__", portal_transcript.panel_html())
                         .replace("__SC_LIVE_SUBTITLES__", portal_live_subtitles.line_html())
                         .replace("__SC_TRANSCRIPT_LINE__", portal_transcript.line_html())
                         .replace("__SC_TRANSCRIPT_OPEN__", portal_transcript_view.BUTTON)
                         .replace("__SC_TRANSCRIPT_VIEW__", portal_transcript_view.DIALOG)
                         .replace("__SC_SETTINGS_NAV__", settings_catalog.settings_jump_html())
                         .replace("__SC_SETTINGS_CATALOG__", settings_catalog.web_overview_html() + magnet_sources.panel_html()
                                  + portal_room_access.panel_html() + portal_host_receivers.panel_html()
                                  + portal_find_watch.panel_html())
                         .replace("<!--SC_FIND_LISTS-->", magnet_sources.find_lists_html())
                         .replace("__SC_MAGNET_SCRIPT__", magnet_sources.settings_script())
                         .replace("__SC_PEOPLE_ACCESS__", portal_room_access.people_html())
                         .replace("__SC_LIVE_POSTER__", portal_live_poster.panel_html() + portal_toasts.panel_html())
                         .replace("__SC_LOCAL_PREVIEW__", portal_local_preview.panel_html())
                         .replace("__SC_LIVE_TONE__", portal_audio_panel.live_tone_html())
                         .replace("__SC_OPEN_LOCAL_BUTTON__", portal_open_local.BUTTON)
                         .replace("__SC_OPEN_LOCAL__", portal_open_local.panel_html())
                         .replace("<!--SC_REDUCE_MOTION-->", portal_reduce_motion.panel_html() + portal_karaoke_queue_js.HTML)
                         .replace("__SC_ROOM_NAV__", ui_tokens.web_room_nav_html())
                         .replace("__SC_PROJECT_PANEL__", portal_mix_project_ui.HTML)
                         .replace("__SC_ROOM_GLANCE__", ui_tokens.web_glance_html())
                         .replace("__SC_TAGLINE__", smoothcast_assets.TAGLINE)
                         .replace("__SC_BOOT_SCENE__", portal_brand_scene.city_svg("boot"))
                         .replace("__SC_HEADER_SCENE__", portal_brand_scene.city_svg("header"))
                         .replace("__SC_BOOT_BRAND__", smoothcast_assets.brand_svg("scBoot"))
                         .replace("__SC_HEADER_BRAND__", smoothcast_assets.brand_svg()))
                _HTML_BUILT = ui_scale.snap_page(template)  # one spacing/type/radius scale
    return _HTML_BUILT

portal_page_template.register(_page_template)


def __getattr__(name: str):
    if name == "_HTML":
        return _page_template()
    if name in ("link_acquisition", "magnet_sources", "portal_float_transport", "youtube_order"):
        return __import__(name)  # deferred (#9517), still readable as portal.<name>
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
