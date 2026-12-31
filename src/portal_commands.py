"""Validated, fenced and idempotent LAN control commands.

The LAN portal accepts a bounded mutation envelope from each client.  Commands
are serialized through one dispatcher, de-duplicated per authenticated participant and client request id and
fenced to the media generation they were created against.  This module is
deliberately GTK-free so the state machine and HTTP integration can be tested
without a display.

Bounds: command ids are 1-128 characters, client ids 1-64 characters, sessions
are 32 lowercase hex characters, revisions are non-negative 64-bit integers and
payloads are at most 16 JSON values.  Completed receipts live for 120 seconds
and at most 512 are retained per dispatcher.  At most 64 commands are admitted
at once and only one is applied at a time.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import guest_messages
import volume_ceiling
import hashlib
import json
import re
import secrets
import threading
import time
from typing import Callable

import action_state
import actions
import ab_repeat_marks
import audio_delay
import portal_track_choices
import command_receipt
import command_trace
import portal_command_ack
import picture_adjustments
import settings
import subtitle_delay

ACTIONS = actions.ENVELOPE_ACTIONS
CLIENT_ID_MAX = 64
COMMAND_ID_MAX = 128
SESSION_HEX_LENGTH = 32
REVISION_MAX = 2**63 - 1
MAX_PAYLOAD_VALUES = 16
COMMAND_TTL_SECONDS = 120.0
COMMAND_CACHE_CAPACITY = 512
COMMAND_QUEUE_CAPACITY = 64
COMMAND_WAIT_SECONDS = 5.0

_TOKEN = re.compile(r"[A-Za-z0-9:_.-]{1,128}\Z")
_SESSION = re.compile(r"[0-9a-f]{32}\Z")


class CommandError(Exception):
    """A safe command rejection carrying the current fence position."""

    def __init__(self, status: int, message: str, *, revision: int | None = None,
                 session_id: str | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.revision = revision
        self.session_id = session_id
        self.code = code


@dataclass(frozen=True)
class MutationEnvelope:
    """One bounded, replay-safe remote mutation."""

    client_id: str
    command_id: str
    expected_session_id: str
    expected_revision: int
    action: str
    payload: dict

    def fingerprint(self) -> str:
        """Return a stable digest of every field that changes the effect."""
        canonical = json.dumps({
            "client_id": self.client_id,
            "command_id": self.command_id,
            "expected_session_id": self.expected_session_id,
            "expected_revision": self.expected_revision,
            "action": self.action,
            "payload": self.payload,
        }, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CommandReceipt:
    """The durable result returned for a command id."""

    command_id: str
    session_id: str
    revision: int
    message: str


@dataclass
class _Entry:
    fingerprint: str
    created: float
    completed: bool = False
    receipt: CommandReceipt | None = None
    error: CommandError | None = None
    event: threading.Event = field(default_factory=threading.Event)


def _token(value: object, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise CommandError(400, f"{name} is invalid")
    if _TOKEN.fullmatch(value) is None:
        raise CommandError(400, f"{name} is invalid")
    return value


def _payload(action: str, value: object) -> dict:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise CommandError(400, "payload must be a JSON object")
    if len(value) > MAX_PAYLOAD_VALUES:
        raise CommandError(400, "payload is too large")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        raise CommandError(400, "payload must contain JSON values") from None
    if action == "seek":
        position = value.get("value")
        if isinstance(position, bool) or not isinstance(position, (int, float)):
            raise CommandError(400, "Seek position must be a number")
        # Check bounds before converting: an oversized JSON integer can
        # overflow float(), and a NaN fails the chained comparison.
        if not 0 <= position <= 24 * 60 * 60:
            raise CommandError(400, guest_messages.SEEK_OUT_OF_RANGE)
        return {"value": float(position)}
    if action == "recover":
        token = value.get("token")
        if type(token) is not int or not 0 < token < 2**31:
            raise CommandError(400, "Recovery token is invalid")
        return {"token": token}
    if action == "volume":
        level = value.get("value")
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 100:
            raise CommandError(400, "Volume must be from 0 to 100")
        return {"value": level}
    if action == "audio_track":
        track_id = value.get("track_id")
        if not isinstance(track_id, str) or not (
                track_id == "off" or re.fullmatch(r"t[0-9a-f]{12}", track_id)):
            raise CommandError(400, "Audio track selection is invalid")
        return {"track_id": track_id}
    if action == "subtitle_track":
        track_id = value.get("track_id")
        if not isinstance(track_id, str) or not (
                track_id == "off" or re.fullmatch(r"t[0-9a-f]{12}", track_id)):
            raise CommandError(400, "Subtitle track selection is invalid")
        return {"track_id": track_id}
    if action == "picture":
        if value.get("reset") is True:
            return {"reset": True}
        key = value.get("key")
        setting = value.get("value")
        if not isinstance(key, str) or key not in picture_adjustments.DEFAULTS:
            raise CommandError(400, "Unknown picture setting")
        if isinstance(setting, bool) or not isinstance(setting, (int, float)):
            raise CommandError(400, "Picture value must be a number")
        low, high = picture_adjustments.BOUNDS[key]
        # Compare before float(): an oversized JSON integer overflows float().
        if not low <= setting <= high:
            raise CommandError(400, "Picture value is out of range")
        return {"key": key, "value": float(setting)}
    if action == "subtitle_delay":
        direction = value.get("value")
        if type(direction) is not int or abs(direction) > subtitle_delay.MOST_STEPS:
            raise CommandError(400, "Subtitle timing requires earlier, later or reset")
        return {"value": direction}
    if action == "subtitle_toggle" and value:  # explicit captions on/off (#9530)
        if set(value) != {"value"} or type(value["value"]) is not bool:
            raise CommandError(400, "Captions must be on or off")
        return {"value": value["value"]}
    if action == "audio_delay":
        direction = value.get("value")
        if type(direction) is not int or direction not in (-1, 0, 1):
            raise CommandError(400, "Audio timing requires earlier, later or reset")
        return {"value": direction}
    if action == "ab_repeat":
        operation = value.get("op")
        if operation not in ab_repeat_marks.OPS or set(value) != {"op"}:
            raise CommandError(400, "A–B loop requires mark_a, mark_b or clear")
        return {"op": operation}
    if action == "music_autogain":
        if type(value.get("value")) is not bool:
            raise CommandError(400, "Music autogain must be on or off")
        return {"value": value["value"]}
    if value:
        raise CommandError(400, "This action does not accept a payload")
    return {}


def parse_envelope(body: object) -> MutationEnvelope | None:
    """Validate an envelope, or return ``None`` for the legacy solo request."""
    if not isinstance(body, dict):
        raise CommandError(400, "Request must be a JSON object")
    keys = set(body)
    envelope_keys = {"client_id", "command_id", "expected_session_id", "expected_revision"}
    present = envelope_keys & keys
    if not present:
        return None
    if present != envelope_keys:
        raise CommandError(400, "Incomplete command envelope")
    if keys - envelope_keys - {"action", "payload"}:
        raise CommandError(400, "Unsupported command field")
    action = body.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise CommandError(400, "Unsupported action")
    session_id = body.get("expected_session_id")
    if not isinstance(session_id, str) or _SESSION.fullmatch(session_id) is None:
        raise CommandError(400, "expected_session_id is invalid")
    revision = body.get("expected_revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or not 0 <= revision <= REVISION_MAX:
        raise CommandError(400, "expected_revision is invalid")
    return MutationEnvelope(
        client_id=_token(body.get("client_id"), "client_id", CLIENT_ID_MAX),
        command_id=_token(body.get("command_id"), "command_id", COMMAND_ID_MAX),
        expected_session_id=session_id,
        expected_revision=revision,
        action=action,
        payload=_payload(action, body.get("payload")),
    )


def legacy_envelope(body: object, fence: "CommandFence", *, client_id: str) -> MutationEnvelope:
    """Build an envelope for the existing solo PIN request shape."""
    if not isinstance(body, dict):
        raise CommandError(400, "Request must be a JSON object")
    action = body.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise CommandError(400, "Unsupported action")
    payload = _payload(action, {key: value for key, value in body.items() if key != "action"})
    session_id, revision, _owner = fence.snapshot()
    return MutationEnvelope(
        client_id=_token(client_id, "client_id", CLIENT_ID_MAX),
        command_id=secrets.token_hex(16),
        expected_session_id=session_id,
        expected_revision=revision,
        action=action,
        payload=payload,
    )


class CommandFence:
    """Opaque media-generation fence shared by the portal and the GUI."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 session_id: str | None = None,
                 generation: Callable[[], object] | None = None,
                 owner: Callable[[], str] | None = None) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._session_id = session_id or secrets.token_hex(16)
        self._revision = 0
        self._owner = ""
        self._generation = generation
        self._generation_value = generation() if generation is not None else None
        self._owner_provider = owner

    def _refresh_locked(self) -> None:
        changed = False
        if self._generation is not None:
            current = self._generation()
            if current != self._generation_value:
                self._generation_value = current
                changed = True
        if self._owner_provider is not None:
            current_owner = self._owner_provider()
            if current_owner != self._owner:
                self._owner = current_owner
                changed = True
        if changed:
            self._session_id = secrets.token_hex(16)
            self._revision += 1

    def snapshot(self) -> tuple[str, int, str]:
        with self._lock:
            self._refresh_locked()
            return self._session_id, self._revision, self._owner

    def rotate(self, *, owner: str = "") -> tuple[str, int, str]:
        """Start a new generation after a handoff, stop or device change."""
        with self._lock:
            self._session_id = secrets.token_hex(16)
            self._revision += 1
            self._owner = owner
            if self._generation is not None:
                self._generation_value = self._generation()
            return self._session_id, self._revision, self._owner

    def check(self, expected_session_id: str, expected_revision: int,
              *, owner: str | None = None) -> None:
        """Reject stale or foreign commands immediately before effects."""
        with self._lock:
            self._refresh_locked()
            stale = (expected_session_id != self._session_id
                     or expected_revision != self._revision)
            foreign = bool(owner is not None and self._owner and owner != self._owner)
            if stale or foreign:
                raise CommandError(
                    409, "Playback changed before your command. Refresh the room and retry.",
                    revision=self._revision, session_id=self._session_id,
                    code="cast.playback_changed")


