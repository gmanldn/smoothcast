"""Host-only: move a home's watched history from Plex's database in the room page (#10591).

The page sends the file in pieces, because these databases reach hundreds of megabytes. It is kept in a
private folder of this process, read off the request thread, and removed when the move is applied,
cancelled, refused or left alone; what a crash leaves behind goes at the next start. All state is here
and not in the page, so closing the page loses nothing. One move at a time.
"""
from __future__ import annotations

import contextlib
import errno
import functools
import os
import re
import secrets
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

import cache_policy
import error_log
import paths
import plex_library_import as importer
import portal_host_session
import portal_uploads
import task_runtime

LIMIT = 4 * 1024 ** 3                           # well above any real library
PIECE = 4 * 1024 ** 2
PIECE_TIMEOUT = 30                              # seconds without a byte, as for other uploads
QUIET = 10                                      # no piece for this long: its page is gone
RECEIVE_KEPT, PREVIEW_KEPT = 30 * 60, 2 * 60 * 60       # how long an abandoned file stays, in seconds
JOB_SECONDS = 3600.0                            # reading, matching or undoing: far beyond any real library
STAGED = "uploaded-library"                     # its name on disk; people see the name they chose
SHOWN_NAMES = 20                                # per reason; the full list is a download
HOST_ONLY = "Only the host computer can use this"
BUSY = "Another Plex file is already being moved. Wait for it to finish, or cancel it first."
TOO_LONG = "This computer was too busy to finish, so it was stopped. Nothing was changed. Try again."


