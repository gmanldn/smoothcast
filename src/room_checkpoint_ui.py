"""Automatic recovery of a shared-room queue checkpoint."""
from __future__ import annotations

import room_checkpoint


def _default_checkpoint():
    # Preserve the GUI's existing platform-specific location. Only the real
    # GUI path needs cast_widgets; injected paths must work without PyGObject.
    from cast_widgets import ROOM_CHECKPOINT_FILE

    return ROOM_CHECKPOINT_FILE


def _checkpoint_path(window):
    path = getattr(window, "_room_checkpoint_file", None)
    return path if path is not None else _default_checkpoint()


class RoomCheckpointController:
    """Composition replacement for RoomCheckpointUiMixin (#691)."""

    def __init__(self, window) -> None:
        self.w = window

    def offer_recovery(self) -> None:
        """Restore the saved queue without prompting; never resume playback."""
        w = self.w
        if getattr(getattr(w, "app", None), "selftest", False):
            return
        checkpoint = _checkpoint_path(w)
        if not checkpoint.exists():
            return
        saved = room_checkpoint.load_checkpoint(checkpoint)
        if saved.error:
            w._console(f"Saved room queue kept for inspection: {saved.error}")
            return
        if not saved.items and not saved.unavailable:
            return
        self.recover()

    def recover(self) -> None:
        w = self.w
        checkpoint = _checkpoint_path(w)
        saved = room_checkpoint.load_checkpoint(checkpoint)
        if saved.error:
            w.toast("Shared room recovery could not be read", error=True)
            return
        if not saved.items and not saved.unavailable:
            w.toast("No saved room queue is available to recover.", error=True)
            return
        queue_controller = getattr(w, "_queue_ctl", None)
        submit = getattr(queue_controller, "_submit_queue", None)
        if callable(submit):
            events = submit("replace", list(saved.items))
        else:
            # No controller installed: go through the same shared queue store the
            # rest of the UI uses, so recovery works either way.
            import secrets

            import room_events

            events = room_events.store_for(w).submit(
                secrets.token_hex(8), "replace", list(saved.items))
        if not events and tuple(w.queue) != saved.items:
            w.toast("Saved room queue could not be restored", error=True)
            return
        w._portal_queue_display_names = dict(saved.display_names)
        w.selected_index = None
        w.queue_durations = {}
        w._rebuild_queue()
        if saved.unavailable:
            w.toast(f"Recovered {len(saved.items)} item(s); skipped {saved.unavailable} unavailable item(s)")
        else:
            w.toast(f"Recovered {len(saved.items)} queued item(s)")


    def discard(self) -> None:
        w = self.w
        checkpoint = _checkpoint_path(w)
        try:
            room_checkpoint.write_checkpoint(checkpoint, ())
        except (OSError, ValueError) as exc:
            w.toast("Previous room could not be discarded", error=True)
            w._console(f"Room checkpoint discard failed: {exc}")
            return
        w._room_checkpoint_last = ()
        w._room_checkpoint_names_last = ()
        w.toast("Previous room discarded")
