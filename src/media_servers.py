"""The Jellyfin, Emby or Plex servers a home already runs, for the room to pick films from (#493).

The host types an address and signs in once. The sign-in token goes to one private state file, like
the TMDB key, and is never logged or put in a reply. Each request to a server runs on the shared
network lane inside a deadline; a server that does not answer is left alone for a while, so a
switched-off one costs the room nothing. The room steers only what the room itself started.
"""
from __future__ import annotations

import math
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cache_privacy
import media_servers_jellyfin
import media_servers_plex
import media_servers_http as web
import paths
import task_runtime
from media_servers_http import Copy, Player, Server, ServerError
from store import Store

if TYPE_CHECKING:
    import server_film_play

MAX_SERVERS = 4
PAGE = 12
MAX_OFFSET = 20_000
DEADLINE = 6.0
REST = 20.0                                     # how long a silent server is left alone
WORDS_SECONDS = 30.0
CODE_SECONDS = 600.0
START_SECONDS = 45.0                            # a TV app may take this long to report a film it was sent
MAX_POSTERS = 64
MAX_STARTED = 32
CLIENTS: dict[str, Any] = {"jellyfin": media_servers_jellyfin, "emby": media_servers_jellyfin,
                           "plex": media_servers_plex}
LISTS = ("latest", "unfinished", "everything")
ACTIONS = ("pause", "resume", "seek", "stop", "next")


@dataclass
class _Started:
    """What the room sent to one app. Later episodes of the same show still count as the room's."""
    film: str
    title: str
    show: str
    duration: float
    sent: float
    seen: bool = False


@dataclass(frozen=True)
class _Code:
    base: str
    kind: str
    name: str
    device: str
    secret: str
    until: float