class ParticipantRateLimiter:
    """Bounded, thread-safe token buckets per authenticated room identity.

    Route classes: read (16 burst, 4/s), mutation (12, 6/s), suggest (12, 6/s), view (16, 6/s) and upload
    (40, 20/s). Uploads have a higher ceiling so 2 MiB chunks do not
    needlessly stall ordinary phones. Buckets are LRU-bounded to 512.
    """

    DEFAULT_LIMITS = {
        "read": (16.0, 4.0),
        "suggest": (12.0, 6.0),  # type-ahead must not starve status reads (#8909)
        "mutation": (12.0, 6.0),
        "view": (16.0, 6.0),  # pane reads: not the status-poll or the change budget
        "upload": (40.0, 20.0),
    }

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 limits: dict[str, tuple[float, float]] | None = None,
                 max_buckets: int = 512) -> None:
        self._clock = clock
        self._limits = dict(limits or self.DEFAULT_LIMITS)
        if max_buckets < 1 or any(cap < 1 or rate <= 0
                                   for cap, rate in self._limits.values()):
            raise ValueError("rate limit parameters must be positive")
        self._max_buckets = max_buckets
        self._lock = threading.Lock()
        self._buckets: OrderedDict[tuple[str, str], tuple[float, float]] = OrderedDict()

    def retry_after(self, participant_id: str, route_class: str, cost: int = 1,
                    *, spend: bool = True) -> float:
        """Consume ``cost`` tokens or none; return required delay in seconds (0 = allowed)."""
        capacity, rate = self._limits[route_class]
        now = self._clock()
        key = (participant_id, route_class)
        with self._lock:
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + max(0.0, now - last) * rate)
            retry = 0.0 if tokens >= cost else (cost - tokens) / rate
            if spend and not retry:
                tokens -= cost
            self._buckets[key] = (tokens, now)
            self._buckets.move_to_end(key)
            while len(self._buckets) > self._max_buckets:
                self._buckets.popitem(last=False)
            return retry

    def wait(self, participant_id: str, route_class: str, cost: int, cancelled, sleep) -> None:
        """Sleep, about 2 s at most, until ``cost`` tokens are there; spends nothing.

        A newer request cancels the wait, so the one nobody superseded (the
        finished word of a type-ahead) is the one still answered (#9297).
        """
        for _ in range(20):
            if cancelled() or not self.retry_after(participant_id, route_class, cost, spend=False):
                return
            sleep(0.1)


