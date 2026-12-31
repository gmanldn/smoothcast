"""``/api/screens/preparation``: make a song ready for singing, started by the host only (#10196)."""
from __future__ import annotations

import threading
from urllib.parse import parse_qs, urlsplit

import portal_media
import portal_screens

HOST_ONLY = "Only the SmoothCast computer can prepare songs"
MAX_SONGS = 100
SOUND = (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".aif", ".aiff", ".ape", ".wv")


_making = threading.Lock()


def preparer(server, songs):
    """The room's one owner of this work, made on first use; it goes on with unfinished songs."""
    with _making:
        if server.preparer is None:
            import karaoke_prepare
            server.preparer = karaoke_prepare.Preparer(songs, closing=server.stopping)
        return server.preparer


def respond(handler, method: str, *, songs, key, rows, resolve) -> None:
    """How far a song is, for everyone in the room; one order from the host for a POST."""
    server, session = handler.server, key(handler)
    host = bool(server.session_key_has_capability(session, "room:host"))
    if method == "POST" and not host:
        raise portal_screens.ScreenError(403, HOST_ONLY)
    body = handler._body() if method == "POST" else {}
    item = (body.get("item") if method == "POST" else
            next(iter(parse_qs(urlsplit(handler.path).query, max_num_fields=4).get("item", [])), None))

    def path(row: str) -> str:
        return resolve(handler, row, allow_cached=False, cache_result=False)["path"]

    media = path(item) if isinstance(item, str) and item else None
    owner = preparer(server, songs(server))
    if method == "POST":
        op = body.get("op")
        apply(owner, op, media, songs_waiting(rows(handler), path) if op == "start_queue" else [])
    handler._send(200, {"ok": True, "can_control": host, **owner.view(media)})


def apply(owner, op: object, media: str | None, waiting: list[str]) -> None:
    """One order from the host; ``waiting`` are the songs of the room's queue, resolved by the host."""
    if op == "install":
        owner.install()
    elif op == "cancel" and media:
        owner.cancel(media)
    elif op == "cancel_all":
        owner.cancel(None)
    elif op in ("start", "start_queue"):
        songs = [media] if op == "start" and media else waiting if op == "start_queue" else []
        if not songs:
            raise portal_screens.ScreenError(409, "There is no song file to prepare")
        reason = owner.start(songs)
        if reason:
            raise portal_screens.ScreenError(409, reason)
    else:
        raise portal_screens.ScreenError(400, "Unknown preparation action")


def songs_waiting(rows: list[dict], resolve) -> list[str]:
    """Paths of the queue's sound files. Films are left to the button for one item."""
    found = []
    for row in rows[:MAX_SONGS]:
        try:
            media = resolve(row["id"])
        except (portal_media.MediaError, portal_screens.ScreenError):
            continue
        if media.lower().endswith(SOUND):
            found.append(media)
    return found

