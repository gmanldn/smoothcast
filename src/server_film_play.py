"""Play a film from the home's own media server on SmoothCast's own screens (#493).

The bytes come from that server a block at a time, with its token in a header, and are kept only in
a small memory cache. A screen gets them through the room's ordinary media route; FFmpeg gets them
through a random loopback address that ends with the conversion. How far the film got goes back to
the server, which decides by its own rule what counts as watched.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import film_subtitles
import language_prefs
import queue_metadata
import server_films
import task_runtime
from browser_range_source import BrowserRangeSource
from growing_file import Cancelled, Stalled
from media_servers_http import Copy, ServerError, Words
from tv_apps_media import Track

MAX_IDLE = 2                                    # films whose cached blocks are kept after the last reader left
MAX_KNOWN = 256
READ = 8.0                                      # one block, retries included
RETRY = 0.5
REST = 5.0
WATCHED = 10.0                                  # this long before anything is written: a look is not a viewing
EVERY = 10.0
FOLLOW = 2.0                                    # how often a TV's place is looked at, on this computer
GONE = 60.0                                     # a player that has said nothing for this long has left
MAX_PLAYS = 32
LOST = "The home's media server stopped answering. Check that it is on, then play the film again."


class Feed(BrowserRangeSource):
    """One film's bytes. ``lost`` is true from a failed read until one succeeds."""

    def __init__(self, total: int, ask: Callable[[int, int, float], tuple[bytes, int]],
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(total, self._block_of)
        self.http_range_window = 0              # the reader sets the pace, so nothing runs ahead of it
        self.lost, self._failed = False, 0.0
        self.users = 0
        self._ask, self._clock, self._pause = ask, clock, threading.Event()

    def _block_of(self, first: int, count: int, seconds: float) -> bytes:
        end = self._clock() + min(seconds, READ)
        if self.lost and self._clock() - self._failed < REST:
            raise Stalled(LOST)                 # FFmpeg asks again at once; one full wait was enough
        while True:
            try:
                data, total = self._ask(first, count, max(0.1, end - self._clock()))
            except ServerError as exc:
                self.lost, self._failed = True, self._clock()
                if not exc.down or self._pause.wait(min(RETRY, max(0.0, end - self._clock()))) \
                        or self._clock() >= end:
                    raise Stalled(str(exc)) from None
                continue
            if total != self.total:
                self.lost = True
                raise Stalled("The film changed on the server while it played.")
            self.lost = False
            return data

    def cancel(self) -> None:
        self._pause.set()
        super().cancel()


class Reader:
    """The feed as the room's file delivery reads files."""

    def __init__(self, feed: Feed) -> None:
        self._feed, self._at = feed, 0

    def seek(self, position: int) -> None:
        self._at = position

    def read(self, count: int) -> bytes:
        try:
            data = self._feed.read(self._at, count)
        except (Stalled, Cancelled):
            return b""                          # the body ends short, which a browser reports as a fault
        self._at += len(data)
        return data


class CastSource:
    """The feed as the caster reads a film that another computer holds (``mesh_playback_source``)."""

    is_mesh_source = True

    def __init__(self, feed: Feed, title: str, resume_at: float, release: Callable[[], None]) -> None:
        self.total, self.title, self.resume_at = feed.total, title, resume_at
        self.http_range_window = feed.http_range_window
        self.on_lost: Callable[[str], None] | None = None       # told once; FFmpeg alone would call it the film's end
        self._feed, self._release = feed, release
        self._lock = threading.Lock()
        self._url: str | None = None
        self._closed = False

    def input_url(self) -> str:
        import growing_http
        with self._lock:
            if self._closed:
                raise Cancelled()
            if self._url is None:
                self._url = growing_http.publish(self)
            return self._url

    def read(self, position: int, count: int, **limits: float) -> bytes:
        if self._closed:
            raise Cancelled()
        try:
            return self._feed.read(position, count, **limits)
        except Stalled:
            if self._feed.lost and not self._closed:
                tell, self.on_lost = self.on_lost, None
                if tell is not None:
                    tell(LOST)
            raise

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed, url, self._url = True, self._url, None
        if url is not None:
            import growing_http
            growing_http.unpublish(url)
        self._release()

    cancel = close


@dataclass
class _Play:
    """One player's viewing of one film."""
    order: int
    began: float                                # when it was first seen moving
    path: str
    play: str = field(default_factory=lambda: secrets.token_hex(16))
    heard: float = 0.0
    closed: bool = False
    position: float = 0.0
    sent: float | None = None                   # when the server last heard; None before the start is told
    paused: bool = False                        # what the server last heard


class Films:
    """What the room plays from the home's servers."""

    def __init__(self, servers: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self._servers, self._clock = servers, clock
        self._lock = threading.RLock()
        self._copies: OrderedDict[str, Copy] = OrderedDict()
        self._from_start: OrderedDict[str, None] = OrderedDict()
        self._feeds: OrderedDict[str, Feed] = OrderedDict()
        self._opened: OrderedDict[str, str] = OrderedDict()     # queue id -> path, for films whose bytes were asked for
        self._plays: OrderedDict[tuple[str, int], _Play] = OrderedDict()
        self._outbox: dict[str, list[tuple[str, str, float, bool]]] = {}
        self._away: OrderedDict[str, None] = OrderedDict()      # films whose server did not answer the last time
        self._orders = 0
        self._words: Subtitles | None = None
        self._tv: tuple[int, str] | None = None                 # the cast that is being followed

    # -- choosing ----------------------------------------------------------------------------------
    def choose(self, server: object, film: object, from_start: bool) -> dict[str, Any]:
        """Look the film up and give what Up Next needs to hold it."""
        copy = self._servers.copy(server, film)
        path = server_films.item(str(server), copy.film.id, copy.suffix)
        with self._lock:
            _keep(self._copies, path, copy, MAX_KNOWN)
            self._from_start.pop(path, None)
            if from_start:
                _keep(self._from_start, path, None, MAX_KNOWN)
        return {"path": path, "name": _name(copy), "duration": copy.film.duration}

    def begin(self, path: str) -> float:
        """Where to start: the server's own place now, unless the start was asked for. Never waits long."""
        with self._lock:
            if path in self._from_start:
                del self._from_start[path]      # said once; a later play carries on from where it stopped
                return 0.0
        try:
            film = self._copy(path, fresh=True).film
        except ServerError:
            return 0.0                          # the play itself will say that the server is not answering
        return film.position if not film.duration or film.position < film.duration - 5 else 0.0

    def length(self, path: str) -> float:
        try:
            return self._copy(path).film.duration
        except ServerError:
            return 0.0

    def away(self, path: str) -> float:
        """1 when the server was gone the last time this film was asked for."""
        with self._lock:
            return float(path in self._away)

    def _copy(self, path: str, *, fresh: bool = False) -> Copy:
        with self._lock:
            held = self._copies.get(path)
        if held is not None and not fresh:
            return held
        found = server_films.parts(path)
        if found is None:
            raise ServerError("That film is not valid.", status=404)
        copy = self._servers.copy(*found)
        with self._lock:
            _keep(self._copies, path, copy, MAX_KNOWN)
        return copy

    # -- the bytes ---------------------------------------------------------------------------------
    @contextmanager
    def feed(self, path: str) -> Iterator[Feed]:
        feed = self._take(path)
        try:
            yield feed
        finally:
            self._leave(path, feed)

    def _leave(self, path: str, feed: Feed) -> None:
        with self._lock:
            feed.users -= 1
            if feed.lost:
                _keep(self._away, path, None, MAX_KNOWN)
                if not feed.users and self._feeds.get(path) is feed:
                    del self._feeds[path]       # the next play looks at the server afresh
                    self._copies.pop(path, None)
                    feed.cancel()
            self._tidy()

    # -- on a Cast TV ------------------------------------------------------------------------------
    def for_tv(self, path: str, cast: int, look: Callable[[], tuple[str, float] | None]) -> CastSource:
        """The film for one start of a cast. *look* tells what the TV does; None once the cast is over."""
        start, copy = self.begin(path), self._copy(path)
        feed = self._take(path)
        source = CastSource(feed, _name(copy).removesuffix(copy.suffix), start, lambda: self._leave(path, feed))
        with self._lock:
            follow, self._tv = self._tv != (cast, path), (cast, path)
        if follow:                              # a jump starts the converter again, not the viewing
            runtime = task_runtime.shared()
            runtime.spawn_daemon("server-film-tv", runtime.scope(), lambda scope: self._follow(scope, path, cast, look))
        return source

    def _follow(self, scope: task_runtime.Scope, path: str, cast: int,
                look: Callable[[], tuple[str, float] | None]) -> None:
        item = queue_metadata.portal_queue_id(path)
        while (seen := look()) is not None:
            if seen[0]:
                self.watch("tv", cast, item, *seen, 0.0)
            if scope.wait(FOLLOW):
                return
        self.watch("tv", cast, item, "idle", 0.0, 0.0)
        with self._lock:
            if self._tv == (cast, path):
                self._tv = None

    def _take(self, path: str) -> Feed:
        with self._lock:
            _keep(self._opened, queue_metadata.portal_queue_id(path), path, MAX_KNOWN)
            feed = self._feeds.get(path)
        try:
            ident, _film = server_films.parts(path) or ("", "")
            ask = self._servers.pieces(ident, self._copy(path))     # refused once the server is removed
            if feed is None:
                feed = Feed(ask(0, 1, READ)[1], ask)
        except ServerError:
            with self._lock:
                _keep(self._away, path, None, MAX_KNOWN)
            raise
        with self._lock:
            feed = self._feeds.setdefault(path, feed)
            feed.users += 1
            self._feeds.move_to_end(path)
            if not feed.lost:
                self._away.pop(path, None)
        return feed

    def _tidy(self) -> None:
        idle = [path for path, feed in self._feeds.items() if not feed.users]
        for path in idle[:max(0, len(idle) - MAX_IDLE)]:
            self._feeds.pop(path).cancel()

    # -- subtitles ---------------------------------------------------------------------------------
    def subtitles(self) -> Subtitles:
        with self._lock:
            if self._words is None:
                self._words = Subtitles(self)
            return self._words

    def has_words(self, path: str) -> bool:
        """Whether the film is known to have subtitles. Asks nobody."""
        with self._lock:
            held = self._copies.get(path)
        return held is not None and bool(held.words)

    def words(self, path: str) -> tuple[Words, ...]:
        return self._copy(path).words

    def srt(self, path: str, number: int) -> str:
        ident, _film = server_films.parts(path) or ("", "")
        return self._servers.words(ident, self._copy(path), number).decode("utf-8", "replace").lstrip("\ufeff")

    # -- how far it got ----------------------------------------------------------------------------
    def watch(self, player: str, play_seq: int, item: str, state: str, position: float, duration: float) -> str:
        """One report from a player. Its registry's lock may be held, so this only takes notes.

        Returns a sentence when "ended" is not the film's end but the server going away.
        """
        now = self._clock()
        with self._lock:
            for key, row in list(self._plays.items()):      # it left, or was given something else
                if now - row.heard > GONE or key[0] == player and key != (player, play_seq):
                    self._close(self._plays.pop(key))
            path = self._opened.get(item)
            if path is None:
                return ""
            copy = self._copies.get(path)
            length = copy.film.duration if copy is not None else duration
            lost = (state == "error" and path in self._away or state == "ended" and bool(length)
                    and position < length - max(10.0, min(60.0, length * 0.05)))
            if lost:
                state = "error"
            found = self._plays.get((player, play_seq))
            if found is None or found.path != path or found.closed and state == "playing":
                if state in ("playing", "ended"):
                    self._orders += 1
                    found = self._plays[(player, play_seq)] = _Play(self._orders, now, path)
                    while len(self._plays) > MAX_PLAYS:
                        self._plays.popitem(last=False)
            if found is not None and not found.closed:
                found.heard = now
                self._note(found, state, length if state == "ended" and length else position, now)
            return LOST if lost else ""

    def _note(self, row: _Play, state: str, position: float, now: float) -> None:
        if state in ("playing", "paused", "ended"):
            row.position = position
        if state == "ended" and row.sent is None and self._writes(row):
            self._tell(row, "start", False)     # shorter than a look, but seen to its end
        if state in ("ended", "error", "idle"):
            self._close(row)
        elif not self._writes(row):
            return
        elif state == "playing" and row.sent is None:
            if now - row.began >= WATCHED:
                self._tell(row, "start", False)
                self._tell(row, "progress", False)      # the start alone does not move the place it keeps
        elif state == "playing" and (row.paused or now - (row.sent or 0.0) >= EVERY) \
                or state == "paused" and row.sent is not None and not row.paused:
            self._tell(row, "progress", state == "paused")

    def _writes(self, row: _Play) -> bool:
        """With one film on two screens, only the one started last says how far it is."""
        return not any(other.path == row.path and other.order > row.order and not other.closed
                       for other in self._plays.values())

    def _close(self, row: _Play) -> None:
        if row.sent is not None and not row.closed and self._writes(row):
            self._tell(row, "stop", False)      # one that was only looked at has nothing to say
        row.closed = True

    def _tell(self, row: _Play, event: str, paused: bool) -> None:
        """Hand one line to the network lane; the lines of a film go one at a time and in order."""
        row.sent, row.paused = self._clock(), paused
        line = (row.play, event, row.position, paused)
        waiting = self._outbox.get(row.path)
        if waiting is not None:                 # one is on its way: an older place in the queue is stale
            waiting[:] = [w for w in waiting if w[1] != "progress"] + [line]
            return
        self._outbox[row.path] = [line]
        ident, _film = server_films.parts(row.path) or ("", "")
        if not self._servers.later(ident, lambda: self._send(ident, row.path)):
            self._unsent(row.path)

    def _send(self, ident: str, path: str) -> None:
        while True:
            with self._lock:
                waiting = self._outbox.get(path)
                if not waiting:
                    self._outbox.pop(path, None)
                    return
                line = waiting.pop(0)
            try:
                self._servers.report(ident, self._copy(path), *line)
            except ServerError:
                self._unsent(path)
                return

    def _unsent(self, path: str) -> None:
        """The server is off: keep nothing for it. If the film plays on, it is told afresh later."""
        with self._lock:
            self._outbox.pop(path, None)
            for row in self._plays.values():
                if row.path == path:
                    row.sent = None


class Subtitles(film_subtitles.FilmSubtitles):
    """The server's own text subtitles, with the waiting and keeping the room's other films use."""

    def __init__(self, films: Films) -> None:
        super().__init__()
        self._films = films

    def tracks(self, film: Path) -> list[dict[str, Any]] | None:
        path = str(film)
        found = self._answer(("tracks", path), lambda: {"rows": _rows(_said(lambda: self._films.words(path)))})
        return None if found is None else found["rows"]

    def cues(self, film: Path, track: str, encoding: str = "") -> bytes | None:
        path = str(film)
        found = self._answer(("cues", path, track), lambda: {"json": self._fetch(path, track)})
        return None if found is None else found["json"]

    def pictures(self, *_asked: Any) -> bytes | None:
        raise film_subtitles.SubtitlesUnavailable("The home's media server gives these subtitles as words only")

    def _fetch(self, path: str, track: str) -> bytes:
        form = {f"in{w.number}": w.form for w in _said(lambda: self._films.words(path))}.get(track)
        if form is None:
            raise film_subtitles.SubtitlesUnavailable("The film has no such subtitle")
        rows = film_subtitles.cue_rows(_said(lambda: self._films.srt(path, int(track[2:]))), form)
        if not rows:
            raise film_subtitles.SubtitlesUnavailable("This subtitle has no lines that can be shown")
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def _said(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except ServerError as exc:
        raise film_subtitles.SubtitlesUnavailable(str(exc)) from None


def _rows(tracks: tuple[Words, ...]) -> list[dict[str, Any]]:
    """The picker's rows; "words" tells the pages that there is no styled or drawn form to offer."""
    return [{**row, "kind": "words"} for row in film_subtitles.describe([
        Track(w.number, "Subtitle", "subrip", {
            "Language": language_prefs.normalize(w.language) or w.language, "Title": w.title, "IsDefault": w.default,
            "IsForced": w.forced, "IsHearingImpaired": w.hearing}, inside=w.number) for w in tracks])]


def _name(copy: Copy) -> str:
    """As a file of that film would be named, which is what the room's titles are read from."""
    film = copy.film
    number = f" S{film.season:02}E{film.episode:02}" if film.season is not None and film.episode is not None else ""
    title = f"{film.show}{number} {film.title}" if film.show else film.title
    return f"{title} ({film.year}){copy.suffix}" if film.year and not film.show else title + copy.suffix


def _keep(held: OrderedDict[str, Any], key: str, value: Any, most: int) -> None:
    held[key] = value
    held.move_to_end(key)
    while len(held) > most:
        held.popitem(last=False)