class CommandDispatcher:
    """One bounded serial dispatcher with per-client request-id replay."""

    def __init__(self, apply: Callable[[MutationEnvelope], CommandReceipt], *,
                 fence: CommandFence, clock: Callable[[], float] = time.monotonic,
                 ttl: float = COMMAND_TTL_SECONDS,
                 capacity: int = COMMAND_CACHE_CAPACITY,
                 queue_capacity: int = COMMAND_QUEUE_CAPACITY,
                 wait_seconds: float = COMMAND_WAIT_SECONDS,
                 per_client_cap: int = 2,
                 ack: portal_command_ack.PortalCommandAck | None = None) -> None:
        self._apply = apply
        self._ack = ack
        self.fence = fence
        self._clock = clock
        self._ttl = ttl
        self._capacity = capacity
        self._wait_seconds = wait_seconds
        self._lock = threading.Lock()
        self._execute_lock = threading.Lock()
        if per_client_cap < 1:
            raise ValueError("per-client command cap must be positive")
        self._per_client_cap = per_client_cap
        self._client_pending: dict[str, int] = {}
        self._slots = threading.BoundedSemaphore(queue_capacity)
        self._cache: OrderedDict[tuple[str | None, str, str], _Entry] = OrderedDict()
        self._closed = False

    def execute(self, envelope: MutationEnvelope, *,
                participant_key: str | None = None) -> CommandReceipt:
        """Correlate the request without exposing the client command ID."""
        with command_trace.scope("portal", envelope.action,
                                 command_id=envelope.command_id,
                                 client_id=envelope.client_id):
            return self._execute(envelope, participant_key=participant_key)

    def _execute(self, envelope: MutationEnvelope, *,
                 participant_key: str | None = None) -> CommandReceipt:
        """Apply once; bound competing requests per authenticated participant."""
        # Client IDs are supplied by browsers; they are not authentication.
        # Scope cached successes, errors and in-flight duplicates to the caller.
        key = (participant_key, envelope.client_id, envelope.command_id)
        owner = participant_key or envelope.client_id
        fingerprint = envelope.fingerprint()
        with self._lock:
            if self._closed:
                raise CommandError(503, "SmoothCast is shutting down", code="app.shutting_down")
            self._prune_locked()
            entry = self._cache.get(key)
            if entry is not None:
                if entry.fingerprint != fingerprint:
                    raise CommandError(
                        409, "Command ID was already used with different data",
                        revision=self.fence.snapshot()[1])
                self._cache.move_to_end(key)
                if entry.completed:
                    return self._replay(entry)
                waiter = entry
            else:
                if self._client_pending.get(owner, 0) >= self._per_client_cap:
                    raise CommandError(429, "Too many commands; try again shortly",
                                       code="room.rate_limited")
                waiter = None
                entry = _Entry(fingerprint=fingerprint, created=self._clock())
                self._client_pending[owner] = self._client_pending.get(owner, 0) + 1
                self._cache[key] = entry
                self._cache.move_to_end(key)
                self._evict_locked()
        if waiter is not None:
            if not waiter.event.wait(self._wait_seconds):
                raise CommandError(503, "SmoothCast did not respond in time",
                                   revision=self.fence.snapshot()[1])
            return self._replay(waiter)
        if not self._slots.acquire(blocking=False):
            error = CommandError(503, "Too many commands are waiting; try again",
                                 revision=self.fence.snapshot()[1])
            with self._lock:
                self._cache.pop(key, None)
                self._client_pending[owner] -= 1
                if not self._client_pending[owner]:
                    self._client_pending.pop(owner, None)
                entry.error = error
                entry.completed = True
                entry.event.set()
            raise error
        try:
            with self._execute_lock:
                receipt = self._journaled_apply(envelope, participant_key, fingerprint)
        except CommandError as exc:
            with self._lock:
                entry.error = exc
                entry.completed = True
                entry.event.set()
            raise
        except Exception as exc:  # noqa: BLE001 - any dispatch failure becomes a 503 command error
            error = CommandError(503, "SmoothCast could not accept that command. Retry the action.",
                                 revision=self.fence.snapshot()[1], code="internal.unexpected")
            with self._lock:
                entry.error = error
                entry.completed = True
                entry.event.set()
            raise error from exc
        else:
            with self._lock:
                entry.receipt = receipt
                entry.completed = True
                entry.event.set()
            return receipt
        finally:
            self._slots.release()
            with self._lock:
                self._client_pending[owner] -= 1
                if not self._client_pending[owner]:
                    self._client_pending.pop(owner, None)

    def _journaled_apply(self, envelope: MutationEnvelope, participant_key: str | None,
                         fingerprint: str) -> CommandReceipt:
        """Run ``apply``; with a journal, record before and ack only after it committed."""
        ack = self._ack
        if ack is None:
            receipt = self._apply(envelope)
            if not isinstance(receipt, CommandReceipt):
                raise CommandError(500, "Command did not return a receipt")
            return receipt
        ids = (participant_key, envelope.client_id, envelope.command_id)
        state, row = ack.begin(*ids, envelope.action, fingerprint)
        revision = self.fence.snapshot()[1]
        if state == portal_command_ack.CONFLICT:
            raise CommandError(409, "Command ID was already used with different data", revision=revision)
        if state == portal_command_ack.IN_FLIGHT:
            raise CommandError(503, "Command is still running", revision=revision)
        if state == portal_command_ack.REPLAY:
            session_id, original, message = portal_command_ack.receipt_parts(row)
            if row["status"] == command_receipt.CONFIRMED:
                return CommandReceipt(envelope.command_id, session_id or envelope.expected_session_id,
                                      revision if original is None else original, message)
            raise CommandError(409, message or "Command did not complete; send it again with a new ID",
                               revision=revision, code="command.not_confirmed")
        committed = False
        try:
            receipt = self._apply(envelope)
            if not isinstance(receipt, CommandReceipt):
                raise CommandError(500, "Command did not return a receipt")
            committed = ack.commit(*ids, receipt.message, session_id=receipt.session_id,
                                   revision=receipt.revision)
            return receipt
        finally:
            if not committed:  # any raise path: the effect is not confirmed
                ack.fail(*ids, "command failed")

    def close(self) -> None:
        """Stop accepting work and release any waiting duplicate."""
        with self._lock:
            self._closed = True
            for entry in self._cache.values():
                if not entry.completed:
                    entry.error = CommandError(503, "SmoothCast is shutting down", code="app.shutting_down")
                    entry.completed = True
                    entry.event.set()
            self._cache.clear()

    @staticmethod
    def _replay(entry: _Entry) -> CommandReceipt:
        if entry.error is not None:
            error = entry.error
            raise CommandError(error.status, error.message,
                               revision=error.revision, session_id=error.session_id,
                               code=error.code)
        if entry.receipt is None:
            raise CommandError(503, "Command result is unavailable")
        return entry.receipt

    def _prune_locked(self) -> None:
        now = self._clock()
        for key, entry in list(self._cache.items()):
            if entry.completed and now - entry.created >= self._ttl:
                self._cache.pop(key, None)

    def _evict_locked(self) -> None:
        while len(self._cache) > self._capacity:
            for key, entry in self._cache.items():
                if entry.completed:
                    self._cache.pop(key, None)
                    break
            else:
                break


