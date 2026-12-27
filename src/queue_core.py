"""GTK-free queue mutations behind injected ports (#2007 step 2 / lifecycle slice 2).

``cast_queue.QueueController`` used to hold these on the GTK window. They move
here verbatim; the controller keeps only dialogs and row widgets and passes the
module globals it owned (``Async``, ``streamer.ffprobe``, ``fingerprint``) in as
``QueuePorts``, so a headless owner can run the same logic. The ``host`` is any
window-shaped object (``queue``, ``now_playing``, ``selected_index``, ``session``,
``toast``, ``_rebuild_queue``, ...). Nothing here imports ``gi``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import playlist_control
import queue_metadata
import room_checkpoint


@dataclass(frozen=True)
class QueuePorts:
    """Edges the queue logic reaches through; every one is injectable in tests."""

    submit: Callable[..., list]            # (kind, *args, expected_revision=) -> events
    pin_paths: Callable[[list], bool]      # uploads keep their files until checkpointed
    release_pins: Callable[[], None]
    run_async: Callable[..., object]       # Async.run(work, done=, domain=, valid=)
    duration_of: Callable[[str], float | None]
    warm_key: Callable[[str], object]      # warm the content key in the background


def clear(host, ports: QueuePorts, *, expected_revision: int | None = None) -> bool:
    events = ports.submit("clear", expected_revision=expected_revision)
    if expected_revision is not None and host.queue and not events:
        return False
    host._cancel_queue_prewarm()
    host.selected_index = None
    host._retire_unqueued_preview()
    host._rebuild_queue()
    host.toast("Queue cleared")
    return True


def enqueue(host, ports: QueuePorts, paths: list[str], *,
            position: int | None = None,
            expected_revision: int | None = None) -> None:
    added = 0
    before = set(host.queue)
    if not ports.pin_paths(paths):
        host.toast("Uploaded media is no longer available", error=True)
        return
    # A placement puts the new items after the current one (#4407); no position
    # keeps the classic append. Both are one durable, revision-fenced event.
    events = (ports.submit("add", paths, expected_revision=expected_revision)
              if position is None
              else ports.submit("add_at", paths, position,
                                expected_revision=expected_revision))
    for path in [p for e in events for p in e.data if p not in before]:
        record = getattr(host, "_portal_record_contribution", None)
        if callable(record):
            record(path, "Host", "local")
        added += 1
        ports.warm_key(path)
    if not added:
        ports.release_pins()
        return
    host._rebuild_queue()
    host.toast(f"Added {added} media item{'s' if added != 1 else ''} to the queue")
    if (host.now_playing is None and host.selected_index is None and host.queue
            and not host.busy and host.session is None and not host.external):
        host.set_selection(host.queue[0])

    duration_paths = host._queue_duration_paths(paths)

    def probe():
        return queue_metadata.inspect(duration_paths, ports.duration_of)

    def done(durations):
        queue_metadata.publish(host.queue_durations, host.queue, durations)
        host._rebuild_queue()

    if duration_paths:
        ports.run_async(probe, done=done, domain="media", valid=lambda: not host._closing)


def remove(host, ports: QueuePorts, index: int, *,
           expected_revision: int | None = None) -> bool:
    removed = host.queue[index] if 0 <= index < len(host.queue) else None
    if removed is None:
        return False
    events = ports.submit("remove", index, expected_revision=expected_revision)
    if expected_revision is not None and not events:
        return False
    host.selected_index = playlist_control.selection_after_remove(
        host.selected_index, index, len(host.queue))
    if removed == host.now_playing and not (
        host.session and host.session.state is not None
    ):
        host.now_playing = None
    host._retire_unqueued_preview()
    host._rebuild_queue()
    host._prewarm_queue_media()
    return True


def _confirm_pins(host) -> None:
    uploads = getattr(getattr(getattr(host, "_portal", None), "server", None), "uploads", None)
    confirm = getattr(uploads, "confirm_queue_checkpoint", None)
    if callable(confirm):
        confirm()
    server = getattr(getattr(host, "_portal", None), "server", None)
    if server is not None:
        import mesh_upload_cache
        mesh_upload_cache.sweep(server)  # delete cached copies whose use has ended (#5547)


def save_checkpoint(host, default_file) -> bool:
    """Return True only when the queue snapshot is durably checkpointed."""
    if (getattr(getattr(host, "app", None), "selftest", False)
            or getattr(host, "_portal", None) is None):
        return False
    checkpoint = getattr(host, "_room_checkpoint_file", default_file)
    room = getattr(getattr(host, "owner", None), "room", None)  # only a headless host has one
    flush = getattr(room, "flush", None)
    if flush is not None:
        flush()  # never save an edit its writer could still be told failed (#9375)
    items = tuple(host.queue)
    names = room_checkpoint.queue_display_names(
        items, getattr(host, "_portal_queue_display_names", {}))
    resume = getattr(host, "_room_resume", None)
    if (items == getattr(host, "_room_checkpoint_last", None)
            and names == getattr(host, "_room_checkpoint_names_last", ())
            and resume == getattr(host, "_room_resume_last", None)
            and (not items or checkpoint.exists())):
        _confirm_pins(host)
        return True
    if not items and not checkpoint.exists():
        return True
    try:
        room_checkpoint.write_checkpoint(checkpoint, items, display_names=dict(names), resume=resume,
                                         journaled=bool(getattr(room, "journaled", False)))
    except (OSError, ValueError) as exc:
        if not getattr(host, "_room_checkpoint_error_shown", False):
            host._room_checkpoint_error_shown = True
            host.toast("Shared room recovery could not be saved", error=True)
            host._console(f"Room queue checkpoint failed: {exc}")
        return False
    host._room_checkpoint_last = items
    host._room_checkpoint_names_last = names
    host._room_resume_last = resume
    _confirm_pins(host)
    return True
