"""Wire contract between the daemon and the isolated cast agent, ``sc-cast-agent/1`` (#3989). Pure.

Leaf module (standard library only, no ``src`` imports) shared by both sides; the
schema below is pinned by ``tests/fixtures/cast_agent_protocol_v1.json`` so a refactor
cannot silently change the wire. Design: ``docs/CAST_AGENT.md`` section 3.

Framing: one canonical JSON object per line (UTF-8, compact, sorted keys, ``\\n``), at
most ``MAX_MESSAGE_BYTES``. Request ``{"v", "id", "cmd", "args"}``; reply
``{"v", "id", "ok", "result"|"error"}``; event ``{"v", "seq", "event", "data"}``.
Compatibility: fields are only added, never renamed; unknown arguments and unknown
fields are ignored; an unknown command gets ``unknown_command``; an unknown event or
``ended`` reason is passed through, not rejected. A breaking change is a new major.

Owner rulings (#3989, 2026-12-05) the contract encodes:
- A daemon disconnect, exit or stop never ends a session: no command, reason or
  implicit rule ties playback to the client connection. Only ``stop`` (or the agent
  itself stopping) ends a cast.
- ``set_up_next`` gives the agent its own bounded copy of Up Next, so when a track
  finishes while the daemon/UI is restarting the agent advances alone and reports
  ``advanced``.
- Agent updates happen only when idle: ``exit_when_idle``/``drain`` make the agent
  refuse new work with ``draining``; neither stops a live cast.
- Bounces are announced with the casting-owner PREPARE/READY handshake of
  ``upgrade_plan.MediaHandoff``/``MediaReady`` (#3985, PR #4010), same field names:
  ``prepare`` carries the handoff identity (candidate_sha, operation, service,
  media_epoch, worker_instance) and its result is READY (handoff, ready, sampled_at,
  expires_at, buffered_s; host monotonic clock). ``peer_id`` (optional) names a mesh
  transfer source about to bounce. ``handoff_done``/``handoff_aborted`` (by
  ``operation``) tell the agent to re-sync; abort keeps playback running. Schema only.
"""
from __future__ import annotations

import json
import math

PROTOCOL = "sc-cast-agent"
PROTO_VERSION = 1
MIN_SUPPORTED = 1
MAX_SUPPORTED = 1
MAX_MESSAGE_BYTES = 64 * 1024  # equals local_api.MAX_MESSAGE_BYTES (pinned by test)
MAX_ID_BYTES = 256
MAX_TEXT = 4096
EVENT_RING = 512  # state events kept per subscriber before ``resync``
UP_NEXT_MAX_ITEMS = 100
UP_NEXT_MAX_BYTES = 16 * 1024  # leaves room to echo it in ``status``/``sessions`` replies

# Argument kinds: str (non-empty, bounded), int (not bool), num (finite), bool,
# obj (JSON object), up_next (see ``parse_up_next``).
_OP = {"op_id": ("str", True)}
_SESSION = {"session": ("str", True)}
_SESSION_MUTATION = {**_SESSION, "expected_generation": ("int", False)}
COMMANDS: dict[str, dict[str, tuple[str, bool]]] = {
    "hello": {"proto_min": ("int", False), "proto_max": ("int", True),
              "client_pid": ("int", True), "client_start": ("num", True)},
    "sessions": {},
    "subscribe": {"since": ("int", False)},
    "status": dict(_SESSION),
    "events_since": {"seq": ("int", True)},
    "open": {**_OP, "receiver": ("str", True), "cfg": ("obj", False)},
    "load": {**_OP, **_SESSION_MUTATION, "media": ("str", True), "start": ("num", False),
             "options": ("obj", False)},
    "pause": {**_OP, **_SESSION_MUTATION},
    "resume": {**_OP, **_SESSION_MUTATION},
    "seek": {**_OP, **_SESSION_MUTATION, "position": ("num", True)},
    "set_volume": {**_OP, **_SESSION_MUTATION, "level": ("num", True)},
    "set_muted": {**_OP, **_SESSION_MUTATION, "muted": ("bool", True)},
    "restart_at": {**_OP, **_SESSION_MUTATION, "position": ("num", True), "options": ("obj", False)},
    "stop": {**_OP, **_SESSION_MUTATION, "send_stop": ("bool", True)},
    "close": {**_OP, **_SESSION_MUTATION},
    "set_up_next": {**_OP, **_SESSION_MUTATION, "up_next": ("up_next", True)},
    "drain": {**_OP, "deadline": ("num", False)},
    "exit_when_idle": dict(_OP),
    # PREPARE (owner, 2026-12-05; #3985): warn before a service or mesh-peer bounce.
    # Result: a READY receipt (``MEDIA_READY``).
    "prepare": {**_OP, "handoff": ("handoff", True), "peer_id": ("str", False)},
    "handoff_done": {**_OP, "operation": ("str", True)},
    "handoff_aborted": {**_OP, "operation": ("str", True), "reason": ("str", False)},
}
# Commands that change state; a replayed ``op_id`` must return the first reply.
MUTATING = frozenset(name for name, spec in COMMANDS.items() if "op_id" in spec)