def precheck(controller: object, fence: CommandFence | None,
             envelope: MutationEnvelope) -> None:
    """Reject stale or foreign commands before marshalling to the GUI thread."""
    if getattr(controller, "_closing", False):
        raise CommandError(503, "SmoothCast is shutting down", code="app.shutting_down")
    if fence is None:
        raise CommandError(503, "The LAN portal is not ready")
    fence.check(envelope.expected_session_id, envelope.expected_revision,
                owner=controller._device())
    command_trace.stage("fenced")


def subtitle_capabilities(controller) -> tuple[bool, bool]:
    session = controller.session
    state = getattr(session, "state", None)
    if state is None or controller.busy or controller.external:
        return False, False
    has_sidecar = bool(state.subs)
    can_delay = has_sidecar or state.embedded_subtitle_index >= 0
    can_toggle = has_sidecar and not state.burn_subs and session.mode != "dlna"
    return can_delay, can_toggle


def audio_delay_target(controller) -> str:
    """The film a lip-sync nudge belongs to: the live session, else the selected media."""
    state = getattr(getattr(controller, "session", None), "state", None)
    candidates = (getattr(state, "file", ""),
                  getattr(getattr(controller, "media", None), "path", ""),
                  getattr(controller, "_preview_path", ""))
    return next((str(item) for item in candidates if item), "")


