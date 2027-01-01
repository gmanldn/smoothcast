"""Open a subtitle file from the room page for the film on the TV (#8528). GTK-free.

The page sends an SRT or WebVTT file. It is checked and rewritten as plain SRT, kept
in private storage under a generated name, and shown through the ordinary subtitle
restart. It belongs to one cast: the port removes it when that cast ends, and
``sweep`` removes what a killed run left behind.
"""
from __future__ import annotations

import base64
import binascii
from pathlib import Path
import unicodedata

import error_log
import paths
from portal_errors import PortalRequestError
from subtitle_encoding import SubtitleEncodingError
import subtitle_upload

MAX_BODY = subtitle_upload.MAX_UPLOAD_BYTES * 4 // 3 + 4096  # base64 and its JSON envelope
NAME_CHARS = 80
PICKER_INDEX = 8189  # beside the indexes in cast_receiver_subtitles, which imports this module
WRONG_TYPE = "Choose an .srt or .vtt subtitle file."
CHANGED = "Playback changed. Check what is playing, then open the file again."
UNSUPPORTED = "This playback cannot show a subtitle file."
UNREAD = "The subtitle file could not be read. Open it again."
UNUSABLE = "SmoothCast cannot use this subtitle file. Save it as SRT or WebVTT in UTF-8 and open it again."
UNSAVED = "The subtitle file could not be saved on the SmoothCast computer."
STARTING = "The TV or speaker is still starting this. Open the file again in a moment."
LISTED = "The TV or speaker is busy. The file is in the subtitle list; choose it there in a moment."
OPENED = "Subtitle file opened. The picture restarts at this point to show it."


def folder() -> Path:
    return paths.data_dir() / "opened-captions"


def remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        error_log.log("An opened subtitle file could not be removed", exc_info=True,
                      code="cast.backend_failure")


def sweep() -> None:
    """Startup only: files a killed run left behind. Only names this module generates."""
    try:
        for old in folder().glob("caption-*.srt"):
            remove(old)
    except OSError:
        error_log.log("Opened subtitle files could not be removed", exc_info=True,
                      code="cast.backend_failure")


def clean_name(name: object) -> str:
    """The file's own name for the picker: no folders, control or markup characters."""
    if not isinstance(name, str):
        raise PortalRequestError(400, WRONG_TYPE)
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c not in "<>{}" and not unicodedata.category(c).startswith("C"))
    suffix = Path(name).suffix
    if suffix.lower() not in (".srt", ".vtt"):
        raise PortalRequestError(400, WRONG_TYPE)
    return name[:-len(suffix)][:NAME_CHARS] + suffix.lower()


def stage(name: str, data: object) -> Path:
    """Check the file and keep it privately; raises with a plain reason."""
    try:
        raw = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
    except (binascii.Error, ValueError) as exc:
        raise PortalRequestError(400, UNREAD) from exc
    target = folder()
    try:
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        return subtitle_upload.stage_uploaded_sidecar(raw, Path(name).suffix, target)
    except SubtitleEncodingError as exc:
        if isinstance(exc.__cause__, OSError):
            raise PortalRequestError(507, UNSAVED) from exc
        raise PortalRequestError(400, UNUSABLE) from exc
    except OSError as exc:
        raise PortalRequestError(507, UNSAVED) from exc


def _read(handler) -> dict:
    try:
        return handler._body(max_bytes=MAX_BODY)
    except PortalRequestError as exc:
        words = "Choose a subtitle file up to 5 MB." if exc.status == 413 else UNREAD
        raise PortalRequestError(exc.status, words) from exc


def respond(handler) -> None:
    """POST /api/subtitles/open, already authorised. The file is checked off the owner thread."""
    path = None
    try:
        body = _read(handler)
        name = clean_name(body.get("name"))
        session = body.get("expected_session_id")
        if not isinstance(session, str) or not session:
            raise PortalRequestError(400, CHANGED)
        path = stage(name, body.get("data"))
        message = handler.server.dispatch("subtitle_open", {
            "path": path, "name": name, "expected_session_id": session})
    except PortalRequestError as exc:
        if path is not None and exc.status < 500:  # a timeout may still run it: sweep has that one
            remove(path)
        code = exc.code or ("subtitle.unreadable" if exc.status in (400, 413) else "subtitle.unavailable")
        return handler._error(exc.status, exc.message, code=code)
    except Exception:  # noqa: BLE001 - the room may still take the file, so it stays until the next sweep
        error_log.log("Opening a subtitle file failed", exc_info=True, code="cast.backend_failure")
        return handler._error(503, "SmoothCast could not open the subtitle file. Try again.",
                              code="internal.unexpected")
    return handler._send(202, {"ok": True, "message": message})


def apply(w, payload: dict) -> str:
    """On the room owner's thread: offer the file to the film the person was looking at."""
    if payload.get("expected_session_id") != w.fence.snapshot()[0]:
        raise PortalRequestError(409, CHANGED)
    if w.owner.loading():
        raise PortalRequestError(409, STARTING)
    item = w.owner.room.snapshot()["playback"]["item"]
    if not item or not w.owner.offer_opened_subtitles(item, payload["path"], payload["name"]):
        raise PortalRequestError(409, UNSUPPORTED)
    accepted = w.owner.handle("subtitles", {"index": PICKER_INDEX}, load_wait=2.5).get("accepted")
    w._publish_portal_status()
    return OPENED if accepted else LISTED