EVENTS: dict[str, dict[str, tuple[str, bool]]] = {
    "sample": {**_SESSION, "state": ("str", False), "position": ("num", False),
               "duration": ("num", False)},
    "loaded": {**_SESSION, "generation": ("int", True), "stream_url": ("str", True)},
    "load_failed": {**_SESSION, "error": ("str", True)},
    "paused": dict(_SESSION),
    "resumed": dict(_SESSION),
    "finished": {**_SESSION, "generation": ("int", True)},
    "advanced": {**_SESSION, "item_id": ("str", True), "revision": ("int", True),
                 "generation": ("int", True)},
    "lost": dict(_SESSION),
    "foreign": dict(_SESSION),
    "ended": {**_SESSION, "reason": ("str", True)},
    "helper_died": {**_SESSION, "role": ("str", True)},
    "draining": {"deadline": ("num", False)},
    "resync": {},
}
# Known ``ended`` reasons. Deliberately no "daemon_exit"/"client_gone" (owner ruling).
ENDED_REASONS = frozenset({"stopped", "finished", "up_next_empty", "lost", "foreign",
                           "agent_restart_unrecoverable", "agent_stopped"})

ERRORS = frozenset({"bad_request", "unsupported_version", "unknown_command", "bad_arguments",
                    "unauthorized", "unknown_session", "busy", "draining", "timeout",
                    "internal_error"})

HELLO_RESULT = {"proto": ("int", True), "min": ("int", True), "max": ("int", True),
                "build": ("str", True), "agent_pid": ("int", True),
                "started_at": ("num", True), "seq": ("int", True),
                "generation_fence": ("bool", False)}
SESSION_SNAPSHOT = {"session": ("str", True), "receiver": ("str", True),
                    "state": ("str", True), "generation": ("int", True),
                    "position": ("num", False), "duration": ("num", False),
                    "stream_url": ("str", False), "helper_pids": ("obj", False),
                    "up_next": ("up_next", False)}
UP_NEXT_ITEM = {"item_id": ("str", True), "media": ("str", True), "start": ("num", False),
                "title": ("str", False), "options": ("obj", False)}

# Mirrors ``upgrade_plan.MediaHandoff`` and ``MediaReady`` (#3985, PR #4010) field for
# field. ``media_epoch`` changes on LOAD, seek, ownership change or worker replacement.
MEDIA_HANDOFF = {"candidate_sha": ("sha", True), "operation": ("id", True),
                 "service": ("id", True), "media_epoch": ("id", True),
                 "worker_instance": ("id", True)}
MEDIA_READY = {"handoff": ("handoff", True), "ready": ("bool", True),
               "sampled_at": ("num", True), "expires_at": ("num", True),
               "buffered_s": ("num", True)}


class ProtocolError(ValueError):
    """A message that violates the contract; ``code`` is one of ``ERRORS``."""

    def __init__(self, code: str, message: str, request_id=None):
        super().__init__(message)
        self.code = code
        self.request_id = request_id


def _text(value):
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _coerce(value, kind):
    """Validated value, or None when it does not fit ``kind``."""
    if kind == "str":
        return _text(value)
    if kind == "int":
        return value if type(value) is int and -(1 << 63) <= value < (1 << 63) else None
    if kind == "num":
        return _number(value)
    if kind == "id":  # upgrade_plan identity strings: non-empty, at most 256 chars
        text = _text(value)
        return text if text is not None and len(text) <= 256 else None
    if kind == "sha":
        text = _text(value)
        return text if text and len(text) == 40 and all(c in "0123456789abcdef" for c in text) else None
    if kind == "handoff":
        try:
            return _fields(value, MEDIA_HANDOFF, "handoff")
        except ProtocolError:
            return None
    if kind == "bool":
        return value if isinstance(value, bool) else None
    if kind == "obj":
        return value if isinstance(value, dict) else None
    if kind == "up_next":
        try:
            return parse_up_next(value)
        except ProtocolError:
            return None
    raise AssertionError(f"unknown argument kind {kind!r}")