def audio_sync_capabilities(controller) -> tuple[bool, int]:
    """(can nudge lip-sync now, per-film delay in ms for the film in hand)."""
    path = audio_delay_target(controller)
    can = action_state.can_adjust_audio_delay(
        controller.session, controller.external, controller.busy,
        getattr(controller, "media", None))
    default = settings.AudioSettings.from_config(controller.cfg).audio_sync_ms
    return bool(can and path), (audio_delay.get(controller.cfg, path, default) if path else 0)


def run_mutation(controller: object, fence: CommandFence,
                 envelope: MutationEnvelope) -> CommandReceipt:
    """Check the fence and apply one action on the controller's own thread."""
    if getattr(controller, "_closing", False):
        raise CommandError(503, "SmoothCast is shutting down", code="app.shutting_down")
    fence.check(envelope.expected_session_id, envelope.expected_revision,
                owner=controller._device())
    command_trace.stage("fenced")
    revision = fence.snapshot()[1]
    action = envelope.action
    dlna_cancel = getattr(controller, "_dlna_cancel", None)
    restart_pending = getattr(controller, "_restart_token", None) is not None
    if getattr(controller, "busy", False) and not (
            action == "stop" and (dlna_cancel is not None or restart_pending)):
        raise CommandError(409, "SmoothCast is finishing another command",
                           revision=revision, code="cast.command_in_progress")
    command_trace.stage("dispatched")
    # Preconditions come from controller state, never from the desktop's GTK
    # widget sensitivity: a stale control must not reject a remote command.
    preview_path = getattr(controller, "_preview_path", None)
    if action == "play_pause":
        if not action_state.can_play_pause(controller.device_state, controller.session,
                                           controller.external, preview_path, controller.busy):
            raise CommandError(409, "Playback is not available right now", revision=revision)
        controller.toggle_play()
        message = "Playback command sent; the dashboard will refresh with the TV or speaker's state."
    elif action == "stop":
        if not action_state.can_stop(controller.device_state, controller.session,
                                     controller.external, preview_path, controller.busy,
                                     dlna_cancel, restart_pending=restart_pending):
            raise CommandError(409, "Nothing SmoothCast can stop right now", revision=revision)
        controller.stop_stream()
        message = "Stop requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "seek":
        if not action_state.can_seek(controller.session, controller.external,
                                     controller.tracker.known, controller.busy,
                                     controller.tracker.duration):
            raise CommandError(409, "Seeking is not available for this stream", revision=revision)
        controller.seek_to(envelope.payload["value"])
        message = "Seek requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "volume":
        if not action_state.can_volume(controller.device_state,
                                       controller._volume_control_available()):
            raise CommandError(409, "This TV or speaker's volume is unavailable", revision=revision)
        value = envelope.payload["value"]
        if envelope.payload.get("guest"):
            value = volume_ceiling.guest_percent(value, round(controller.volume_scale.get_value()))
            if value is None:
                raise CommandError(409, guest_messages.GUEST_VOLUME_LIMITED, revision=revision)
        controller.volume_scale.set_value(value)
        message = "Volume change requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "mute":
        if not action_state.can_volume(controller.device_state,
                                       controller._volume_control_available()):
            raise CommandError(409, "This TV or speaker's mute is unavailable", revision=revision)
        controller.toggle_mute()
        message = "Mute change requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "audio_track":
        media = getattr(controller, "media", None)
        can_change = action_state.can_select_audio_track(
            controller.session, controller.external, controller.busy, media)
        state = getattr(getattr(controller, "session", None), "state", None)
        media_matches = bool(media is not None and state is not None
                             and str(getattr(media, "path", "")) == state.file)
        index, reason = portal_track_choices.resolve_choice(
            media, media_matches, media_key=str(getattr(media, "path", "")),
            generation=envelope.expected_session_id, kind="audio",
            requested=envelope.payload["track_id"], can_change=can_change)
        if index == -1:
            raise CommandError(409, reason or "Audio-track selection is unavailable for this playback",
                               revision=revision)
        if not controller._apply_audio_track_choice(-1 if index is None else index):
            raise CommandError(409, "Audio-track selection is unavailable for this playback",
                               revision=revision)
        message = "Soundtrack change requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "subtitle_track":
        media = getattr(controller, "media", None)
        can_change = action_state.can_select_subtitle_track(
            controller.session, controller.external, controller.busy, media)
        state = getattr(getattr(controller, "session", None), "state", None)
        media_matches = bool(media is not None and state is not None
                             and str(getattr(media, "path", "")) == state.file)
        index, reason = portal_track_choices.resolve_choice(
            media, media_matches, media_key=str(getattr(media, "path", "")),
            generation=envelope.expected_session_id, kind="subtitle",
            requested=envelope.payload["track_id"], can_change=can_change)
        if index == -1:
            raise CommandError(409, reason or "Subtitle-track selection is unavailable for this playback",
                               revision=revision)
        if not controller._apply_subtitle_track_choice(-1 if index is None else index):
            raise CommandError(409, "Subtitle-track selection is unavailable for this playback",
                               revision=revision)
        message = "Subtitle-track change requested; the dashboard will refresh with the TV or speaker's state."
    elif action == "picture":
        media = getattr(controller, "media", None)
        if not action_state.can_adjust_picture(
                controller.session, controller.external, controller.busy, media):
            raise CommandError(409, "Picture adjustment is unavailable for this playback",
                               revision=revision)
        if envelope.payload.get("reset"):
            import av_picture_choice
            applied = av_picture_choice.reset_picture(controller)
        else:
            applied = controller._apply_picture_choice(
                envelope.payload["key"], envelope.payload["value"])
        if not applied:
            raise CommandError(409, "Picture adjustment is unavailable for this playback",
                               revision=revision)
        message = "Picture change requested; the dashboard will refresh with the TV or speaker's state."
    elif action in ("subtitle_delay", "subtitle_toggle"):
        can_delay, can_toggle = subtitle_capabilities(controller)
        if action == "subtitle_delay" and can_delay:
            controller._adjust_subtitle_delay(envelope.payload["value"])
            message = ("Timing saved for the next cast." if controller.session.mode == "direct"
                       else "Subtitle timing adjustment requested.")
        elif action == "subtitle_toggle" and can_toggle:
            controller.cc_button.set_active(controller.cfg["subs"] == "off")
            message = "Caption change requested."
        else:
            raise CommandError(409, "Subtitle control is unavailable for this stream", revision=revision)
    elif action == "audio_delay":
        if not action_state.can_adjust_audio_delay(
                controller.session, controller.external, controller.busy,
                getattr(controller, "media", None)):
            raise CommandError(409, "Audio timing is unavailable for this playback",
                               revision=revision)
        path = audio_delay_target(controller)
        controller._adjust_audio_delay(envelope.payload["value"])
        default = settings.AudioSettings.from_config(controller.cfg).audio_sync_ms
        saved = audio_delay.get(controller.cfg, path, default) if path else 0
        # Direct play cannot be shifted, so the effective value waits for the
        # next cast; a live transcode is already restarting at the current position.
        if getattr(getattr(controller, "session", None), "mode", None) in (None, "direct"):
            message = f"Audio timing {audio_delay.label(saved)}; it applies the next time you cast."
        else:
            message = (f"Audio timing {audio_delay.label(saved)} requested; the dashboard "
                       "will refresh with the TV or speaker's state.")
    elif action == "ab_repeat":
        outcome = controller._portal_ab_repeat(envelope.payload["op"])
        if not outcome.ok:
            raise CommandError(409, outcome.message, revision=revision)
        message = outcome.message
    elif action == "recover":
        refused = controller._retry.web_recover(envelope.payload["token"])
        if refused:
            raise CommandError(409, refused, revision=revision)
        message = "Recovery started; the dashboard will refresh with the TV or speaker's state."
    elif action == "music_autogain":
        message = controller._portal_apply_music_autogain(envelope.payload["value"])
    else:
        raise CommandError(400, "Unsupported action")
    session_id, revision, _owner = fence.snapshot()
    return CommandReceipt(envelope.command_id, session_id, revision, message)