class Refused(Exception):
    """An answer for the person at the page."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Dropped(Exception):
    """The move was cancelled or the room is closing."""


@dataclass
class _Move:
    id: str
    name: str
    size: int
    modified: int
    folder: Path
    lease: IO[bytes] | None
    touched: float
    step: str = "receiving"                     # receiving | checking | ready | applying
    received: int = 0
    writing: bool = False
    stage: str = ""
    share: float | None = None
    people: dict[str, str] = field(default_factory=dict)
    preview: dict[str, Any] | None = None
    problem: str = ""

    @property
    def file(self) -> Path:
        return self.folder / STAGED


def _root() -> Path:
    return paths.cache_dir() / "plex-move"


def tidy() -> None:
    """Remove what a crashed room left; a folder whose room still runs is locked and stays."""
    for old in _root().glob("run-*"):
        claim = cache_policy.claim_abandoned_scratch(old)
        if claim is not None:
            claim.close()
            shutil.rmtree(old, ignore_errors=True)


class Mover:
    def __init__(self, server: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._server, self._clock = server, clock
        self._lock = threading.Lock()
        self._move: _Move | None = None
        self._undoing = False
        self._outcome: dict[str, Any] | None = None     # how the last move or undo ended
        self._listing = ""                              # the last report in full, as plain lines
        self._undo: dict[str, Any] | None = None
        self._undo_known = False

    # -- what the page shows ---------------------------------------------
    def state(self) -> dict[str, Any]:
        if not self._undo_known:
            self._look_for_undo()
        with self._lock:
            move = self._move
            found: dict[str, Any] = {"step": "undoing" if self._undoing else "idle", "limit": LIMIT, "piece": PIECE,
                                     "outcome": self._outcome, "undo": self._undo}
            if move is not None:
                found |= {"step": move.step, "id": move.id, "name": move.name, "size": move.size,
                          "received": move.received, "stage": move.stage, "share": move.share,
                          "preview": move.preview, "problem": move.problem}
            return found

    def listing(self) -> str:
        return self._listing

    def _look_for_undo(self) -> None:
        try:
            receipt = importer.last()
        except (OSError, importer.PlexLibraryError, importer.sqlite3.Error):
            receipt = None                      # asked again when somebody presses Undo
        with self._lock:
            self._undo = {"at": receipt.at, "changed": receipt.changed} if receipt else None
            self._undo_known = True

    # -- receiving the file ----------------------------------------------
    def start(self, name: object, size: object, modified: object) -> dict[str, Any]:
        if not isinstance(name, str) or type(size) is not int or type(modified) is not int or size <= 0:
            raise Refused(400, "Choose the Plex database file first.")
        if size > LIMIT:
            raise Refused(413, f"That file is too large to be a Plex library (limit {LIMIT // 1024 ** 3} GB).")
        shown = re.sub(r"[\x00-\x1f\x7f]", "", name)[-120:] or "The file"
        with self._lock:
            if self._undoing:
                raise Refused(409, "The last move is being undone. Try again in a moment.")
            move = self._move
            if move is not None:
                self._continue(move, shown, size, modified)
            else:
                self._move = move = self._new(shown, size, modified)
                self._outcome, self._listing = None, ""
        self._watch(move)
        return self.state()

    def _continue(self, move: _Move, name: str, size: int, modified: int) -> None:
        """The same file again after its page was closed carries on; the old page's pieces no longer fit."""
        gone = not move.writing and self._clock() - move.touched >= QUIET
        if move.step != "receiving" or not gone:
            raise Refused(409, BUSY)
        if (move.name, move.size, move.modified) != (name, size, modified):
            raise Refused(409, f"{move.name} was only partly sent. Choose it again to carry on, or cancel it first.")
        move.id, move.touched = secrets.token_hex(16), self._clock()

    def _new(self, name: str, size: int, modified: int) -> _Move:
        try:
            tidy()
            root = paths.ensure_private(_root())
            if shutil.disk_usage(root).free < size + portal_uploads.MIN_FREE_BYTES:
                raise Refused(507, _no_room(size))
            folder = root / f"run-{secrets.token_hex(8)}"
            folder.mkdir(mode=0o700)
            move = _Move(secrets.token_hex(16), name, size, modified, folder,
                         cache_policy.hold_scratch_lease(folder), self._clock())
            os.close(os.open(move.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            return move
        except OSError as exc:
            raise Refused(503, "The file could not be stored on this computer. Check its disk, then try again.") from exc

    def receive(self, number: str, start: int, length: int, stream: Any) -> dict[str, Any]:
        """Append one piece. A piece cut off part way counts for what arrived."""
        with self._lock:
            move = self._mine(number, "receiving")
            if move.writing or start != move.received or not 0 < length <= min(PIECE, move.size - start):
                raise Refused(409, "That piece of the file does not fit. Choose the file again to carry on.")
            if shutil.disk_usage(move.folder).free < length + portal_uploads.MIN_FREE_BYTES:
                self._drop(move, _no_room(move.size - start))
                raise Refused(507, _no_room(move.size - start))
            move.writing = True
        written, failure = 0, None
        try:
            with open(move.file, "r+b") as out:
                out.seek(start)
                while written < length:
                    data = _some(stream, length - written)
                    out.write(data)
                    written += len(data)
        except Refused as exc:
            failure = exc
        except OSError as exc:
            full = exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1))
            failure = Refused(507, _no_room(move.size - start)) if full else \
                Refused(503, "The file could not be stored on this computer. Check its disk, then try again.")
            written = -1
        finally:                                # whatever happened, somebody can carry on or the watcher can tidy
            kept = self._put_down(move, written, str(failure))
        if not kept:
            raise Refused(409, "This move was cancelled.")
        if failure is not None:
            raise failure
        if move.received == move.size:
            self._begin(move, "receiving", "checking", {})
        return self.state()

    def _put_down(self, move: _Move, written: int, problem: str) -> bool:
        """A piece ended: count what arrived, or drop the move if the disk failed. False when it was cancelled."""
        with self._lock:
            move.writing, move.touched = False, self._clock()
            if self._move is not move:          # Windows could not delete the file while it was open
                _remove(move)
                return False
            if written < 0:
                self._drop(move, problem)
            else:
                move.received += written
            return True

    # -- previewing and applying -----------------------------------------
    def preview(self, number: object, people: object) -> dict[str, Any]:
        """Look again with other names: ``people`` maps a Plex account number to somebody here, or to nobody."""
        if not isinstance(people, dict) or not all(isinstance(name, str) for name in people.values()):
            raise Refused(400, "Say who each Plex person is here.")
        with self._lock:
            move = self._mine(number, "ready")
        self._begin(move, "ready", "checking", people)
        return self.state()

    def apply(self, number: object) -> dict[str, Any]:
        with self._lock:
            move = self._mine(number, "ready")
        self._begin(move, "ready", "applying", move.people)
        return self.state()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._move is not None:
                if self._move.step == "applying":
                    raise Refused(409, "It is being written now. You can undo it when it is done.")
                self._drop(self._move, "")
            self._outcome = None
        return self.state()

    def _begin(self, move: _Move, now: str, then: str, people: Mapping[str, str]) -> None:
        with self._lock:
            if self._move is not move or move.step != now:
                raise Refused(409, BUSY)
            move.step, move.people, move.problem, move.stage, move.share = then, dict(people), "", "", None
        self._submit(functools.partial(self._look, move, then == "applying"))

    def _look(self, move: _Move, write: bool, scope: task_runtime.Scope) -> None:
        def tell(stage: str, share: float | None) -> None:
            if scope.cancelled or self._closing() or self._move is not move:
                raise _Dropped
            move.stage, move.share = stage, share

        def named(text: str) -> str:
            return text.replace(STAGED, move.name)
        try:
            report, receipt = importer.run(move.file, apply_changes=write, people=move.people,
                                           scratch=move.folder, tell=tell)
        except _Dropped:                               # always before anything is written
            with self._lock:
                self._drop(move, "" if scope.revoked or self._closing() else TOO_LONG)
            return
        except Exception as exc:  # noqa: BLE001 - a background job has nobody to raise to; the page must not wait for ever
            text = named(str(exc)) if isinstance(exc, importer.PlexLibraryError) else _unexpected()
            with self._lock:
                if write and self._move is move:        # nothing was written, and the file is still good
                    move.step, move.problem, move.touched = "ready", text, self._clock()
                else:
                    self._drop(move, text)
            return
        seen = view(report, named)
        listing = named("\n".join(importer.summary(report)))
        if receipt is not None:
            self._look_for_undo()
        with self._lock:
            if self._move is not move:
                return
            self._listing = listing
            if receipt is None:
                move.step, move.preview, move.touched = "ready", seen, self._clock()
            else:
                self._drop(move, "")
                self._outcome = {"kind": "applied", "changed": receipt.changed, "preview": seen}
        if receipt is not None:
            self._tell_apps(receipt.items, receipt.lists)

    # -- undoing ---------------------------------------------------------
    def undo(self) -> dict[str, Any]:
        with self._lock:
            if self._move is not None or self._undoing:
                raise Refused(409, BUSY)
            self._undoing, self._outcome = True, None
        self._submit(self._take_back)
        return self.state()

    def _take_back(self, _scope: task_runtime.Scope) -> None:
        done: dict[str, Any] = {}
        try:
            done = importer.undo_last()
            outcome = {"kind": "undone", "restored": done["restored"],
                       "kept": [f"{row['person'] or 'House'}: {row['name']}" for row in done["kept"][:SHOWN_NAMES]],
                       "kept_count": len(done["kept"])}
        except Exception as exc:  # noqa: BLE001 - see _look
            text = str(exc) if isinstance(exc, importer.PlexLibraryError) else _unexpected()
            outcome = {"kind": "failed", "text": text}
        self._look_for_undo()
        with self._lock:
            self._undoing, self._outcome = False, outcome
        self._tell_apps(done.get("items", {}), done.get("lists", {}))

    # -- shared ----------------------------------------------------------
    def _tell_apps(self, items: Mapping[str, list[str]], lists: Mapping[str, Mapping[str, list[str]]]) -> None:
        """Apps that are open show the change at once. The move itself is already finished and safe."""
        service = getattr(self._server, "tv_apps", None)
        if service is None:
            return
        try:
            for uid, ids in items.items():
                service.sessions.user_data_changed(uid, ids)
            for uid, changed in lists.items():          # a playlist is only its owner's business
                service.sessions.library_changed(**changed, uid=uid or None)
        except Exception:  # noqa: BLE001 - an app that missed it shows the change when it next asks
            error_log.log(error_log.site_tag("other") + "TV apps could not be told about a move from Plex",
                          exc_info=True, code="runtime.background_job_failed")

    def _mine(self, number: object, step: str) -> _Move:
        move = self._move
        if move is None or move.id != number:
            raise Refused(409, "This move is no longer open. Choose the file again.")
        if move.step != step:
            raise Refused(409, BUSY)
        return move

    def _drop(self, move: _Move, problem: str) -> None:
        """Forget the move and its file. Caller holds the lock."""
        _remove(move)
        if self._move is move:
            self._move = None
            if problem:
                self._outcome = {"kind": "failed", "text": problem}

    def _submit(self, job: Callable[[task_runtime.Scope], None]) -> None:
        def ended(_result: object, error: BaseException | None) -> None:
            if error is None:                           # the job has said how it went
                return
            with self._lock:                            # it waited for a free worker until its time was up
                if self._undoing:
                    self._undoing, self._outcome = False, {"kind": "failed", "text": TOO_LONG}
                if self._move is not None:
                    self._drop(self._move, TOO_LONG)
        runtime = task_runtime.shared()
        if runtime.submit("disk", runtime.scope(deadline=JOB_SECONDS), job, ended) is None:
            with self._lock:
                self._undoing = False
                if self._move is not None:
                    self._drop(self._move, "")
            raise Refused(503, "SmoothCast is closing.")

    def _closing(self) -> bool:
        stopping = getattr(self._server, "stopping", None)
        return stopping is not None and stopping.is_set()

    def _watch(self, move: _Move) -> None:
        """Remove the file when nobody comes back for it, or when the room closes."""
        runtime = task_runtime.shared()

        def wait(scope: task_runtime.Scope) -> None:
            while self._move is move:
                over = scope.wait(1.0) or self._closing()
                with self._lock:
                    kept = {"receiving": RECEIVE_KEPT, "ready": PREVIEW_KEPT}.get(move.step)
                    if move.writing or kept is None:
                        if over:
                            return              # the piece or the job in hand sees it too, and removes the file
                    elif over or self._clock() - move.touched > kept:
                        self._drop(move, "" if over else f"{move.name} was left waiting, so it was removed. "
                                                         "Nothing was changed.")
        runtime.spawn_daemon("plex-move", runtime.scope(), wait, thread_name="sc-plex-move")


