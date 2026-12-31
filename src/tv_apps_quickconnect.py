"""Quick Connect: the TV shows six digits, a person in the room types them, and the TV is signed in.

The same trust as the House PIN, without typing it on a remote: only somebody already in the room
can approve, and typing the code shows that they can see that TV. Nothing here is stored; a restart
or signing everyone out forgets every code and every approval that was not used yet.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import tv_apps_http
from tv_apps_auth import clean_name
from tv_apps_http import HttpError, Request, Response, reply
from tv_apps_progress import iso

LASTS = 10 * 60.0
MAX_WAITING, MAX_EACH = 32, 4                   # in all, and from one address
WRONG_CODES, WRONG_WINDOW = 5, 60.0


class Refused(Exception):
    """An approval that did not happen, in words for the person who typed the code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message      # what the room's route answers with


@dataclass
class Asked:
    secret: str
    code: str
    app: dict[str, str]
    address: str
    at: float
    since: float                                # wall clock, for the app
    name: str = ""                              # whoever it was approved as; "" while waiting


class QuickConnect:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time) -> None:
        self._clock, self._now = clock, now
        self._lock = threading.Lock()
        self._asked: dict[str, Asked] = {}      # by secret
        self._wrong: deque[float] = deque(maxlen=WRONG_CODES)

    # -- the TV's side ---------------------------------------------------
    def ask(self, app: dict[str, str], address: str) -> Asked:
        with self._lock:
            self._expire()
            for old in [a for a in self._asked.values() if a.app["deviceid"] == app["deviceid"] and a.address == address]:
                del self._asked[old.secret]     # the TV asked again: its earlier code is off the picture
            if (len(self._asked) >= MAX_WAITING
                    or sum(a.address == address for a in self._asked.values()) >= MAX_EACH):
                raise HttpError(429, "Too many TVs are waiting for a code. Try again shortly")
            used = {a.code for a in self._asked.values()}
            code = next(c for c in iter(lambda: f"{secrets.randbelow(1_000_000):06}", "") if c not in used)
            asked = Asked(secrets.token_hex(32).upper(), code, app, address, self._clock(), self._now())
            self._asked[asked.secret] = asked
            return asked

    def look(self, secret: str) -> Asked | None:
        with self._lock:
            self._expire()
            return self._asked.get(secret)

    def take(self, secret: str) -> Asked | None:
        """An approval works once."""
        with self._lock:
            self._expire()
            found = self._asked.get(secret)
            return self._asked.pop(secret) if found and found.name else None

    # -- the room's side: callers have checked the room session --------------
    def pending(self) -> list[dict[str, Any]]:
        """TVs waiting, newest first. Never the codes: those are read off the TV."""
        with self._lock:
            self._expire()
            return [{"device": a.app["device"][:60], "app": a.app["client"][:60], "expires": round(LASTS - (self._clock() - a.at))}
                    for a in sorted(self._asked.values(), key=lambda a: a.at, reverse=True) if not a.name]

    def approve(self, code: object, name: object) -> dict[str, str]:
        """Sign the TV showing ``code`` in as ``name``; returns what was signed in."""
        person, digits = clean_name(name), "".join(str(code or "")[:32].split())
        if not person:
            raise Refused(400, "Type a name for this TV to use.")
        with self._lock:
            self._expire()
            now = self._clock()
            if len(self._wrong) == WRONG_CODES and now - self._wrong[0] < WRONG_WINDOW:
                raise Refused(429, "Too many wrong codes. Wait a minute, then try again.")
            found = next((a for a in self._asked.values() if a.code == digits and not a.name), None)
            if found is None:
                self._wrong.append(now)
                raise Refused(404, "No TV is showing that code. Check it, or ask the TV for a new one.")
            found.name, found.at = person, now
            return {"device": found.app["device"], "app": found.app["client"], "name": person}

    def forget_all(self) -> None:
        with self._lock:
            self._asked.clear()

    def _expire(self) -> None:
        for secret in [s for s, a in self._asked.items() if self._clock() - a.at > LASTS]:
            del self._asked[secret]


# -- routes ------------------------------------------------------------------
def _shown(asked: Asked) -> dict:
    return {"Authenticated": bool(asked.name), "Secret": asked.secret, "Code": asked.code,
            "DeviceId": asked.app["deviceid"], "DeviceName": asked.app["device"], "AppName": asked.app["client"],
            "AppVersion": asked.app["version"], "DateAdded": iso(asked.since)}


def _ask(service: Any, request: Request) -> Response:
    app = request.app()
    if not all(app[part] for part in ("client", "device", "deviceid", "version")):
        raise HttpError(400)
    return reply(_shown(service.sessions.quick_connect.ask({**app, "token": ""}, request.client)))


def _look(service: Any, request: Request) -> Response:
    if not request.q("secret"):
        raise HttpError(400)
    asked = service.sessions.quick_connect.look(request.q("secret"))
    if asked is None:
        raise HttpError(404, "Unknown secret")
    return reply(_shown(asked))


def _enter(service: Any, request: Request) -> Response:
    import tv_apps_system                       # its sign-in answer is the same for a name and PIN
    secret = {key.lower(): value for key, value in request.json().items()}.get("secret")
    asked = service.sessions.quick_connect.take(secret) if isinstance(secret, str) else None
    if asked is None:
        raise HttpError(404)
    token, session = service.auth.grant(request, asked.name, asked.app)
    return reply(tv_apps_system.signed_in(service, token, session))


def _authorise(_service: Any, _request: Request) -> Response:
    raise HttpError(403, "Type the code in the SmoothCast room")


def register(router: tv_apps_http.Router) -> None:
    router.add("GET", "/QuickConnect/Enabled", lambda _service, _request: reply(True), auth=False)
    for method in ("POST", "GET"):              # GET is what apps older than 2024 send
        router.add(method, "/QuickConnect/Initiate", _ask, auth=False)
    router.add("GET", "/QuickConnect/Connect", _look, auth=False)
    router.add("POST", "/QuickConnect/Authorize", _authorise)
    router.add("POST", "/Users/AuthenticateWithQuickConnect", _enter, auth=False)