def _fields(raw, spec: dict, what: str) -> dict:
    """Known fields of ``raw`` checked against ``spec``; unknown fields are dropped."""
    if not isinstance(raw, dict):
        raise ProtocolError("bad_arguments", f"{what} must be a JSON object.")
    out = {}
    for name, (kind, required) in spec.items():
        if name not in raw or (raw[name] is None and not required):
            if required:
                raise ProtocolError("bad_arguments", f"{what}: missing '{name}'.")
            continue
        value = _coerce(raw[name], kind)
        if value is None:
            raise ProtocolError("bad_arguments", f"{what}: invalid value for '{name}'.")
        out[name] = value
    return out


def parse_up_next(raw) -> dict:
    """The agent's own copy of Up Next: ``{"revision": int >= 0, "items": [item, ...]}``.

    ``items`` are the entries after the current one, in play order, each with a stable
    daemon-supplied ``item_id``. An empty list means "stop after the current item".
    """
    if not isinstance(raw, dict):
        raise ProtocolError("bad_arguments", "up_next must be a JSON object.")
    revision = raw.get("revision")
    if type(revision) is not int or not 0 <= revision < (1 << 63):
        raise ProtocolError("bad_arguments", "up_next: invalid 'revision'.")
    items = raw.get("items")
    if not isinstance(items, list) or len(items) > UP_NEXT_MAX_ITEMS:
        raise ProtocolError("bad_arguments",
                            f"up_next: 'items' must be a list of at most {UP_NEXT_MAX_ITEMS}.")
    parsed = [_fields(item, UP_NEXT_ITEM, "up_next item") for item in items]
    if len({item["item_id"] for item in parsed}) != len(parsed):
        raise ProtocolError("bad_arguments", "up_next: duplicate 'item_id'.")
    snapshot = {"revision": revision, "items": parsed}
    try:
        size = len(json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False,
                              allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError, UnicodeEncodeError) as exc:
        raise ProtocolError("bad_arguments", "up_next: not encodable.") from exc
    if size > UP_NEXT_MAX_BYTES:
        raise ProtocolError("bad_arguments", f"up_next exceeds {UP_NEXT_MAX_BYTES} bytes.")
    return snapshot


def _request_id(value):
    if type(value) is int:
        return value if -(1 << 63) <= value < (1 << 63) else None
    if isinstance(value, str) and len(value) <= MAX_ID_BYTES:
        try:
            if len(value.encode("utf-8")) <= MAX_ID_BYTES:
                return value
        except UnicodeEncodeError:
            pass
    return None


def _version(msg) -> int:
    version = msg.get("v")
    if type(version) is not int or not MIN_SUPPORTED <= version <= MAX_SUPPORTED:
        raise ProtocolError("unsupported_version",
                            f"Supported versions: {MIN_SUPPORTED}-{MAX_SUPPORTED}.",
                            _request_id(msg.get("id")))
    return version


# -- framing ---------------------------------------------------------------------------

def encode(message: dict) -> bytes:
    """Canonical line for ``message``; raises ``ProtocolError`` if unencodable or too big."""
    try:
        text = json.dumps(message, separators=(",", ":"), sort_keys=True,
                          ensure_ascii=False, allow_nan=False)
        data = text.encode("utf-8") + b"\n"
    except (TypeError, ValueError, RecursionError, UnicodeEncodeError) as exc:
        raise ProtocolError("internal_error", "Message is not encodable JSON.") from exc
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError("bad_request", "Message exceeds MAX_MESSAGE_BYTES.")
    return data


