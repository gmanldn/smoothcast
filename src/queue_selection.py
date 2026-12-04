#!/usr/bin/env python3
"""Queue row selection and local pre-cast preview (split from cast_queue, #1992).

Choosing a queue row is a local, pre-cast action: it marks the active row and
inspects that film for the embedded preview without ever touching an owned TV
session. The queue-port helpers it submits through stay on ``QueueController``
and are reached through the window, so this module owns no queue state.
"""
from __future__ import annotations
from gi_lazy import Gtk  # desktop-only namespaces, loaded on first use

from queue_preview import QueuePreviewController


class QueueSelectionController(QueuePreviewController):
    """Selection and local preview for the desktop queue (#691, #1992)."""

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

    @classmethod
    def install(cls, window) -> "QueueSelectionController":
        """Bind the selection and preview methods onto ``window``."""
        controller = cls(window)
        for name in QUEUE_SELECTION_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


QUEUE_SELECTION_METHODS = ('set_selection', '_select_queue_path', '_on_queue_selection_changed', '_retire_unqueued_preview')
