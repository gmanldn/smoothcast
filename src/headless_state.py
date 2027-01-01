"""Daemon queue persistence over the room checkpoint contract (#3261, #2007). GTK-free.

The windowless core keeps its queue in ``HeadlessOwner.room`` (memory). This
module persists it to the same ``room-checkpoint.json`` the desktop writes
(``cast_queue.ROOM_CHECKPOINT_FILE``), through the same
``queue_core.save_checkpoint`` and ``room_checkpoint`` atomic private writer, so a
restart (or a switch between the desktop and the daemon) keeps the queue.
Like the desktop's ``RoomCheckpointController.offer_recovery`` the saved queue
is restored without prompting and restoring never starts playback; ``offer``
reports what was recovered so the status can show it. ``resume_playback`` is the
separate step, run when a receiver binds: it follows a YouTube video still on the
TV, or else resumes a recent cast of a queued local file once, if the room is idle.
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import cache_privacy
import error_log
import paths
import native_youtube
import queue_core
import room_checkpoint
import room_journal
import server_films


def checkpoint_file() -> Path:
    # Same profile file as cast_queue.ROOM_CHECKPOINT_FILE, without importing GTK modules.
    return paths.config_dir() / "room-checkpoint.json"


RESUME_MAX_AGE = 30 * 60  # a cast older than this is not resumed after a restart
MARKER_MAX_AGE = 10 * 60  # a YouTube marker not refreshed for this long is nobody's
MARKER_BEAT = 10.0  # how often an unchanged marker's time and place are refreshed
MARKER_FOLLOWERS = 16  # queue items after ours, kept in case ours is not restored


def _load_marker(path: Path, now: float) -> dict | None:
    """The saved "a queued YouTube video is on the TV" note, if well formed and recent."""
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
        if (native_youtube.video_id(row["item"]) and isinstance(row["receiver"], str)
                and isinstance(row["app_session"], str) and 0 <= now - row["time"] <= MARKER_MAX_AGE):
            return row
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None


class QueueCheckpoint:
    """The window-shaped host ``queue_core.save_checkpoint`` expects, over a ``HeadlessOwner``."""

    def __init__(self, owner, path: Path | None = None) -> None:
        self.owner = owner
        self._room_checkpoint_file = path if path is not None else checkpoint_file()
        # The daemon's queue is always the room queue, hosted portal or not, so the
        # "no shared room" skip of save_checkpoint never applies; a hosted portal
        # replaces this (``bind_portal``) so its uploads' checkpoint pins are confirmed.
        self._portal: object = SimpleNamespace(server=None)
        self._names_source: object = None
        self._recovered_names: dict[str, str] = {}
        self.offer: dict | None = None
        self._lock = threading.Lock()
        self._pending_resume: tuple[str, float, float] | None = None  # restored, not yet started
        # The YouTube marker: untouched until ``restore`` has read the previous run's.
        self._marker_file = self._room_checkpoint_file.with_name("youtube-playing.json")
        self._marker_lock = threading.Lock()
        self._marker_ready = False
        self._pending_youtube: dict | None = None  # read back, receiver not yet asked
        self._marker_written: tuple[dict, float] | None = None

    @property
    def queue(self) -> list[str]:
        return [row["item"] for row in self.owner.room.snapshot()["queue"]["items"]]

    @property
    def _portal_queue_display_names(self) -> dict:
        return getattr(self._names_source, "_portal_queue_display_names", None) or {}

    @property
    def _room_resume(self) -> dict | None:
        """The one guest cast to resume after a restart: a restored one not yet started, else
        the guest upload playing now. Saved with the queue; never credentials."""
        if self._pending_resume:
            item, position, saved_at = self._pending_resume
            return {"item": item, "position": position, "saved_at": saved_at}
        state = self.owner.room.snapshot()["playback"]
        guest = getattr(self._names_source, "_portal_queue_provenance", None) or {}
        if state["status"] != "playing" or not state["item"] or state["item"] not in guest:
            return None
        return {"item": state["item"], "position": float(state["position"] or 0.0),
                "saved_at": time.time()}

    def note_youtube(self) -> None:
        """Keep the marker current while our queued YouTube video is on the TV; drop it
        once the room holds none. Never a receiver read."""
        if not self._marker_ready:
            return
        with self._marker_lock:
            snap = self.owner.room.snapshot()
            state = snap["playback"]
            item = state["item"]
            live = (state["status"] != "idle" and state["owner"] is not None
                    and native_youtube.video_id(item) is not None)
            try:
                if not live:
                    if self._pending_youtube is None:
                        self._marker_written = None
                        self._marker_file.unlink(missing_ok=True)
                    return
                self._pending_youtube = None  # a newer play replaces the restored one
                port = getattr(self.owner, "bound_port", lambda: None)()
                evidence = getattr(port, "youtube_evidence", lambda _item: None)(item)
                if evidence is None:
                    return
                items = [entry["item"] for entry in snap["queue"]["items"]]
                first = (items[items.index(item) + 1:][:1] if item in items
                         else [self.owner.room.successors.after(item, items)])
                following = items[items.index(first[0]):][:MARKER_FOLLOWERS] if first and first[0] else []
                marker, at = {"item": item, "next": following, **evidence}, time.time()
                seen = {**marker, "position": None}  # the place alone is no reason to write
                if (self._marker_written is None or self._marker_written[0] != seen
                        or not 0 <= at - self._marker_written[1] < MARKER_BEAT):
                    cache_privacy.write_private_json_atomic(self._marker_file, {**marker, "time": at})
                    self._marker_written = (seen, at)
            except Exception:  # noqa: BLE001 - best effort: never fail a save or the daemon's loop
                error_log.log_throttled("YouTube marker write failed", "The YouTube restart marker was not saved",
                                        code="cast.backend_failure")

    def _reattach_youtube(self) -> bool:
        if not getattr(self.owner, "has_receiver", False):
            return False
        with self._marker_lock:
            marker, self._pending_youtube = self._pending_youtube, None
        if marker is None:
            return False
        if time.time() - marker["time"] > MARKER_MAX_AGE or not self.owner.reattach_youtube(marker):  # aged while waiting, or no match
            self.note_youtube()  # drop the marker; the TV is left alone
            return False
        self._pending_resume = None
        self._console("Following the YouTube video already on the TV")
        publish = getattr(self.owner, "on_change", None)
        if publish is not None:
            publish()
        return True

    def resume_playback(self, now: float | None = None) -> bool:
        """Start the restored guest cast once, when a receiver binds. Never over a user's choice.
        A YouTube video still on the TV is followed instead, without any LOAD."""
        if self._reattach_youtube():
            return True
        with self._lock:
            pending, self._pending_resume = self._pending_resume, None
        if pending is None:
            return False
        item, position, saved_at = pending
        state = self.owner.room.snapshot()["playback"]
        if (state["status"] != "idle" or item not in self.queue
                or (time.time() if now is None else now) - saved_at > RESUME_MAX_AGE
                or not (server_films.parts(item) or Path(item).is_file())):
            self.save()  # drop the marker
            return False
        self._console("Resuming your cast after a restart")
        resumed = self.owner.resume_cast(item, position)
        if not resumed:
            self._console("The saved cast was not resumed; the TV was not shown to be free")
        self.save()
        return resumed

    def bind_portal(self, portal_host) -> None:
        """Use the hosted portal's server (upload pins) and display names; save on its edits."""
        self._names_source = portal_host
        portal_host.on_queue_change = self.save
        portal_host.on_queue_delivery = self.confirm_delivery
        if (restore := getattr(portal_host, "restore_transcripts", None)) is not None:  # not a desktop window
            restore(self._room_checkpoint_file)
        self._portal = getattr(portal_host, "_portal", None) or self._portal
        if self._recovered_names:  # labels of restored uploads, as the desktop recovery keeps them
            names = getattr(portal_host, "_portal_queue_display_names", None) or {}
            portal_host._portal_queue_display_names = {**self._recovered_names, **names}

    def toast(self, message: str, error: bool = False) -> None:
        print(f"smoothcast: {message}", file=sys.stderr)

    def _console(self, message: str) -> None:
        print(f"smoothcast: {message}", file=sys.stderr)

    def save(self) -> bool:
        """Return the durability result; keep the existing checkpoint on failure."""
        self.note_youtube()
        if self.offer and self.offer["error"] and not self.queue:
            return False  # keep the unreadable checkpoint for inspection
        with self._lock:
            return queue_core.save_checkpoint(self, self._room_checkpoint_file)

    def confirm_delivery(self, path: str) -> bool:
        """Confirm that this specific upload occurs in a committed queue snapshot."""
        with self._lock:
            if path not in self.queue:
                return False
            if not queue_core.save_checkpoint(self, self._room_checkpoint_file):
                return False
            return path in getattr(self, "_room_checkpoint_last", ())

    def restore(self) -> dict | None:
        """Load the saved queue into an empty room; never starts playback."""
        with self._marker_lock:
            self._pending_youtube = _load_marker(self._marker_file, time.time())
            self._marker_ready = True
        path = self._room_checkpoint_file
        if not path.exists():
            room_journal.follow(self.owner.room, path, None, True, self._console)
            return None
        saved = room_checkpoint.load_checkpoint(path, journal=lambda: room_journal.queue_for(path, self._console))
        if saved.error:
            self._console(f"Saved room queue kept for inspection: {saved.error}")
            self.offer = {"restored": 0, "unavailable": 0, "error": saved.error}
            return self.offer
        if not saved.items and not saved.unavailable:
            room_journal.follow(self.owner.room, path, saved, True, self._console)
            return None
        restored = rejected = 0
        kept = list(saved.items)
        if not self.queue:
            kept = []
            for item in saved.items:
                result = self.owner.room.command(
                    {"kind": "add", "key": secrets.token_hex(8), "item": item})
                if result["ok"]:
                    kept.append(item)
            restored = len(kept)
            rejected = len(saved.items) - restored
        room_journal.follow(self.owner.room, path, saved, not (saved.unavailable or rejected), self._console)
        self._recovered_names = dict(saved.display_names)
        self._pending_resume = saved.resume if saved.resume and saved.resume[0] in kept else None
        # The restored queue is what is on disk now: do not rewrite it unchanged.
        self._room_checkpoint_last = tuple(self.queue)
        self.offer = {"restored": restored, "unavailable": saved.unavailable,
                      "items": ["YouTube video" if native_youtube.video_id(item) else Path(item).name
                                for item in kept], "error": None}
        if rejected:
            self.offer["rejected"] = rejected  # refused by the room: reported, never silent
        if rejected or saved.unavailable:
            self._console(f"Saved room queue: restored {restored} queued item(s); "
                          f"{rejected} refused by the room, {saved.unavailable} unavailable")
        return self.offer