def _unique_object(pairs):
    """Reject ambiguous keys at every nesting level before interpreting commands."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _finite_json_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Nonfinite JSON number")
    return value


def _reject_json_constant(_text: str):
    raise ValueError("Nonfinite JSON constant")


def decode(raw: bytes) -> dict:
    """One received line as a JSON object; raises ``ProtocolError('bad_request')``."""
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ProtocolError("bad_request", "Message exceeds MAX_MESSAGE_BYTES.")
    try:
        message = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                             parse_float=_finite_json_float, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ProtocolError("bad_request", "Message must be UTF-8 JSON.") from exc
    if not isinstance(message, dict):
        raise ProtocolError("bad_request", "Message must be a JSON object.")
    return message


# -- requests and replies --------------------------------------------------------------

def request(cmd: str, args: dict | None = None, request_id: int | str = 1) -> dict:
    """A validated request envelope (raises ``ProtocolError`` on a bad sender call)."""
    msg = {"v": PROTO_VERSION, "id": request_id, "cmd": cmd, "args": dict(args or {})}
    parse_request(msg, strict=True)
    return msg


def parse_request(msg, *, strict: bool = False):
    """``(cmd, args, request_id)`` or an error reply dict (raises instead when ``strict``)."""
    try:
        if not isinstance(msg, dict):
            raise ProtocolError("bad_request", "Request must be a JSON object.")
        rid = _request_id(msg.get("id"))
        _version(msg)
        cmd = msg.get("cmd")
        spec = COMMANDS.get(cmd) if isinstance(cmd, str) else None
        if spec is None:
            raise ProtocolError("unknown_command", "Unknown command.", rid)
        try:
            args = _fields(msg.get("args", {}), spec, cmd)
        except ProtocolError as exc:
            exc.request_id = rid
            raise
        return cmd, args, rid
    except ProtocolError as exc:
        if strict:
            raise
        return error(exc.code, str(exc), exc.request_id)


def ok(result, request_id=None) -> dict:
    return {"v": PROTO_VERSION, "id": request_id, "ok": True, "result": result}


def error(code: str, message: str, request_id=None) -> dict:
    if code not in ERRORS:
        raise ValueError(f"unknown error code {code!r}")
    return {"v": PROTO_VERSION, "id": request_id, "ok": False,
            "error": {"code": code, "message": message}}


def parse_reply(msg) -> dict:
    """Validate a reply envelope; unknown fields are tolerated, an unknown error code too."""
    if not isinstance(msg, dict):
        raise ProtocolError("bad_request", "Reply must be a JSON object.")
    _version(msg)
    if not isinstance(msg.get("ok"), bool):
        raise ProtocolError("bad_request", "Reply needs boolean 'ok'.")
    if msg["ok"]:
        if "result" not in msg:
            raise ProtocolError("bad_request", "Successful reply needs 'result'.")
    else:
        err = msg.get("error")
        if not isinstance(err, dict) or _text(err.get("code")) is None \
                or not isinstance(err.get("message"), str):
            raise ProtocolError("bad_request", "Failed reply needs error code and message.")
    return msg


def parse_ready(result) -> dict:
    """The agent's ``prepare`` result (READY receipt); shape only, admission is
    ``upgrade_plan.admit_prepared_service``."""
    return _fields(result, MEDIA_READY, "ready")


def parse_hello_result(result) -> dict:
    return _fields(result, HELLO_RESULT, "hello result")


def parse_session(snapshot) -> dict:
    """One entry of ``sessions`` / the ``status`` result (owned session snapshot)."""
    return _fields(snapshot, SESSION_SNAPSHOT, "session")


def negotiate(peer_min: int, peer_max: int) -> int | None:
    """Highest version both sides speak, or None when the ranges do not overlap."""
    if (type(peer_min) is not int or type(peer_max) is not int
            or not 1 <= peer_min <= peer_max < (1 << 63)):
        return None
    high = min(MAX_SUPPORTED, peer_max)
    return high if high >= max(MIN_SUPPORTED, peer_min) else None


# -- events ----------------------------------------------------------------------------

def event(name: str, seq: int, data: dict | None = None) -> dict:
    """A validated event envelope for a known event."""
    msg = {"v": PROTO_VERSION, "seq": seq, "event": name, "data": dict(data or {})}
    parsed = parse_event(msg)
    if not parsed["known"]:
        raise ProtocolError("bad_arguments", f"unknown event {name!r}")
    return msg


def parse_event(msg) -> dict:
    """``{"seq", "event", "data", "known"}``; an unknown event is passed through (add-only)."""
    if not isinstance(msg, dict):
        raise ProtocolError("bad_request", "Event must be a JSON object.")
    _version(msg)
    seq = msg.get("seq")
    name = _text(msg.get("event"))
    if type(seq) is not int or not 0 < seq < (1 << 63) or name is None:
        raise ProtocolError("bad_request", "Event needs positive int 'seq' and 'event'.")
    data = msg.get("data", {})
    spec = EVENTS.get(name)
    if spec is None:
        if not isinstance(data, dict):
            raise ProtocolError("bad_request", "Event data must be a JSON object.")
        return {"seq": seq, "event": name, "data": data, "known": False}
    return {"seq": seq, "event": name, "data": _fields(data, spec, name), "known": True}