def _some(stream: Any, most: int) -> bytes:
    try:
        data = stream.read1(min(most, 1024 * 1024))
    except (OSError, ValueError) as exc:        # ValueError: the connection was already closed
        raise Refused(408, "The connection was lost. Choose the file again to carry on.") from exc
    if not data:
        raise Refused(400, "The connection was lost. Choose the file again to carry on.")
    return data


def _remove(move: _Move) -> None:
    if move.lease is not None:
        with contextlib.suppress(OSError):
            move.lease.close()
    shutil.rmtree(move.folder, ignore_errors=True)


def _no_room(size: int) -> str:
    needed = (size + portal_uploads.MIN_FREE_BYTES) // 1024 ** 2 + 1
    return f"There is not enough free space on this computer: it needs {needed:,} MB. Nothing was changed."


def _unexpected() -> str:
    error_log.log(error_log.site_tag("other") + "A move from Plex failed", exc_info=True,
                  code="runtime.background_job_failed")
    return "Something went wrong in SmoothCast. Nothing was changed."


# -- the report in plain words -------------------------------------------
def view(report: dict[str, Any], named: Callable[[str], str] = str) -> dict[str, Any]:
    """The report cut down to what a page can show: every number, and some names for every reason."""
    def lines(row: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [{"what": word, "in": row["in"][name], "out": row["out"].get(name, 0)}
                for name, word in importer.COUNTED.items() if row["in"].get(name)]
    reasons: Counter[str] = Counter()
    names: dict[str, list[str]] = {}
    for row in (*report["unmatched"], *report["kept"]):
        reasons[row["why"]] += 1
        some = names.setdefault(row["why"], [])
        if len(some) < SHOWN_NAMES:
            inside = f" (in {row['list']})" if row.get("list", row["name"]) != row["name"] else ""
            some.append(f"{row['person'] or 'House'}: {row['name']}{inside}")
    return {"newest": report["newest"], "changes": report["changes"], "all": lines(report), "house": report["house"],
            "people": [{"account": str(row["account"]), "plex": row["plex"], "house": row["house"], "new": row["new"],
                        "why": row["why"], "counts": lines(row)} for row in report["people"]],
            "missing": [{"why": why, "count": count, "names": names[why]} for why, count in reasons.most_common()],
            "notes": [named(note) for note in report["notes"]]}


# -- requests ------------------------------------------------------------
_making = threading.Lock()


def mover(server: Any) -> Mover:
    with _making:
        found = getattr(server, "plex_mover", None)
        if found is None:
            found = server.plex_mover = Mover(server)
        return found


def respond(handler: Any) -> None:
    """``POST /api/update {action: plex_move, op}``; the caller has checked origin, sign-in and token."""
    if not portal_host_session.is_host(handler):
        handler._error(403, HOST_ONLY)
        return
    body, one = handler._body_cache, mover(handler.server)
    operations: dict[object, Callable[[], dict[str, Any]]] = {
        "state": one.state,
        "start": lambda: one.start(body.get("name"), body.get("size"), body.get("modified")),
        "preview": lambda: one.preview(body.get("id"), body.get("people")),
        "apply": lambda: one.apply(body.get("id")),
        "cancel": one.cancel,
        "undo": one.undo,
        "list": lambda: {"text": one.listing()},
    }
    op = body.get("op")
    operation = operations.get(op) if isinstance(op, str) else None
    if operation is None:
        handler._error(400, "Unknown action.")
        return
    try:
        handler._send(200, {"ok": True, **operation()})
    except Refused as exc:
        handler._error(exc.status, str(exc))


_RANGE = re.compile(r"bytes (\d{1,15})-(\d{1,15})/\d{1,15}\Z")


def receive(handler: Any) -> None:
    """One piece of the file, as raw bytes. Nothing is read from anyone but the host."""
    handler.close_connection = True             # until the whole piece is read, the rest would look like a request
    if not portal_host_session.is_host(handler):
        handler._error(403, HOST_ONLY)
        return
    if handler._throttle("upload", body_read=True):
        return
    found = _RANGE.match(handler.headers.get("Content-Range", ""))
    length = handler.headers.get("Content-Length", "")
    if found is None or handler.headers.get("Transfer-Encoding") or not re.fullmatch(r"\d{1,15}", length) \
            or int(length) != int(found[2]) - int(found[1]) + 1:
        handler._error(400, "That piece of the file could not be read.")
        return
    if int(length) > PIECE:
        handler._error(413, f"Pieces must be at most {PIECE // 1024 ** 2} MB.")
        return
    before = handler.connection.gettimeout()
    handler.connection.settimeout(PIECE_TIMEOUT)
    try:
        state = mover(handler.server).receive(handler.headers.get("X-Move-Id", ""), int(found[1]), int(length),
                                              handler.rfile)
        handler.close_connection = False
        handler._send(200, {"ok": True, **state})
    except Refused as exc:
        handler._error(exc.status, str(exc))
    finally:
        handler.connection.settimeout(before)
