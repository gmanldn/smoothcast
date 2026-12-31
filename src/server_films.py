"""A film on the home's own media server, as an item in Up Next (#493).

The item is a path that names no file, the form a film on another SmoothCast computer has until its
copy arrives. Everything that reads queued files by itself therefore meets "no such file"; only code
that asks this module first can play one. The path says which server and which film, so Up Next
survives a restart; no address or sign-in is in it.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import paths

FOLDER = "server-films"                         # never made on disk
SUFFIXES = {                                    # and the one FFmpeg demuxer allowed to open each
    ".mp4": "mov", ".mov": "mov", ".3gp": "mov", ".mkv": "matroska,webm", ".webm": "matroska,webm", ".avi": "avi",
    ".ts": "mpegts", ".wmv": "asf", ".flv": "flv", ".mpg": "mpeg", ".ogv": "ogg"}
_SERVER = re.compile(r"[0-9a-f]{8}")
_FILM = re.compile(r"[0-9A-Za-z-]{1,64}")


CAST = frozenset({".mp4", ".mov", ".mkv", ".webm"})   # what the caster reads without a file (streamer.MESH_STREAM_SUFFIXES)
NOT_AS_IT_ARRIVES = ("A TV cannot be sent this kind of file from the home's media server; play it on a room screen, "
                     "or in the server's own app.")
NEEDS_THE_FILE = ("Music autogain, cropping black bars and deinterlacing need the film's file on this computer; switch them "
                  "off to send a film from the home's media server to the TV, or play it on a room screen.")


def refusal(path: object, port: object = None, where: str = "The chosen TV or speaker", cfg: dict | None = None) -> str:
    """Why this output cannot play *path*, and what to do instead; "" when it can."""
    if parts(path) is None:
        return ""
    if getattr(port, "SERVER_FILMS", False):
        if Path(str(path)).suffix not in CAST:
            return NOT_AS_IT_ARRIVES
        return NEEDS_THE_FILE if cfg and _needs_file(cfg) else ""
    return f"{where} cannot play a film from the home's media server; play it on a room screen, or in the server's own app."


def _needs_file(cfg: dict) -> bool:
    import settings
    picture = settings.PlaybackSettings.from_config(cfg)
    return settings.AudioSettings.from_config(cfg).music_autogain or picture.auto_crop or picture.auto_deinterlace


def item(server: str, film: str, suffix: str) -> str:
    made = str(paths.state_dir() / FOLDER / server / f"{film}{suffix}")
    if parts(made) is None:
        raise ValueError("not a server film")
    return made


def parts(path: object) -> tuple[str, str] | None:
    """``(server id, film id)`` of such an item; None for every other path."""
    if not isinstance(path, (str, Path)) or FOLDER not in str(path):
        return None
    found = Path(path)
    if (found.suffix not in SUFFIXES or not _FILM.fullmatch(found.stem) or not _SERVER.fullmatch(found.parent.name)
            or found.parent.parent != paths.state_dir() / FOLDER):
        return None
    return found.parent.name, found.stem


def demuxer(path: object) -> list[str]:
    """FFmpeg input options: only this room's loopback address, and only the container the item names.

    Without them a file made to look like a playlist could send FFmpeg to other addresses.
    """
    kind = SUFFIXES[Path(str(path)).suffix]
    return ["-protocol_whitelist", "http,tcp", "-reconnect", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "2",
            "-f", kind, *(("-enable_drefs", "0", "-use_absolute_path", "0") if kind == "mov" else ())]


def add(queue: Any, payload: dict) -> str:
    """Put one in Up Next. *queue* is the room's queue controller; the caller looked the film up."""
    import cast_first_paint
    import queue_duplicate
    import queue_metadata
    from portal_errors import PortalRequestError
    host, path = queue.w, payload.get("path")
    if not isinstance(path, str) or parts(path) is None:
        raise PortalRequestError(400, "That film is not valid.")
    notice = queue_duplicate.duplicate_notice(host.queue, host.now_playing, path, queue_metadata.portal_queue_id(path))
    if notice is not None:
        return notice
    queue._portal_note_display_name(path, payload.get("name"))
    cast_first_paint.note(host, path, payload.get("duration"))
    queue._portal_enqueue_contributed(path, queue._portal_contributor(payload), "server")
    if path not in host.queue:
        raise PortalRequestError(503, "The room could not accept this film. Retry shortly.")
    return "Added to Up Next."


def elsewhere() -> Any:
    """What the page's routes need for these films, loaded with the first one to keep start-up light."""
    import portal_server_films
    return portal_server_films


def of_server(handler: Any, path: str, what: str) -> float:
    """``begin`` or ``length`` of a film on the home's media server; 0 for a file of this computer."""
    return getattr(elsewhere().here(handler), what)(path) if parts(path) else 0.0
