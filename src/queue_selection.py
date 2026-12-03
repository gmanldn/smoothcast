#!/usr/bin/env python3
"""Queue row selection and local pre-cast preview (split from cast_queue, #1992).

Choosing a queue row is a local, pre-cast action: it marks the active row and
inspects that film for the embedded preview without ever touching an owned TV
session. The queue-port helpers it submits through stay on ``QueueController``
and are reached through the window, so this module owns no queue state.
"""
from __future__ import annotations
from gi_lazy import Gtk  # desktop-only namespaces, loaded on first use

import pathlib

import playback_state
import queue_metadata
import settings
import streamer

from castctl import fmt_time
from ui_async import Async


class QueueSelectionController:
    """Selection and local preview for the desktop queue (#691, #1992)."""

    def __init__(self, window) -> None:
        self.w = window

    def set_selection(self, path: str) -> None:
        w = self.w
        if path not in w.queue:
            if not w._pin_upload_paths([path]):
                w.toast("Uploaded media is no longer available", error=True)
                return
            events = w._submit_queue("add", [path])
            added = any(path in event.data for event in events)
            if added:
                record = getattr(w, "_portal_record_contribution", None)
                if callable(record):
                    record(path, "Host", "local")
                w._rebuild_queue()
            else:
                w._release_upload_pins()
        index = w.queue.index(path)
        w.selected_index = index
        w._select_queue_path(path)
        display = (getattr(w, "_portal_queue_display_names", None) or {}).get(path)
        if w.now_playing is None and not w.busy and not w.external and w.session is None:
            w.np_title.set_text(queue_metadata.display_title(path, w._media_cache, display))
        # Re-selecting a queued film while casting must not change active
        # media metadata, its audio/subtitle tracks or the receiver clock.
        if w.session is not None or w.external or w.busy:
            w._refresh_controls()
            return
        if w.session is None and not w.external:
            if w._preview_path == path:
                return  # A row re-selection must not reset the local playhead.
            w._reset_ab_repeat()
            w._unload_local_video()
            w.media = None
            w._update_audio_choices(None)
            w.menu_button.set_menu_model(w._build_menu())
            w._preview_path = path
            w._preview_generation += 1
            w._preview_pending = None
            if getattr(w, "_thumbnail_render_key", None):
                w._refresh_thumbnail_strip(0.0, visible=False)
            w._preview_position = playback_state.start_offset(
                None, settings.HistorySettings.from_config(w.cfg).positions.get(path),
            )
            w.preview_picture.set_visible(False)
            w.preview.set_video(queue_metadata.media_title(path, display_name=display), "Reading media duration…")
            w.np_meta.set_text("Inspect the media and scrub to a starting point, then press Cast.")
            w.seekbar.set_state(0.0, 0.0, 0.0)

        generation = w._preview_generation
        fingerprint = queue_metadata.file_fingerprint(path)
        cached = w._media_cache.get(path)
        cache_hit = fingerprint is not None and cached is not None and cached[0] == fingerprint
        if cache_hit:
            w.queue_durations[path] = cached[1].duration
            w.media = cached[1]
            w._update_embedded_choices(w.media)
            w._update_audio_choices(w.media)
            w.menu_button.set_menu_model(w._build_menu())
            w._preview_position = min(
                w._preview_position, max(0.0, w.media.duration - 1.0)
            ) if w.media.duration else 0.0
            w.seekbar.set_state(w._preview_position, w.media.duration, 0.0)
            w._queue_preview(w._preview_position)
        else:
            if fingerprint is None:
                w.queue_durations.pop(path, None)
            w.seekbar.set_state(w._preview_position,
                                   w.queue_durations.get(path, 0.0), 0.0)

        def work():
            return path, streamer.ffprobe(pathlib.Path(path))

        def done(result):
            path_result, media = result
            current_fingerprint = queue_metadata.file_fingerprint(path_result)
            if (fingerprint is None or current_fingerprint != fingerprint
                    or path_result not in w.queue):
                return
            w._media_cache[path_result] = (current_fingerprint, media)
            w.queue_durations[path_result] = media.duration
            if (generation == w._preview_generation
                    and w.now_playing is None and w.session is None
                    and not w.busy and not w.external
                    and w._preview_path == path_result):
                w.media = media
                w._update_embedded_choices(media)
                w._update_audio_choices(media)
                w.menu_button.set_menu_model(w._build_menu())
                duration = media.duration
                w._preview_position = min(w._preview_position, max(0.0, duration - 1.0)) if duration else 0.0
                w.seekbar.set_state(w._preview_position, duration, 0.0)
                w.elapsed_label.set_text(fmt_time(w._preview_position))
                w.remaining_label.set_text(f"-{fmt_time(max(0.0, duration - w._preview_position))}" if duration else "--:--")
                info = " · ".join(bit for bit in (streamer.media_summary(media), fmt_time(duration)) if bit)
                name = (getattr(w, "_portal_queue_display_names", None) or {}).get(path_result)
                title = queue_metadata.media_title(path_result, media, name)
                w.np_title.set_text(title)
                w.preview.set_video(title, info)
                w._queue_preview(w._preview_position)
            w._rebuild_queue()

        def failed(message):
            if (generation == w._preview_generation
                    and w.now_playing is None and w.session is None
                    and not w.busy and not w.external and w._preview_path == path):
                w.np_meta.set_text(f"Cannot inspect media: {message}")
                w.preview.set_video(queue_metadata.media_title(path, display_name=display), "Media inspection failed")
                w.toast(f"Cannot inspect {pathlib.Path(path).name}: {message}", error=True)
            w._console(f"FFprobe failed for {pathlib.Path(path).name}: {message}")

        if not cache_hit:
            Async.run(work, done=done, failed=failed, domain="media")
        else:
            info = " · ".join(bit for bit in (streamer.media_summary(w.media), fmt_time(w.media.duration)) if bit)
            title = queue_metadata.media_title(path, w.media, display)
            w.np_title.set_text(title)
            w.preview.set_video(title, info)
            w.elapsed_label.set_text(fmt_time(w._preview_position))
            w.remaining_label.set_text(f"-{fmt_time(max(0.0, w.media.duration - w._preview_position))}" if w.media.duration else "--:--")
        w._refresh_controls()

    def _select_queue_path(self, path: str | None) -> None:
        w = self.w
        if path is None:
            w.queue_selection.set_selected(Gtk.INVALID_LIST_POSITION)
            return
        visible_position = 0
        for candidate in w.queue:
            if w._queue_row_matches(candidate):
                if candidate == path:
                    w.queue_selection.set_selected(visible_position)
                    return
                visible_position += 1
        w.queue_selection.set_selected(Gtk.INVALID_LIST_POSITION)

    def _on_queue_selection_changed(self, selection, _position, _n_items) -> None:
        w = self.w
        if not getattr(w, "_queue_model_updating", False):
            w._on_queue_selected(selection, selection.get_selected_item())

    def _retire_unqueued_preview(self) -> None:
        """Retire deleted local media without touching an owned TV session."""
        w = self.w
        if (w.session is not None or w.external or
                w._preview_path is None or w._preview_path in w.queue):
            return
        w._preview_generation += 1
        w._reset_ab_repeat()
        w._preview_pending = None
        w._unload_local_video()
        w._preview_path = None
        w._preview_position = 0.0
        if getattr(w, "_thumbnail_render_key", None):
            w._refresh_thumbnail_strip(0.0, visible=False)
        w.preview_picture.set_visible(False)
        w.media = None
        w._update_audio_choices(None)
        w.embedded_dropdown.set_visible(False)
        w.seekbar.set_state(0.0, 0.0, 0.0)
        w.elapsed_label.set_text("00:00")
        w.remaining_label.set_text("--:--")
        w.np_title.set_text("Ready to cast")
        w.np_meta.set_text("Open a film to inspect and cast it")

    @classmethod
    def install(cls, window) -> "QueueSelectionController":
        """Bind the selection and preview methods onto ``window``."""
        controller = cls(window)
        for name in QUEUE_SELECTION_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


QUEUE_SELECTION_METHODS = ('set_selection', '_select_queue_path', '_on_queue_selection_changed', '_retire_unqueued_preview')
