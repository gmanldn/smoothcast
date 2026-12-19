"""Versioned local API envelope and command validation for a headless core (#213). Pure.

Defines request/response framing, protocol-version negotiation and a closed set
of commands with argument validation. Transport (socket, auth) is not decided here.
"""
from __future__ import annotations

import math

API_VERSION = 1
MIN_SUPPORTED = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_REQUEST_ID_BYTES = 256

# command -> {argument: type}; all arguments are required.
COMMANDS: dict[str, dict[str, type]] = {
    "status": {},
    "play": {"media": str},
    "pause": {},
    "resume": {},
    "stop": {},
    "seek": {"position": float},
    "volume": {"level": float},
    "queue.add": {"media": str},
    "restart": {"scope": str},  # an update's restart_scope verdict ("none" or "core")
}
ERRORS = {"internal_error": 500, "bad_request": 400, "unsupported_version": 426, "unknown_command": 404, "bad_arguments": 422}


def error(code: str, message: str, request_id=None) -> dict:
    return {"v": API_VERSION, "id": request_id, "ok": False,
            "error": {"code": code, "status": ERRORS.get(code, 400), "message": message}}


def ok(result, request_id=None) -> dict:
    return {"v": API_VERSION, "id": request_id, "ok": True, "result": result}


def _request_id(value):
    """Only reflect bounded, UTF-8-safe scalar correlation identifiers."""
    if type(value) is int:
        return value if -(1 << 63) <= value < (1 << 63) else None
    if isinstance(value, str) and len(value) <= MAX_REQUEST_ID_BYTES:
        try:
            if len(value.encode("utf-8")) <= MAX_REQUEST_ID_BYTES:
                return value
        except UnicodeEncodeError:
            pass
    return None


def _coerce(value, kind):
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    if not isinstance(value, kind) or not value or len(value) > 4096 or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def parse_request(msg) -> tuple[str, dict, object] | dict:
    """(command, validated args, request id) or an error response dict."""
    if not isinstance(msg, dict):
        return error("bad_request", "Request must be a JSON object.")
    rid = _request_id(msg.get("id"))
    version = msg.get("v")
    if isinstance(version, bool) or not isinstance(version, int) or not MIN_SUPPORTED <= version <= API_VERSION:
        return error("unsupported_version",
                     f"Supported API versions: {MIN_SUPPORTED}-{API_VERSION}.", rid)
    command = msg.get("cmd")
    spec = COMMANDS.get(command) if isinstance(command, str) else None
    if spec is None:
        return error("unknown_command", "Unknown command.", rid)
    raw = msg.get("args", {})
    if not isinstance(raw, dict) or set(raw) != set(spec):
        return error("bad_arguments", f"Expected arguments: {sorted(spec)}.", rid)
    args = {}
    for name, kind in spec.items():
        value = _coerce(raw[name], kind)
        if value is None:
            return error("bad_arguments", f"Invalid value for '{name}'.", rid)
        args[name] = value
    return command, args, rid
