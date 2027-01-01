"""``POST /api/find/suggest``: Find search completion (#8909).

The library and the cached catalogue answer at once. ``online`` additionally
asks Wikidata, only while the owner's online title lookup setting is on.
"""
from __future__ import annotations

import sqlite3
import time

import find_suggest
import portal_external_art
import portal_find_watch

SECONDS = 3.0
_LOCAL_FAULTS = (OSError, ValueError, RuntimeError, StopIteration, sqlite3.Error)


def _library(server, query: str) -> dict:
    """Cached library rows only; never wait for other computers to answer."""
    try:
        stream = getattr(server, "library_search_stream", None)
        if stream is not None:
            events = stream(query, 20)
            try:
                return next(events)[1]  # yielded before any peer is asked
            finally:
                close = getattr(events, "close", None)  # only a generator has anything to release
                if close is not None:
                    close()
        engine = getattr(server, "library_search", None)
        return engine(query, 20, None) if engine is not None else {}
    except _LOCAL_FAULTS:
        return {}


def _allowed(server) -> bool:
    """Fail closed: a host that publishes no setting never looks titles up online."""
    enabled = getattr(server, "title_lookup_enabled", None)
    return callable(enabled) and enabled() is True


def _lookups(server) -> find_suggest.Lookups:
    found = getattr(server, "find_suggest_lookups", None)
    if found is None:
        found = server.find_suggest_lookups = find_suggest.Lookups()
    return found


def _remote(handler, query: str) -> list[dict]:
    url = find_suggest.wikidata_url(query)
    if url is None:
        return []
    server = handler.server
    key = server._session_key(handler._cookie_token() or "")

    def fetch_for(superseded):
        override = getattr(server, "find_suggest_fetch", None)  # tests supply a catalogue
        if override is not None:
            return override
        return portal_external_art._fetcher(
            getattr(server, "link_readiness_provider", None),
            lambda: superseded() or not server.session_key_active(key),
            time.monotonic() + SECONDS)  # per read: a wait for budget does not eat it

    return _lookups(server).search(key, url, fetch_for, query)


def post(handler, body: dict) -> None:
    query = find_suggest.clean(body.get("q"))
    if not query:
        return handler._error(400, "Type something to search.")
    server = handler.server
    cached = getattr(server, "find_lookup", None)
    local = find_suggest.local_rows(query, _library(server, query),
                                    cached(query) if callable(cached) else [])
    allowed = _allowed(server)
    remote = _remote(handler, query) if allowed and body.get("online") is True else []
    return handler._send(200, {"ok": True, "online": allowed,
                               "suggestions": find_suggest.merge(local, remote)})


PLAYLIST_MAX_BODY = 400 * 1024      # a 256 KiB playlist, JSON-escaped


def playlist(handler, body: dict) -> None:
    """Match an opened playlist file to the shared library; nothing is fetched or opened."""
    text, name = body.get("text"), body.get("name", "")
    if not isinstance(text, str) or not text.strip() or not isinstance(name, str) or len(name) > 255 \
            or set(body) - {"text", "name"}:
        return handler._error(400, "Choose an M3U, PLS or XSPF playlist file.")
    browser = getattr(handler.server, "library_browser", None)
    if browser is None:
        return handler._error(409, "This room has no shared library to match a playlist against.")
    try:
        found = browser.playlist(text, name.rsplit(".", 1)[-1].lower() if "." in name else "")
    except _LOCAL_FAULTS:
        return handler._error(503, "The library is busy. Try the playlist again in a moment.")
    if not found["ok"]:
        words = {"playlist too large": "That playlist is too large. The limit is 256 KB.",
                 "empty playlist": "That playlist is empty.",
                 "unknown format": "That file is not an M3U, PLS or XSPF playlist.",
                 "malformed playlist": "That playlist could not be read."}
        return handler._error(400, words.get(found["reason"], "That playlist could not be read."))
    return handler._send(200, {k: v for k, v in found.items() if k not in ("ok", "reason")})


_POSTS = {"find_playlist": playlist, "find_suggest": post, "find_watch": portal_find_watch.lookup,
          "tmdb_settings_update": portal_find_watch.save_key}
# The home's own media servers (#493), loaded on first use to keep start-up light.
_SERVER_POSTS = frozenset({"media_server_films", "media_server_players", "media_server_play",
                           "media_server_queue", "media_server_progress", "media_server_settings"})
HANDLERS = frozenset(_POSTS) | _SERVER_POSTS


def dispatch(handler, name: str, body: dict) -> None:
    """One ``do_POST`` entry for the Find pane's JSON routes."""
    if name in _SERVER_POSTS:
        import portal_media_servers
        return portal_media_servers.POSTS[name](handler, body)
    return _POSTS[name](handler, body)