class MediaServers:
    def __init__(self, path: Path | None = None, *, runtime: Any = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._path = path
        self._runtime = runtime
        self._clock = clock
        self._lock = threading.RLock()
        self._saved: list[Server] | None = None
        self._resting: dict[str, float] = {}
        self._codes: dict[str, _Code] = {}
        self._started: dict[tuple[str, str], _Started] = {}
        self._posters: OrderedDict[tuple[str, str], tuple[bytes, str]] = OrderedDict()
        self._here: Any = None

    # -- saved connections -------------------------------------------------------------------------
    def _file(self) -> Path:
        return self._path if self._path is not None else paths.state_dir() / "media-servers.json"

    def servers(self) -> list[Server]:
        with self._lock:
            if self._saved is None:
                rows = Store(self._file(), schema=None).read().get("servers")
                self._saved = [s for row in (rows if isinstance(rows, list) else [])[:MAX_SERVERS]
                               if (s := _load(row)) is not None]
            return list(self._saved)

    def _save(self, servers: list[Server]) -> None:
        cache_privacy.write_private_json_atomic(self._file(), {"servers": [asdict(s) for s in servers]})
        self._saved = servers

    def _server(self, ident: object) -> Server:
        found = next((s for s in self.servers() if s.id == ident), None)
        if found is None:
            raise ServerError("That server is not connected to this room any more.", status=404)
        return found

    def public(self) -> list[dict[str, str]]:
        return [{"id": s.id, "name": s.name, "kind": s.kind} for s in self.servers()]

    def for_host(self) -> list[dict[str, str]]:
        return [{"id": s.id, "name": s.name, "kind": s.kind, "address": s.base} for s in self.servers()]

    # -- the host signs in and out -----------------------------------------------------------------
    def add(self, typed: object, name: object, password: object) -> None:
        if not isinstance(name, str) or not name.strip() or not isinstance(password, str) \
                or len(name) > 200 or len(password) > 500:
            raise ServerError("Type the name and password you use on that server.", status=400)
        base, device = self._new(typed), secrets.token_hex(16)

        def work() -> None:
            kind, title = media_servers_jellyfin.identify(base)
            self._keep(base, kind, title, device, CLIENTS[kind].sign_in(base, device, name.strip(), password))
        self._wait(self._submit(work, 2 * DEADLINE), 2 * DEADLINE)

    def add_plex(self, typed: object, token: object) -> None:
        """With the token of a Plex account, or with none where the server lets this computer in by itself."""
        if not isinstance(token, str):
            raise ServerError("Paste the server's token, or leave it empty.", status=400)
        base, device = self._new(typed, media_servers_plex.DEFAULT_PORT), secrets.token_hex(16)

        def work() -> None:
            title, kept = media_servers_plex.sign_in(base, device, token.strip())
            self._keep(base, "plex", title, device, ("", kept))
        self._wait(self._submit(work, 2 * DEADLINE), 2 * DEADLINE)

    def quick_start(self, typed: object) -> tuple[str, str]:
        """``(ticket, code)``: the host types the code into an app already signed in to that server."""
        base, device = self._new(typed), secrets.token_hex(16)

        def work() -> tuple[str, str]:
            kind, title = media_servers_jellyfin.identify(base)
            code, secret = media_servers_jellyfin.quick_start(base, device)
            ticket = secrets.token_hex(8)
            with self._lock:                    # one at a time: a new code replaces the last
                self._codes = {ticket: _Code(base, kind, title, device, secret, self._clock() + CODE_SECONDS)}
            return ticket, code
        return self._wait(self._submit(work, 2 * DEADLINE), 2 * DEADLINE)

    def quick_finish(self, ticket: object) -> bool:
        """True once the code was typed and the connection is saved; False while waiting."""
        with self._lock:
            code = self._codes.get(ticket) if isinstance(ticket, str) else None
        if code is None or code.until < self._clock():
            raise ServerError("That code has expired. Ask for a new one.", status=410)

        def work() -> bool:
            signed = media_servers_jellyfin.quick_finish(code.base, code.device, code.secret)
            if signed is None:
                return False
            with self._lock:
                if self._codes.pop(str(ticket), None) is None:
                    return True                 # an overlapping check collected it
            self._keep(code.base, code.kind, code.name, code.device, signed)
            return True
        return self._wait(self._submit(work))

    def remove(self, ident: object) -> None:
        server = self._server(ident)
        with self._lock:
            self._save([s for s in self.servers() if s.id != server.id])
            self._started = {key: row for key, row in self._started.items() if key[0] != server.id}
        self._submit(lambda: _quietly(CLIENTS[server.kind].sign_out, server))   # nobody waits for it

    def _new(self, typed: object, port: int = media_servers_jellyfin.DEFAULT_PORT) -> str:
        base = web.address(typed, port)
        if len(self.servers()) >= MAX_SERVERS and all(s.base != base for s in self.servers()):
            raise ServerError(f"This room can hold {MAX_SERVERS} servers. Remove one first.", status=409)
        return base

    def _keep(self, base: str, kind: str, name: str, device: str, signed: tuple[str, str]) -> None:
        user, token = signed
        with self._lock:                        # signing in to the same address again replaces it
            others = [s for s in self.servers() if s.base != base]
            old = next((s for s in self.servers() if s.base == base), None)
            ident = old.id if old else secrets.token_hex(4)
            self._save([*others, Server(ident, kind, name, base, user, device, token)])
            self._resting.pop(ident, None)
        if old:
            self._submit(lambda: _quietly(CLIENTS[old.kind].sign_out, old))     # its earlier sign-in is no use now

    # -- films -------------------------------------------------------------------------------------
    def films(self, words: str = "", which: str = "latest", offset: int = 0,
              server: object = None, show: object = None) -> dict[str, Any]:
        """A page from every server (or one), each server's part separate so one can fail alone."""
        offset = max(0, min(offset, MAX_OFFSET))
        asked = [self._server(server)] if server is not None else self.servers()

        def ask(one: Server) -> Future | None:
            client = CLIENTS[one.kind]
            if show is not None:
                ident = web.film_id(show)
                return self._ask(one, lambda: client.episodes(one, ident, offset, PAGE))
            if words:
                return self._ask(one, lambda: client.search(one, words, offset, PAGE))
            page = getattr(client, which if which in LISTS else "latest")
            return self._ask(one, lambda: page(one, offset, PAGE))

        waiting = [(one, ask(one)) for one in asked]
        end = self._clock() + DEADLINE
        parts = []
        for one, future in waiting:
            part: dict[str, Any] = {"id": one.id, "name": one.name, "kind": one.kind, "films": [], "more": False}
            try:
                rows, part["more"] = self._answer(one, future, end - self._clock())
                part["films"] = [asdict(row) for row in rows]
            except ServerError as exc:
                part["error"] = str(exc)
            parts.append(part)
        return {"servers": parts}

    def poster(self, ident: object, film: object) -> tuple[bytes, str]:
        one, name = self._server(ident), web.film_id(film)
        with self._lock:
            held = self._posters.get((one.id, name))
        if held is None:
            held = self._now(one, lambda: CLIENTS[one.kind].poster(one, name))
            with self._lock:
                self._posters[(one.id, name)] = held
                while len(self._posters) > MAX_POSTERS:
                    self._posters.popitem(last=False)
        return held

    # -- playing them here -------------------------------------------------------------------------
    @property
    def here(self) -> server_film_play.Films:
        """Those the room plays on its own screens; made on first use to keep start-up light."""
        import server_film_play
        with self._lock:
            if self._here is None:
                self._here = server_film_play.Films(self, self._clock)
            return self._here

    def copy(self, ident: object, film: object) -> Copy:
        one, name = self._server(ident), web.film_id(film)
        return self._now(one, lambda: CLIENTS[one.kind].copy(one, name))

    def pieces(self, ident: str, of: Copy) -> Callable[[int, int, float], tuple[bytes, int]]:
        """Reads parts of that film's file. A server removed in the meantime gives no more of it."""
        self._server(ident)

        def ask(first: int, count: int, seconds: float) -> tuple[bytes, int]:
            one = self._server(ident)
            return CLIENTS[one.kind].piece(one, of, first, count, seconds)
        return ask

    def words(self, ident: str, of: Copy, number: int) -> bytes:
        one = self._server(ident)               # taking a track out of a large film takes the server a while
        return CLIENTS[one.kind].words(one, of, number, WORDS_SECONDS)

    def report(self, ident: str, of: Copy, play: str, event: str, position: float, paused: bool) -> None:
        one = self._server(ident)
        try:
            CLIENTS[one.kind].report(one, of, play, event, position, paused)
        except ServerError as exc:
            self._rest(one, exc)
            raise

    def later(self, ident: str, work: Callable[[], None]) -> bool:
        """Run *work* for that server without waiting; False when it is being left alone or gone."""
        with self._lock:
            if self._resting.get(ident, 0.0) > self._clock() or all(s.id != ident for s in self.servers()):
                return False
        return self._submit(work, None) is not None

    # -- apps --------------------------------------------------------------------------------------
    def players(self, ident: object) -> list[dict[str, Any]]:
        """Apps to choose from. What an app plays is told only when the room started it."""
        one = self._server(ident)
        found = self._now(one, lambda: CLIENTS[one.kind].players(one))
        return [self._player(one, row) for row in found]

    def _player(self, one: Server, row: Player) -> dict[str, Any]:
        public: dict[str, Any] = {"id": row.id, "name": row.name, "app": row.app, "busy": bool(row.film)}
        started = self._follow(one, row)
        if started is not None:
            public["playing"] = {"film": started.film, "title": started.title, "position": row.position,
                                 "duration": row.duration or started.duration, "paused": row.paused,
                                 "starting": not started.seen}
        return public

    def _follow(self, one: Server, row: Player) -> _Started | None:
        """The room's film on that app, forgotten once the app stops it or shows something else."""
        key = (one.id, row.id)
        with self._lock:
            started = self._started.get(key)
            if started is None:
                return None
            if row.film and (row.film == started.film or row.show and row.show == started.show):
                started.film, started.title, started.seen = row.film, _title(row.show, row.title), True
                started.duration = row.duration or started.duration
                return started
            if not started.seen and self._clock() - started.sent < START_SECONDS:
                return started                  # still opening, perhaps over an earlier film
            del self._started[key]
            return None

    def play(self, ident: object, film: object, player: object, start: float | None = None,
             replace: bool = False) -> str:
        """Start *film* on that app; at the server's own resume point unless *start* is given.

        An app showing something the room did not start is left alone unless *replace* is true.
        """
        one, name, app = self._server(ident), web.film_id(film), web.film_id(player)

        def work() -> str:
            client = CLIENTS[one.kind]
            row = client.film(one, name)        # only a film this account may see, never another kind of item
            target = self._target(client.players(one), app)
            if target.film and not replace and self._follow(one, target) is None:
                raise ServerError(f"{target.name} is already playing something.", status=409)
            begin = row.position if start is None else min(start, row.duration or start)
            before = self._remember((one.id, app), _Started(name, _title(row.show, row.title), row.show,
                                                            row.duration, self._clock()))
            try:                                # noted first: a late answer may still have started it
                client.play(one, app, name, begin)
            except ServerError as exc:
                if not exc.down:
                    self._remember((one.id, app), before)
                raise
            return f"Sent to {target.name}."
        return self._now(one, work)

    def _remember(self, key: tuple[str, str], started: _Started | None) -> _Started | None:
        """Note what the room sent to that app; returns what was noted before."""
        with self._lock:
            before = self._started.pop(key, None)
            while len(self._started) >= MAX_STARTED:
                del self._started[next(iter(self._started))]
            if started is not None:
                self._started[key] = started
            return before

    def steer(self, ident: object, player: object, action: object, value: float = 0.0) -> None:
        one, app = self._server(ident), web.film_id(player)
        if not isinstance(action, str) or action not in ACTIONS:
            raise ServerError("That is not something this app can be told.", status=400)

        def work() -> None:
            client = CLIENTS[one.kind]
            if self._follow(one, self._target(client.players(one), app)) is None:
                raise ServerError("The room did not start what that app plays now.", status=409)
            client.steer(one, app, action, value)
        self._now(one, work)

    @staticmethod
    def _target(rows: list[Player], app: str) -> Player:
        found = next((row for row in rows if row.id == app), None)
        if found is None:
            raise ServerError("That app is no longer connected. Open it on the TV and choose again.", status=409)
        return found

    # -- bounded work off the request thread -------------------------------------------------------
    def _submit(self, work: Callable[[], Any], seconds: float | None = DEADLINE) -> Future | None:
        """The runtime's futures drop errors, so the answer carries its own: ``(value, error)``."""
        def outcome(_scope: Any) -> tuple[Any, BaseException | None]:
            try:
                return work(), None
            except Exception as exc:  # noqa: BLE001 - raised again in _wait, for the request that asked
                return None, exc
        runtime = self._runtime or task_runtime.shared()
        return runtime.submit("network", runtime.scope(seconds), outcome)

    def _ask(self, one: Server, work: Callable[[], Any]) -> Future | None:
        """None while *one* is being left alone after not answering."""
        with self._lock:
            if self._resting.get(one.id, 0.0) > self._clock():
                return None
        return self._submit(work)

    def _answer(self, one: Server, future: Future | None, seconds: float) -> Any:
        if future is None:
            with self._lock:
                left = math.ceil(self._resting.get(one.id, 0.0) - self._clock())
            raise ServerError(f"{one.name} is not answering right now. SmoothCast asks it again in "
                              f"{max(1, left)} second{'' if left <= 1 else 's'}.", down=True)
        try:
            return self._wait(future, seconds)
        except ServerError as exc:
            self._rest(one, exc)
            raise

    def _rest(self, one: Server, exc: ServerError) -> None:
        if exc.down:
            with self._lock:
                self._resting[one.id] = self._clock() + REST

    def _now(self, one: Server, work: Callable[[], Any]) -> Any:
        return self._answer(one, self._ask(one, work), DEADLINE)

    @staticmethod
    def _wait(future: Future | None, seconds: float = DEADLINE) -> Any:
        if future is None:
            raise ServerError("SmoothCast is closing.")
        try:
            answer = future.result(timeout=max(0.0, seconds))
        except (FutureTimeout, TimeoutError):
            answer = None
        if answer is None:                      # one still running is stuck on that server, so let it rest;
            raise ServerError("That server took too long to answer. Try again.",    # a queued one only met a
                              down=future.running())                                # busy lane
        value, error = answer
        if error is not None:
            raise error
        return value


def _title(show: str, title: str) -> str:
    return f"{show}: {title}" if show else title


def _quietly(work: Callable[[Server], None], server: Server) -> None:
    try:
        work(server)
    except ServerError:
        pass                                    # the server is gone or already forgot this sign-in


def _load(row: object) -> Server | None:
    try:
        found = Server(**row) if isinstance(row, dict) else None
    except TypeError:
        return None
    if found is None or found.kind not in CLIENTS or not all(isinstance(v, str) for v in asdict(found).values()):
        return None
    return found
