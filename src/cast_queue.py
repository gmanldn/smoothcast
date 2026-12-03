#!/usr/bin/env python3
"""Queue and file opening; receiver discovery lives in cast_discovery."""
from __future__ import annotations
from gi_lazy import Gio, GLib, Gtk  # desktop-only namespaces, loaded on first use
import owner_loop  # the state owner's timers (#2007)

import pathlib


import fingerprint


import streamer

import playlist_control
import room_events
import secrets
import queue_metadata
import queue_splice
import queue_visibility
import paths
import room_checkpoint
from config_persistence import save_config
from queue_selection import QueueSelectionController
from ui_async import Async

# Same profile directory as cast_widgets.ROOM_CHECKPOINT_FILE, without GLib (#2007, #961).
ROOM_CHECKPOINT_FILE = paths.config_dir() / "room-checkpoint.json"


class QueueController:
    """Composition replacement for QueueMixin (#691); all state stays on the window."""

    def __init__(self, window, item_factory=None) -> None:
        self.w = window
        self._item_factory = item_factory  # GTK row model class, injected by the UI layer (#690)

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

    def add_files(self) -> None:
        w = self.w
        dialog = Gtk.FileDialog(title="Add media to the queue")
        store = Gio.ListStore.new(Gtk.FileFilter)
        video_filter = Gtk.FileFilter()
        video_filter.set_name("Video and audio files")
        for suffix in sorted(streamer.MEDIA_EXTS):
            video_filter.add_pattern(f"*{suffix}")
        store.append(video_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        store.append(all_filter)
        dialog.set_filters(store)
        dialog.set_default_filter(video_filter)
        dialog.open_multiple(w, None, w._files_chosen)


    def _files_chosen(self, dialog, result) -> None:
        w = self.w
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return
        w._enqueue(playlist_control.natural_order([
            path for index in range(files.get_n_items())
            if (path := files.get_item(index).get_path())]))


    def _file_chosen(self, dialog, result) -> None:
        w = self.w
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path()
        if path:
            w.set_selection(path)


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


    def open_video(self) -> None:
        w = self.w
        dialog = Gtk.FileDialog(title="Choose media")
        store = Gio.ListStore.new(Gtk.FileFilter)
        video_filter = Gtk.FileFilter()
        video_filter.set_name("Video and audio files")
        for suffix in sorted(streamer.MEDIA_EXTS):
            video_filter.add_pattern(f"*{suffix}")
        store.append(video_filter)
        dialog.set_filters(store)
        dialog.set_default_filter(video_filter)
        dialog.open(w, None, w._file_chosen)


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
        w.menu_button.set_menu_model(w._build_menu())


    def _clear_recents(self) -> None:
        w = self.w
        w.cfg["recents"] = []
        save_config(w.cfg)
        w.menu_button.set_menu_model(w._build_menu())
        w.toast("Recent files cleared")


    def clear_queue(self, *, expected_revision: int | None = None) -> bool:
        w = self.w
        events = self._submit_queue("clear", expected_revision=expected_revision)
        if expected_revision is not None and w.queue and not events:
            return False
        w._cancel_queue_prewarm()
        w.selected_index = None
        w._retire_unqueued_preview()
        w._rebuild_queue()
        w.toast("Queue cleared")
        return True


    def _enqueue(self, paths: list[str]) -> None:
        w = self.w
        added = 0
        before = set(w.queue)
        if not self._pin_upload_paths(paths):
            w.toast("Uploaded media is no longer available", error=True)
            return
        events = self._submit_queue("add", paths)
        for path in [p for e in events for p in e.data if p not in before]:
            record = getattr(w, "_portal_record_contribution", None)
            if callable(record):
                record(path, "Host", "local")
            added += 1
            fingerprint.KEYS.get(path)         # warm the content key in the background
        if not added:
            self._release_upload_pins()
            return
        w._rebuild_queue()
        w.toast(f"Added {added} media item{'s' if added != 1 else ''} to the queue")
        if (w.now_playing is None and w.selected_index is None and w.queue
                and not w.busy and w.session is None and not w.external):
            w.set_selection(w.queue[0])

        duration_paths = w._queue_duration_paths(paths)

        def probe():
            return queue_metadata.inspect(
                duration_paths, lambda path: streamer.ffprobe(pathlib.Path(path)).duration,
            )

        def done(durations):
            queue_metadata.publish(w.queue_durations, w.queue, durations)
            w._rebuild_queue()

        if duration_paths:
            Async.run(probe, done=done, domain="media", valid=lambda: not w._closing)


    def _remove_queue(self, index: int, *, expected_revision: int | None = None) -> bool:
        w = self.w
        removed = w.queue[index] if 0 <= index < len(w.queue) else None
        if removed is not None:
            events = self._submit_queue("remove", index, expected_revision=expected_revision)
            if expected_revision is not None and not events:
                return False
            w.selected_index = playlist_control.selection_after_remove(
                w.selected_index, index, len(w.queue))
            if removed == w.now_playing and not (
                w.session and w.session.state is not None
            ):
                w.now_playing = None
            w._retire_unqueued_preview()
            w._rebuild_queue()
            w._prewarm_queue_media()
            return True
        return False


    def _rebuild_queue(self) -> None:
        QueueItem = self._item_factory
        w = self.w
        invalidate_status = getattr(w, "_portal_invalidate_queue_status", None)
        if callable(invalidate_status):
            invalidate_status()
        prune = getattr(w, "_portal_prune_queue_provenance", None)
        if callable(prune):
            prune()
        selected = (
            w.queue[w.selected_index]
            if w.selected_index is not None and 0 <= w.selected_index < len(w.queue)
            else None
        )
        old_paths = getattr(w, "_queue_model_paths", None)
        if not isinstance(old_paths, list):
            old_paths = [w.queue_store.get_item(i).path
                         for i in range(w.queue_store.get_n_items())]
            w._queue_model_paths = old_paths
        existing = w._queue_items_by_path
        new_paths = set(w.queue)
        selected_paths = getattr(w, "_queue_bulk_selected_paths", None)
        if isinstance(selected_paths, set):
            selected_paths.intersection_update(new_paths)
        w._queue_model_updating = True
        for position, removed, added in queue_splice.splice_ops(old_paths, w.queue):
            removed_paths = old_paths[position:position + removed]
            for path in removed_paths:
                if path not in new_paths:
                    existing.pop(path, None)
            items = []
            for path in added:
                item = existing.get(path)
                if item is None:
                    item = QueueItem(path=path, current=path == w.now_playing)
                    existing[path] = item
                items.append(item)
            w.queue_store.splice(position, removed, items)
            old_paths[position:position + removed] = added
        w.selected_index = w.queue.index(selected) if selected in w.queue else None
        w._queue_model_updating = False
        if w.selected_index is not None:
            w._select_queue_path(selected)
        else:
            w.queue_selection.set_selected(Gtk.INVALID_LIST_POSITION)
        w._refresh_queue_visibility()
        w._refresh_bulk_queue_remove()
        w._refresh_controls()
        w._save_room_checkpoint()


    def _save_room_checkpoint(self) -> None:
        w = self.w
        if (getattr(getattr(w, "app", None), "selftest", False)
                or getattr(w, "_portal", None) is None):
            return
        checkpoint = getattr(w, "_room_checkpoint_file", ROOM_CHECKPOINT_FILE)
        items = tuple(w.queue)
        names = room_checkpoint.queue_display_names(items, getattr(w, "_portal_queue_display_names", {}))
        if (items == getattr(w, "_room_checkpoint_last", None)
                and names == getattr(w, "_room_checkpoint_names_last", ())):
            uploads = getattr(getattr(getattr(w, "_portal", None), "server", None), "uploads", None)
            confirm = getattr(uploads, "confirm_queue_checkpoint", None)
            if callable(confirm):
                confirm()
            return
        if not items and not checkpoint.exists():
            return
        try:
            room_checkpoint.write_checkpoint(checkpoint, items, display_names=dict(names))
        except (OSError, ValueError) as exc:
            if not getattr(w, "_room_checkpoint_error_shown", False):
                w._room_checkpoint_error_shown = True
                w.toast("Shared room recovery could not be saved", error=True)
                w._console(f"Room queue checkpoint failed: {exc}")
            return
        w._room_checkpoint_last = items
        w._room_checkpoint_names_last = names
        uploads = getattr(getattr(getattr(w, "_portal", None), "server", None), "uploads", None)
        confirm = getattr(uploads, "confirm_queue_checkpoint", None)
        if callable(confirm):
            confirm()


    def _refresh_queue_visibility(self) -> None:
        queue_visibility.refresh_queue_visibility(self.w)


    def _on_queue_search(self, _entry) -> None:
        w = self.w
        w.queue_filter.changed(Gtk.FilterChange.DIFFERENT)
        w._refresh_queue_visibility()


    def _on_queue_bulk_selection_changed(self, row, button) -> None:
        w = self.w
        if getattr(w, "_queue_model_updating", False):
            return
        item = getattr(row, "queue_item", None)
        path = getattr(item, "path", None)
        if path not in w.queue:
            return
        selected = getattr(w, "_queue_bulk_selected_paths", None)
        if not isinstance(selected, set):
            selected = w._queue_bulk_selected_paths = set()
        active = (path == w.now_playing and
                  ((w.session is not None and w.session.state is not None) or w.external))
        if active:
            button.set_active(False)
            return
        if button.get_active():
            selected.add(path)
        else:
            selected.discard(path)
        w._refresh_bulk_queue_remove()


    def _refresh_bulk_queue_remove(self) -> None:
        w = self.w
        button = getattr(w, "queue_remove_selected_button", None)
        if button is None:
            return
        selected: set[str] = getattr(w, "_queue_bulk_selected_paths", set())
        active = (w.now_playing if
                  ((w.session is not None and w.session.state is not None) or w.external) else None)
        if active in selected:
            selected.discard(active)
        check_buttons = getattr(w, "_queue_check_buttons_by_path", {})
        active_button = check_buttons.get(active)
        if active_button is not None and active_button.get_active():
            active_button.set_active(False)
        queued = set(w.queue)
        count = sum(path in queued and path != active for path in selected)
        button.set_label(f"Remove ({count})")
        button.set_sensitive(bool(count) and not w.busy and not w._closing)
        button.set_tooltip_text(
            f"Remove {count} selected queue item{'s' if count != 1 else ''}; current playback is kept")


    def _remove_selected_queue_items(self) -> bool:
        w = self.w
        if w.busy or w._closing:
            return False
        selected: set[str] = getattr(w, "_queue_bulk_selected_paths", set())
        active = (w.now_playing if
                  ((w.session is not None and w.session.state is not None) or w.external) else None)
        before = list(w.queue)
        selected_index = w.selected_index
        selected_path = (before[selected_index]
                         if selected_index is not None and 0 <= selected_index < len(before)
                         else None)
        queue_positions = {path: index for index, path in enumerate(before)}
        paths = sorted(
            (path for path in selected if path in queue_positions and path != active),
            key=queue_positions.__getitem__, reverse=True,
        )
        if not paths:
            w._refresh_bulk_queue_remove()
            return False
        events = self._submit_queue("remove_many", paths)
        if not any(event.kind == "removed" for event in events):
            return False
        removed_paths = set(before).difference(w.queue)
        if selected_path in w.queue:
            w.selected_index = w.queue.index(selected_path)
        elif selected_index is None or not w.queue:
            w.selected_index = None
        else:
            removed_before = sum(
                queue_positions[path] < selected_index
                for path in removed_paths if path in queue_positions
            )
            w.selected_index = min(selected_index - removed_before, len(w.queue) - 1)
        if w.now_playing in removed_paths and not (
                w.session is not None and w.session.state is not None or w.external):
            w.now_playing = None
        w._retire_unqueued_preview()
        selected.difference_update(removed_paths)
        w._rebuild_queue()
        w._prewarm_queue_media()
        w._refresh_bulk_queue_remove()
        removed = len(removed_paths)
        w.toast(f"Removed {removed} selected queue item{'s' if removed != 1 else ''}")
        return True


    def _on_queue_selected(self, _list, row) -> None:
        w = self.w
        if row is None and w.queue_search.get_text().strip():
            return  # A hidden row must not change playback selection.
        selected_path = getattr(row, "path", None) if row is not None else None
        w.selected_index = (
            w.queue.index(selected_path) if selected_path in w.queue else None
        )
        if (w.selected_index is not None
                and 0 <= w.selected_index < len(w.queue)
                and w.session is None and not w.external and not w.busy):
            path = w.queue[w.selected_index]
            if path != w._preview_path:
                # Delay to avoid mutating a Gtk.ListBox during its selection signal.
                def select_if_current():
                    index = w.selected_index
                    if (not w._closing and not w.busy and w.session is None
                            and not w.external and index is not None
                            and 0 <= index < len(w.queue) and w.queue[index] == path
                            and path != w._preview_path):
                        w.set_selection(path)
                    return False

                owner_loop.idle_add(select_if_current)


    def _on_queue_activated(self, _list, position) -> None:
        w = self.w
        item = w.queue_filter_model.get_item(position)
        path = getattr(item, "path", None) if item is not None else None
        if isinstance(path, str) and path in w.queue:
            # GTK filtering can change visual row positions. Cast by stable
            # file identity, never by a potentially filtered row index.
            w._cast_path(pathlib.Path(path), None)


    @classmethod
    def install(cls, window, item_factory=None) -> "QueueController":
        """Bind every method onto ``window`` and return the controller."""
        controller = cls(window, item_factory)
        for name in QUEUE_CONTROLLER_METHODS:
            setattr(window, name, getattr(controller, name))
        QueueSelectionController.install(window)
        return controller


QUEUE_CONTROLLER_METHODS = ('add_files', '_files_chosen', '_file_chosen', 'open_paths', 'open_video', 'open_recent', '_add_recent', '_clear_recents', 'clear_queue', '_enqueue', '_remove_queue', '_rebuild_queue', '_save_room_checkpoint', '_refresh_queue_visibility', '_on_queue_search', '_on_queue_bulk_selection_changed', '_refresh_bulk_queue_remove', '_remove_selected_queue_items', '_on_queue_selected', '_on_queue_activated', '_submit_queue', '_pin_upload_paths', '_release_upload_pins')
