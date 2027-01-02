"""People stay signed in, and the House PIN stays, when SmoothCast restarts (#10860).

One owner-only file holds the PIN and, for each sign-in, the SHA-256 of its cookie. It never
holds a cookie or a CSRF token. After a start the saved sign-ins only wait: nothing accepts
their cookies until a page reads its session (``wake``). That session is limited: it may read and
search. It becomes a full one only for a page of the build the host serves now, and always under
a new cookie (``exchange``).

Anything doubtful about the file means "sign in again", never "let in". A sign-in that must end
leaves the file before it leaves memory; if the file cannot be replaced it is deleted, and if
that fails too ``unsaved`` tells the host.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from typing import Callable

import error_log
from portal_room import MAX_LABEL
import store

FORMAT = 1
SIGN_IN_SECONDS = 8 * 60 * 60       # from entering the room; a restart does not extend it
MAX_SIGN_INS = 128
MAX_REMOVED = 256
MAX_BYTES = 256 * 1024              # a full file of the longest names is about half of this
BEAT_SECONDS = 5 * 60
RETRY_SECONDS = 30                  # after an ending that could not be saved
NAME_SECONDS = 5                    # a new name is saved this much later, with any that follow
GAP_SECONDS = 15 * 60               # not running for longer: everyone signs in again
RENEWED_SECONDS = 10                # this long a page with the exchanged cookie is told to ask again
CLOCK_SLACK = 60                    # a small step of the computer's clock is not a gap
# The only changing routes a limited session may use. A route added later is refused.
LIMITED_ROUTES = frozenset({"/api/login", "/api/find/suggest", "/api/search/youtube",
                            "/api/search/magnets", "/api/search/magnets/stream"})
UNSAVED = ("This could not be saved on the SmoothCast computer. It holds now, but after a restart "
           "the old sign-in may work again. Check the free disk space.")
_KEY = re.compile(r"[0-9a-f]{64}")
_PIN = re.compile(r"[0-9]{6}")


@dataclass(frozen=True)
class SignIn:
    name: str
    is_host: bool
    entered: float                  # wall clock


class Unusable(ValueError):
    """The file is not one this version wrote, or not in the state it left it."""


def _read(path: Path) -> bytes | None:
    """The file's bytes, or None when there is none. Only an ordinary file of this user counts."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        about = os.fstat(handle.fileno())
        if not stat.S_ISREG(about.st_mode):
            raise Unusable("not an ordinary file")
        user = getattr(os, "getuid", None)  # Windows has neither; the user's folder is private there
        if user is not None and (about.st_uid != user() or stat.S_IMODE(about.st_mode) & 0o077):
            raise Unusable("not private")
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise Unusable("too large")
    return raw


def _time(value: object) -> float:
    if type(value) not in (int, float):
        raise Unusable("time")
    try:
        seconds = float(value)      # type: ignore[arg-type]
    except OverflowError as exc:    # a whole number too large for any clock
        raise Unusable("time") from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise Unusable("time")
    return seconds


def _rows(value: object, most: int, fields: set[str]) -> list[dict]:
    if not isinstance(value, list) or len(value) > most:
        raise Unusable("list")
    seen = set()
    for row in value:
        if (not isinstance(row, dict) or set(row) != fields or not isinstance(row["key"], str)
                or _KEY.fullmatch(row["key"]) is None or row["key"] in seen):
            raise Unusable("row")
        seen.add(row["key"])
    return value


def _name_fits(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_LABEL and name.isprintable()


def _saved_name(name: str) -> str:
    """*name* as the file keeps it: always one that ``_name_fits``."""
    return "".join(char for char in name if char.isprintable())[:MAX_LABEL].strip() or "Guest"


def _sign_ins(value: object) -> "OrderedDict[str, SignIn]":
    """The readable rows. An unreadable one signs out that person only."""
    if not isinstance(value, list) or len(value) > MAX_SIGN_INS:
        raise Unusable("list")
    out: OrderedDict[str, SignIn] = OrderedDict()
    seen = set()
    for row in value:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, str) or _KEY.fullmatch(key) is None:
            continue
        if key in seen:
            raise Unusable("row")
        seen.add(key)
        if set(row) != {"key", "name", "host", "entered"} or not _name_fits(row["name"]) or type(row["host"]) is not bool:
            continue
        try:
            out[key] = SignIn(row["name"], row["host"], _time(row["entered"]))
        except Unusable:
            continue
    return out


