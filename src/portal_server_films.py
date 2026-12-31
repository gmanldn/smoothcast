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


@contextmanager
def _feed(handler, path) -> Iterator[Any]:
    from media_servers_http import ServerError
    try:
        with here(handler).feed(str(path)) as feed:
            yield feed
    except ServerError as exc:
        raise MediaError(404 if exc.status == 404 else 503, str(exc)) from None


def begin(handler, path: str) -> float:
    """Where that server last saw its film stop."""
    return here(handler).begin(path)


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
