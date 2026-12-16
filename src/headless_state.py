"""Daemon queue persistence over the room checkpoint contract (#3261, #2007). GTK-free.

The windowless core keeps its queue in ``HeadlessOwner.room`` (memory). This
module persists it to the same ``room-checkpoint.json`` the desktop writes
(``cast_queue.ROOM_CHECKPOINT_FILE``), through the same
``queue_core.save_checkpoint`` and ``room_checkpoint`` atomic private writer, so a
restart (or a switch between the desktop and the daemon) keeps the queue.
Like the desktop's ``RoomCheckpointController.offer_recovery`` the saved queue
is restored without prompting and playback is never resumed; ``offer`` reports
what was recovered so the status can show it.
"""
from __future__ import annotations

import secrets
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import paths
import native_youtube
import queue_core
import room_checkpoint


def checkpoint_file() -> Path:
    # Same profile file as cast_queue.ROOM_CHECKPOINT_FILE, without importing GTK modules.
    return paths.config_dir() / "room-checkpoint.json"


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

    @property
    def queue(self) -> list[str]:
        return [row["item"] for row in self.owner.room.snapshot()["queue"]["items"]]

    @property
    def _portal_queue_display_names(self) -> dict:
        return getattr(self._names_source, "_portal_queue_display_names", None) or {}

    def bind_portal(self, portal_host) -> None:
        """Use the hosted portal's server (upload pins) and display names; save on its edits."""
        self._names_source = portal_host
        portal_host.on_queue_change = self.save
        portal_host.on_queue_delivery = self.confirm_delivery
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
        path = self._room_checkpoint_file
        if not path.exists():
            return None
        saved = room_checkpoint.load_checkpoint(path)
        if saved.error:
            self._console(f"Saved room queue kept for inspection: {saved.error}")
            self.offer = {"restored": 0, "unavailable": 0, "error": saved.error}
            return self.offer
        if not saved.items and not saved.unavailable:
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
        self._recovered_names = dict(saved.display_names)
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
