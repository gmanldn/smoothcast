"""The room's delivery of films from the home's own media servers (#493).

``portal_media`` asks here when a queued item is one of ``server_films``. Errors are the ones
delivery already answers with; what is behind them loads on first use.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import server_films
from portal_errors import MediaError


def here(handler) -> Any:
    """What the room plays from those servers, for someone who may play it."""
    import portal_media_servers
    server = handler.server
    may = getattr(server, "participant_capabilities", None)
    token = getattr(handler, "_cookie_token", None)
    if callable(may) and callable(token):       # the room moving on by itself has no session to ask about
        who = token()
        if "room:write" not in may(server.session_participant(who), host=server.session_is_host(who)):
            raise MediaError(403, "The host lets guests look at these films, not play them")
    return portal_media_servers.service(server).here


def of_server(handler, path: str, what: str) -> float:
    """``begin``, ``length`` or ``away`` of a film on the home's media server; 0 for a file of this computer."""
    return getattr(here(handler), what)(path) if server_films.parts(path) else 0.0


def rest() -> float:
    """Seconds until a server that went away is asked again."""
    import media_servers
    return media_servers.REST + 1.0


@contextmanager
def _feed(handler, path) -> Iterator[Any]:
    from media_servers_http import ServerError
    try:
        with here(handler).feed(str(path)) as feed:
            yield feed
    except ServerError as exc:
        raise MediaError(404 if exc.status == 404 else 503, exc.message) from None


def subtitles(handler, path) -> Any:
    """The server's own subtitles for its film; None for a file of this computer."""
    return here(handler).subtitles() if server_films.parts(path) else None


@contextmanager
def opened(handler, path) -> Iterator[tuple[Any, int, Callable[[], str]]]:
    """``(file, size, its generation)``, as ``portal_media`` has them for a file."""
    import server_film_play
    with _feed(handler, path) as feed:
        yield server_film_play.Reader(feed), feed.total, lambda: hashlib.sha256(
            f"{path} {feed.total}".encode()).hexdigest()


def cast_source(host, media: str) -> Any:
    """What a Cast TV's converter reads, asked for on the thread that starts the cast; words say why not."""
    import portal_media_servers
    from media_servers_http import ServerError
    from streamer import StreamPreparationError
    server, owner = getattr(host._portal, "server", None), host.owner
    reason = server_films.refusal(media, owner.bound_port(), cfg=host.cfg)
    if reason or server is None:
        raise StreamPreparationError(reason or "The room is not ready yet. Try again.", code="media.probe_failed")
    films, cast = portal_media_servers.service(server).here, owner.cast_session

    def look() -> tuple[str, float] | None:
        """``(state, position)`` on the TV, "" while there is nothing to say; None once this cast is over."""
        playback = owner.room.snapshot()["playback"]
        if owner.cast_session != cast or playback["item"] != media or playback["status"] == "idle":
            return None
        shown = None if owner.loading() else owner.playback_display(media)
        if shown is None:
            return "", 0.0
        paused = playback["status"] == "paused" or shown[2] == "PAUSED"
        return "paused" if paused else "playing", float(shown[0] or 0.0)
    try:
        return films.for_tv(media, cast, look)
    except ServerError as exc:
        raise StreamPreparationError(exc.message, code="media.probe_failed") from None


def cast_subtitles(host, media: str) -> dict | None:
    """The Live card's facts for such a film on a TV, which is sent none of its subtitles."""
    if server_films.parts(media) is None:
        return None
    found = getattr(getattr(host._portal, "server", None), "media_servers", None)
    if found is None or not found.here.has_words(media):
        return None
    return {"state": "elsewhere", "text": server_films.NO_SUBTITLES}


@contextmanager
def ffmpeg_source(handler, path) -> Iterator[tuple[list[str], Callable[[], bool]]]:
    """FFmpeg's input for such a film, and whether its server was lost.

    The address is random, answers this computer only and ends here with the conversion.
    """
    import growing_http
    with _feed(handler, path) as feed:
        url = growing_http.publish(feed)
        try:
            yield [*server_films.demuxer(path), "-i", url], lambda: feed.lost
        finally:
            growing_http.unpublish(url)
