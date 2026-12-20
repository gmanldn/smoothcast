"""Temporary, one-use restart intent for a stream-preserving bounce (#626).

``bounce.py`` writes it naming the running primary; that primary's close path
calls ``grant`` (pid-bound) to keep a qualified stream alive despite
``keep_streaming=False``; the next primary calls ``consume`` once at startup.
The preference is never changed. Expired, foreign-pid, malformed or loosely
permissioned files are ignored (fail closed to the normal stop behaviour).
"""
from __future__ import annotations

import json
import math
import os
import secrets
import time
from pathlib import Path

import cache_privacy

TTL = 60.0
# After the old primary hands off, the install may run for minutes on a busy node.
GRANTED_TTL = 300.0
NAME = "restart_intent.json"


def _path(root: Path) -> Path:
    return Path(root) / NAME


def _finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float is an invalid expiry, not a crash
        return False


def _load(root: Path, now: float) -> dict | None:
    path = _path(root)
    try:
        if os.name == "posix" and path.stat().st_mode & 0o077:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("nonce"), str):
        return None
    expires, pid = data.get("expires"), data.get("pid")
    if (type(pid) is not int or isinstance(expires, bool) or not isinstance(expires, (int, float))
            or not _finite(expires)   # JSON NaN/Infinity would otherwise never expire
            or expires < now or expires - now > GRANTED_TTL + 1.0   # never trust a far-future expiry
            or data.get("state") not in ("requested", "granted")):
        return None
    return data


def write(root: Path, primary_pid: int, *, now: float | None = None) -> str:
    """Record the intent for ``primary_pid``; returns its nonce."""
    now = time.time() if now is None else now
    nonce = secrets.token_hex(8)
    cache_privacy.write_private_json_atomic(_path(root), {
        "nonce": nonce, "pid": int(primary_pid), "state": "requested", "expires": now + TTL})
    return nonce


def grant(root: Path, pid: int, *, now: float | None = None) -> bool:
    """Old primary at close: True once if a live intent names ``pid``; keeps it for the successor."""
    now = time.time() if now is None else now
    data = _load(root, now)
    if data is None or data["pid"] != pid or data["state"] != "requested":
        return False
    data.update(state="granted", expires=now + GRANTED_TTL)
    try:
        cache_privacy.write_private_json_atomic(_path(root), data)
    except OSError:
        return False
    return True


def pending(root: Path, pid: int, *, now: float | None = None) -> bool:
    """True when a live intent names ``pid``: this primary is being bounced, not quit."""
    data = _load(root, time.time() if now is None else now)
    return data is not None and data["pid"] == pid


def consume(root: Path, *, now: float | None = None) -> bool:
    """New primary at startup: True once if a granted intent is live; always deletes the file."""
    now = time.time() if now is None else now
    data = _load(root, now)
    clear(root)
    return data is not None and data["state"] == "granted"


def clear(root: Path) -> None:
    try:
        _path(root).unlink(missing_ok=True)
    except OSError:
        pass  # cannot delete: the TTL and pid binding still bound the intent; never crash a close/startup