def _parse(raw: bytes) -> tuple[dict, "OrderedDict[str, SignIn]", dict[str, float]]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise Unusable("not JSON") from exc
    if not isinstance(data, dict) or set(data) != {"format", "pin", "running", "sign_ins", "removed"}:
        raise Unusable("fields")
    pin = data["pin"]
    if type(data["format"]) is not int or data["format"] != FORMAT:
        raise Unusable("format")
    if pin is not None and (not isinstance(pin, str) or _PIN.fullmatch(pin) is None):
        raise Unusable("PIN")
    data["running"] = _time(data["running"])
    sign_ins = _sign_ins(data["sign_ins"])
    removed = {row["key"]: _time(row["until"]) for row in _rows(data["removed"], MAX_REMOVED, {"key", "until"})}
    if removed.keys() & sign_ins.keys():
        raise Unusable("removed")
    return data, sign_ins, removed


class SignIns:
    """The saved sign-ins of one room. ``lock`` is always taken before the room server's own locks."""

    def __init__(self, path: Path, *, pin_required: bool, new_pin: Callable[[], str],
                 chosen_pin: str | None = None, wall: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.path, self.pin_required = Path(path), bool(pin_required)
        self._wall, self._monotonic = wall, monotonic
        self.lock = threading.RLock()
        self.waiting: OrderedDict[str, SignIn] = OrderedDict()
        self.removed: dict[str, float] = {}
        self.replaced: OrderedDict[str, float] = OrderedDict()  # cookies exchanged for a new one, and when
        self.unsaved = False        # an ended sign-in may still be in the file
        self._beat_at = monotonic()
        self._beating = threading.Event()
        self._renamed_at: float | None = None   # a new name waits to be saved
        kept = self._load()
        # A PIN from the command line or the container wins. It is a change of PIN like any other.
        self.pin = chosen_pin or (kept if self.pin_required else None) or new_pin()
        if self.waiting and self.pin_required and self.pin != kept:
            self.waiting.clear()

    def _load(self) -> str | None:
        """Fill ``waiting`` and ``removed``; return the saved PIN."""
        try:
            raw = _read(self.path)
            if raw is None:
                return None
            data, sign_ins, removed = _parse(raw)
        except (OSError, Unusable) as exc:
            error_log.log(f"The saved sign-ins of this room cannot be used ({type(exc).__name__}). "
                          "Everyone signs in again.")
            self._delete()
            return None
        if len(sign_ins) < len(data["sign_ins"]):
            error_log.log(f"{len(data['sign_ins']) - len(sign_ins)} saved sign-in(s) of this room could not be read. "
                          "Those people sign in again.")
        now, running = self._wall(), data["running"]
        self.removed = {key: min(until, now + SIGN_IN_SECONDS) for key, until in removed.items() if until > now}
        # Rooms with and without a PIN never take over each other's sign-ins.
        if (data["pin"] is not None) == self.pin_required and -CLOCK_SLACK <= now - running <= GAP_SECONDS:
            self.waiting = OrderedDict((key, one) for key, one in sign_ins.items()
                                       if one.entered <= now < one.entered + SIGN_IN_SECONDS)
        return data["pin"]

    def now(self) -> float:
        return self._wall()

    def _delete(self) -> bool:
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        store._fsync_dir(self.path.parent)      # so that it stays deleted after a power cut
        return True

    def _current(self, server, without: frozenset[str]) -> "OrderedDict[str, SignIn]":
        """Everyone signed in now, and everyone still waiting, except those who must go."""
        now = self._wall()
        out = OrderedDict((key, one) for key, one in self.waiting.items()
                          if key not in without and one.entered <= now < one.entered + SIGN_IN_SECONDS)
        with server._lock:
            for key, session in server._sessions.items():
                if key not in without and session.expiry > server.clock():
                    name = server.room.label(session.participant_id) or session.name
                    session.name = name
                    out[key] = SignIn(name, session.is_host or session.was_host, min(session.entered, now))
        for key in without:
            self.removed.setdefault(key, now + SIGN_IN_SECONDS)
        self.removed = dict([(key, until) for key, until in self.removed.items() if until > now][-MAX_REMOVED:])
        while len(out) > MAX_SIGN_INS:
            out.popitem(last=False)
        return out

    def save(self, server, *, without=frozenset(), exchanged: dict[str, str] | None = None,
             pin: str | None = None) -> bool:
        """Write the file; the caller's own changes to memory come after this.

        ``without`` are cookies the host ends, ``exchanged`` old cookies with the new one that
        takes their place. When either cannot be written, the whole file goes instead.
        """
        from cache_privacy import write_private_json_atomic
        ending = bool(without or exchanged or pin)
        with self.lock:
            self._renamed_at = None     # names are read below, so this write includes any that waited
            now = self._wall()
            people = self._current(server, frozenset(without))
            for old, new in (exchanged or {}).items():
                one = people.pop(old, None)
                if one is not None:
                    people[new] = one
            document = {
                "format": FORMAT, "pin": (pin or self.pin) if self.pin_required else None, "running": now,
                "sign_ins": [{"key": key, "name": _saved_name(one.name), "host": one.is_host, "entered": one.entered}
                             for key, one in people.items()],
                "removed": [{"key": key, "until": until} for key, until in self.removed.items()
                            if key not in people],
            }
            self._beat_at = self._monotonic()
            try:
                write_private_json_atomic(self.path, document)
                store._fsync_dir(self.path.parent)
            except (OSError, ValueError) as exc:
                if ending or self.unsaved:
                    self.unsaved = not self._delete()
                error_log.log_throttled("room-sign-ins-save", "The sign-ins of this room could not be saved "
                                        f"({type(exc).__name__}).", code="runtime.background_job_failed")
                return False
            self.unsaved = False
            return True

    def renamed(self) -> None:
        """Someone has a new name: the regular poll saves it soon, one write for all that come together."""
        if self._renamed_at is None:
            self._renamed_at = self._monotonic()

    def save_soon(self, server) -> None:
        """Refresh "last running" and save new names from the server's regular poll, off its thread."""
        now, renamed = self._monotonic(), self._renamed_at
        due = (now - self._beat_at >= (RETRY_SECONDS if self.unsaved else BEAT_SECONDS)
               or renamed is not None and now - renamed >= NAME_SECONDS)
        if not due or self._beating.is_set():
            return
        import task_runtime
        self._beating.set()
        runtime = task_runtime.shared()

        def run(_scope) -> None:
            try:
                self.save(server)
            finally:
                self._beating.clear()
        if runtime.spawn_daemon("room-sign-ins", runtime.scope(), run, thread_name="room-sign-ins") is None:
            self._beating.clear()

    def attach(self, server) -> None:
        """Give *server* its saved sign-ins, before it serves anybody."""
        server.sign_ins = self
        server._note_revoked(self.removed)
        self.save(server)           # a new PIN is kept from the first minute

    def _end(self, server, key: str) -> None:
        """A saved host sign-in from another computer: gone, not turned into a guest's."""
        self.save(server, without={key})
        with server._lock:
            self.waiting.pop(key, None)
            session = server._sessions.pop(key, None)
            if session is not None:
                server.room.leave(session.participant_id)

    def wake(self, server, token: str | None, client: str) -> None:
        """Let a waiting sign-in back in, limited, when its page reads the session."""
        if not token:
            return
        key = server._session_key(token)
        if key not in self.waiting:
            return
        with self.lock:
            one = self.waiting.get(key)
            if one is None:
                return
            left = one.entered + SIGN_IN_SECONDS - self.now()
            if not 0 < left <= SIGN_IN_SECONDS:
                self.waiting.pop(key)
                return
            if one.is_host and not server.is_host_client(client):
                return self._end(server, key)
            with server._lock:
                if server.return_sign_in(key, one, left):
                    self.waiting.pop(key)

    def exchange(self, server, token: str | None, client: str) -> str | None:
        """A full session under a new cookie for a limited one, which ends here; None if it is not one."""
        if not token or not server.session_is_limited(token):
            return None
        key = server._session_key(token)
        fresh = secrets.token_urlsafe(32)
        with self.lock:
            with server._lock:
                session = server._sessions.get(key)
                if session is None or not session.limited:
                    return None
                was_host = session.was_host
            if was_host and not server.is_host_client(client):
                self._end(server, key)
                return None
            self.save(server, exchanged={key: server._session_key(fresh)})
            with server._lock:
                session = server._sessions.pop(key, None)
                if session is None:
                    return None     # it ran out meanwhile; the next save drops the unused key
                session.csrf, session.limited = secrets.token_urlsafe(24), False
                session.is_host, session.was_host = was_host, False
                server._sessions[server._session_key(fresh)] = session
                self.replaced[key] = self._monotonic()
                while len(self.replaced) > MAX_REMOVED:
                    self.replaced.popitem(last=False)
        if server.mesh_feed is not None:
            server.mesh_feed.close_keys([key])
        if server.uploads is not None:
            server.uploads.rebind_recovered_owner(token, fresh)
        return fresh

    def was_replaced(self, server, token: str | None) -> bool:
        """Another tab of this browser just got the new cookie; asking again will use it.

        Only for a short time: when the answer with the new cookie was lost, the page must sign in again.
        """
        at = self.replaced.get(server._session_key(token)) if token else None
        return at is not None and self._monotonic() - at < RENEWED_SECONDS


def unsaved_notice(server) -> dict:
    """Extra fields for the host's answer after ending a sign-in: nothing when all is well."""
    kept = getattr(server, "sign_ins", None)
    return {"unsaved": UNSAVED} if kept is not None and kept.unsaved else {}
