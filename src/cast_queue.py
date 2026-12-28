#!/usr/bin/env python3
"""GTK-free queue submit/enqueue/remove/clear/checkpoint/recents; receiver discovery lives in cast_discovery."""
from __future__ import annotations

import pathlib


import fingerprint
import media_probe_runner


import streamer

import playlist_control
import room_events
import secrets
import paths
import queue_core
from config_persistence import save_config
from ui_async import Async

# Same profile directory as cast_widgets.ROOM_CHECKPOINT_FILE (#2007, #961).
ROOM_CHECKPOINT_FILE = paths.config_dir() / "room-checkpoint.json"


class QueueController:
    """Queue controller (#691); all state stays on the host."""

    def __init__(self, window) -> None:
        self.w = window

    def _submit_queue(self, kind: str, *args, expected_revision: int | None = None):
        """Use the room facade when installed; retain the GTK-free fallback for isolated hosts."""
        w = self.w
        service = getattr(w, "_room_service", None)
        submit = getattr(service, "submit_queue", None)
        command_id = secrets.token_hex(8)
        if callable(submit):
            return submit(command_id, kind, *args, expected_revision=expected_revision)
        return room_events.store_for(w).submit(
            command_id, kind, *args, expected_revision=expected_revision)

    def _pin_upload_paths(self, paths: list[str]) -> bool:
        portal = getattr(self.w, "_portal", None)
        uploads = getattr(getattr(portal, "server", None), "uploads", None)
        pin = getattr(uploads, "pin_queue_paths", None)
        return not callable(pin) or pin(paths)

    def _release_upload_pins(self) -> None:
        portal = getattr(self.w, "_portal", None)
        uploads = getattr(getattr(portal, "server", None), "uploads", None)
        release = getattr(uploads, "confirm_queue_checkpoint", None)
        if callable(release):
            release()

    def open_paths(self, paths: list[str]) -> None:
        w = self.w
        if not paths:
            return
        paths = playlist_control.natural_order(paths)
        first = paths[0]
        w.set_selection(first)
        if len(paths) > 1:
            w._enqueue(paths[1:])
        w.present()


    def open_recent(self, index: int) -> None:
        w = self.w
        recents = w.cfg["recents"]
        if 0 <= index < len(recents):
            path = pathlib.Path(recents[index])
            if path.is_file():
                w.set_selection(str(path))
                w._cast_path(path, None)
            else:
                w.toast("That file has moved or been deleted", error=True)


    def _add_recent(self, path: str) -> None:
        w = self.w
        recents = [p for p in w.cfg["recents"] if p != path]
        recents.insert(0, path)
        w.cfg["recents"] = recents[:8]
        save_config(w.cfg)


    def _clear_recents(self) -> None:
        w = self.w
        w.cfg["recents"] = []
        save_config(w.cfg)
        w.toast("Recent files cleared")


    def clear_queue(self, *, expected_revision: int | None = None) -> bool:
        w = self.w
        return queue_core.clear(w, self._queue_ports(), expected_revision=expected_revision)


    def _queue_ports(self) -> "queue_core.QueuePorts":
        return queue_core.QueuePorts(
            submit=self._submit_queue, pin_paths=self._pin_upload_paths,
            release_pins=self._release_upload_pins, run_async=Async.run,
            duration_of=lambda path: media_probe_runner.in_background(
                streamer.ffprobe, pathlib.Path(path)).duration,
            warm_key=fingerprint.KEYS.get)

    def _enqueue(self, paths: list[str], *, position: int | None = None,
                 expected_revision: int | None = None) -> None:
        w = self.w
        queue_core.enqueue(w, self._queue_ports(), paths, position=position,
                           expected_revision=expected_revision)


    def _remove_queue(self, index: int, *, expected_revision: int | None = None) -> bool:
        w = self.w
        return queue_core.remove(w, self._queue_ports(), index,
                                 expected_revision=expected_revision)


    def _save_room_checkpoint(self) -> None:
        w = self.w
        queue_core.save_checkpoint(w, ROOM_CHECKPOINT_FILE)


    @classmethod
    def install(cls, window) -> "QueueController":
        """Bind every method onto ``window`` and return the controller."""
        controller = cls(window)
        for name in QUEUE_CONTROLLER_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


QUEUE_CONTROLLER_METHODS = ('open_paths', 'open_recent', '_add_recent', '_clear_recents', 'clear_queue', '_queue_ports', '_enqueue', '_remove_queue', '_save_room_checkpoint', '_submit_queue', '_pin_upload_paths', '_release_upload_pins')
