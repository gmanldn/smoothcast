"""Who a TV app is acting for. The House PIN is the password; the name is any name.

This is the room's own trust model carried over: whoever has the PIN may join and pick a name.
No TV app is ever an administrator, and ending every room session ends every app sign-in too.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tv_apps_http import HttpError, Request, origin_place
from tv_apps_store import Store, User, digest

MAX_NAME = 40
MAX_HOMES = 256
HOME_SECONDS = 24 * 3600.0


@dataclass(frozen=True)
class Session:
    """One signed-in app. ``id`` is stable for a token and safe to show to other apps."""
    id: str
    user: User
    device_id: str
    device: str
    client: str
    version: str
    address: str


def clean_name(value: object) -> str:
    text = "".join(c for c in str(value or "") if c.isprintable()).strip()
    return " ".join(text.split())[:MAX_NAME]


class Auth:
    def __init__(self, store: Store, check_pin: Callable[[str, str], bool],
                 pin_required: Callable[[], bool]) -> None:
        """``check_pin(client_address, pin)`` is the room's own check, with its lockout."""
        self._store, self._check_pin, self._pin_required = store, check_pin, pin_required
        self._lock = threading.RLock()            # a PIN check and its new token are one step against revoke
        self.on_revoke: list[Callable[[], object]] = []
        self._homes: OrderedDict[str, float] = OrderedDict()    # address -> when somebody was last signed in there

    def pin_required(self) -> bool:
        return self._pin_required()

    def session(self, request: Request) -> Session | None:
        app = request.app()
        row = self._store.token(app["token"])
        user = self._store.user(row["user_id"]) if row else None
        if row is None or user is None:
            return None
        with self._lock:
            self._homes[request.client] = time.monotonic()
            self._homes.move_to_end(request.client)
            while len(self._homes) > MAX_HOMES:
                self._homes.popitem(last=False)
        return Session(row["digest"][:32], user, row["device_id"] or app["deviceid"], row["device"] or app["device"],
                       row["client"] or app["client"], app["version"] or row["version"], request.client)

    def trusted_place(self, request: Request) -> bool:
        """For pictures, which many apps ask for with no sign-in: is anybody signed in at that address?"""
        if request.session is not None or not self._pin_required():
            return True
        with self._lock:
            seen = self._homes.get(request.client)
        return seen is not None and time.monotonic() - seen < HOME_SECONDS

    def sign_in(self, request: Request, name: object, pin: object) -> tuple[str, Session]:
        with self._lock:
            # A room without a PIN trusts whoever is on the network, not a web page that reached it
            # through somebody's browser: that one needs the PIN, or approval by Quick Connect.
            needed = self._pin_required() or origin_place(request.headers.get("origin", "")) != "home"
            if needed and not self._check_pin(request.client, str(pin or "")):
                raise HttpError(401, "Use the House PIN as the password")
            return self.grant(request, name)

    def grant(self, request: Request, name: object, app: dict[str, Any] | None = None) -> tuple[str, Session]:
        """A sign-in already approved: by the PIN above, or by a person in the room (Quick Connect)."""
        with self._lock:
            person = clean_name(name)
            if not person:
                raise HttpError(400, "Type a name")
            user = self._store.ensure_user(person)
            if user is None:
                raise HttpError(403, "This house already has as many people as it can hold")
            token, app = secrets.token_hex(16), dict(app or request.app())
            self._store.add_token(token, user.id, app)
            return token, Session(digest(token)[:32], user, app["deviceid"], app["device"],
                                  app["client"], app["version"], request.client)

    def sign_out(self, request: Request) -> None:
        row = self._store.token(request.app()["token"])
        if row:
            self._store.drop_token(row["digest"])

    def revoke_all(self) -> None:
        """The host signed everyone out: every app must sign in again with the new PIN."""
        with self._lock:
            self._store.drop_all_tokens()
            self._homes.clear()
        for done in self.on_revoke:
            done()
