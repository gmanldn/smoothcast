"""Desktop queue rows and input for changing the playback order."""
from __future__ import annotations

from gi_lazy import Gdk, Gio, GObject, Gtk, Pango  # desktop-only, loaded on first use (#961)

import playlist_control
import room_events
import secrets
import queue_metadata
import queue_row_accessibility
from castctl import fmt_time


_QUEUE_ITEM = None


def queue_item_class():
    """Build the GObject queue identity on first use so this module imports without PyGObject."""
    global _QUEUE_ITEM
    if _QUEUE_ITEM is None:
        class QueueItem(GObject.Object):
            """Stable queue identity retained by the recycled GTK model."""

            __gtype_name__ = "SmoothCastQueueItem"
            path = GObject.Property(type=str)
            current = GObject.Property(type=bool, default=False)

        _QUEUE_ITEM = QueueItem
    return _QUEUE_ITEM


def __getattr__(name: str):
    if name == "QueueItem":
        return queue_item_class()
    raise AttributeError(name)


class QueueRowController:
    """Composition replacement for QueueRowMixin (#691); all state stays on the window."""

    def __init__(self, window) -> None:
        self.w = window

    def _move_queue(self, index: int, delta: int) -> bool:
        w = self.w
        target = index + delta
        if w.busy or w._closing or index == target:
            return False
        if not (0 <= index < len(w.queue) and 0 <= target < len(w.queue)):
            return False
        w.selected_index = playlist_control.selection_after_move(
            w.selected_index, index, target,
        )
        queue_controller = getattr(w, "_queue_ctl", None)
        submit = getattr(queue_controller, "_submit_queue", None)
        if callable(submit):
            submit("move", index, target)
        else:
            room_events.store_for(w).submit(secrets.token_hex(8), "move", index, target)
        w._rebuild_queue()
        w._prewarm_queue_media()
        return True

    def _drop_queue_row(self, _drop, source, _x, y, row_height, destination) -> bool:
        w = self.w
        source_path = getattr(source, "path", None)
        destination_path = getattr(destination, "path", None)
        if source_path not in w.queue or destination_path not in w.queue:
            return False
        index = w.queue.index(source_path)
        destination_index = w.queue.index(destination_path)
        boundary = destination_index + (y >= row_height / 2 if row_height else False)
        # Retain a midpoint boundary in source order even when the search
        # filter hides other rows.
        target = boundary - (index < boundary)
        return w._move_queue(index, target - index)

    def _create_queue_list(self) -> Gtk.ListView:
        w = self.w
        w.queue_store = Gio.ListStore.new(queue_item_class())
        w.queue_filter = Gtk.CustomFilter.new(w._queue_item_matches)
        w.queue_filter_model = Gtk.FilterListModel.new(w.queue_store, w.queue_filter)
        w.queue_selection = Gtk.SingleSelection.new(w.queue_filter_model)
        w.queue_selection.set_autoselect(False)
        w.queue_selection.set_can_unselect(True)
        factory = Gtk.SignalListItemFactory.new()
        factory.connect("setup", w._queue_item_setup)
        factory.connect("bind", w._queue_item_bind)
        factory.connect("unbind", w._queue_item_unbind)
        view = Gtk.ListView.new(w.queue_selection, factory)
        view.add_css_class("boxed-list")
        view.connect("activate", w._on_queue_activated)
        w.queue_selection.connect("selection-changed", w._on_queue_selection_changed)
        w._queue_items_by_path = {}
        w._queue_model_paths = []
        w._queue_bulk_selected_paths = set()
        w._queue_check_buttons_by_path = {}
        w._queue_model_updating = False
        return view

    def _queue_item_setup(self, _factory, list_item) -> None:
        w = self.w
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("queue-row")
        row.set_margin_top(6)
        row.set_margin_bottom(6)
        row.set_margin_start(8)
        row.set_margin_end(8)
        row.set_accessible_role(Gtk.AccessibleRole.LIST_ITEM)
        row._list_item = list_item
        list_item.connect("notify::selected", lambda *_args: w._show_queue_moves(row, False))
        select = Gtk.CheckButton()
        select.set_tooltip_text("Select this queue item for removal")
        select.connect("toggled", lambda button: w._on_queue_bulk_selection_changed(row, button))
        index_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END)
        index_label.add_css_class("dim-label")
        index_label.add_css_class("caption")
        index_label.set_width_chars(2)
        handle = Gtk.Image.new_from_icon_name("list-drag-handle-symbolic")
        handle.set_tooltip_text("Drag to reorder the playback queue")
        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)

        def prepare_drag(_drag, _x, _y):
            if w.busy or w._closing:
                return None
            item = getattr(row, "queue_item", None)
            return (Gdk.ContentProvider.new_for_value(GObject.Value(queue_item_class(), item))
                    if item is not None else None)

        drag.connect("prepare", prepare_drag)
        handle.add_controller(drag)
        drop = Gtk.DropTarget.new(queue_item_class(), Gdk.DragAction.MOVE)
        drop.connect("drop", lambda d, source, x, y: w._drop_queue_row(
            d, source, x, y, row.get_height(), getattr(row, "queue_item", None)))
        row.add_controller(drop)
        title = Gtk.Label(xalign=0.0, hexpand=True, ellipsize=3)
        title.add_css_class("queue-title")
        duration_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END)
        duration_label.add_css_class("dim-label")
        duration_label.add_css_class("caption")
        def move(delta):
            item = getattr(row, "queue_item", None)
            if item is not None and item.path in w.queue:
                w._move_queue(w.queue.index(item.path), delta)
        up = w._icon_button("go-up-symbolic", "Move up", "flat", lambda: move(-1))
        down = w._icon_button("go-down-symbolic", "Move down", "flat", lambda: move(1))
        remove = w._icon_button("window-close-symbolic", "Remove", "flat", lambda: (
            w._remove_queue(w.queue.index(row.queue_item.path))
            if getattr(row, "queue_item", None) is not None
            and row.queue_item.path in w.queue else None))
        # Reorder arrows appear for the selected or hovered row only, which
        # leaves the title the full width (dragging the handle still works).
        row.move_buttons = (up, down)
        for button in row.move_buttons:
            button.set_visible(False)
        hover = Gtk.EventControllerMotion()
        hover.connect("enter", lambda *_a: w._show_queue_moves(row, True))
        hover.connect("leave", lambda *_a: w._show_queue_moves(row, False))
        row.add_controller(hover)
        for widget in (select, handle, index_label, title, duration_label, up, down, remove):
            row.append(widget)
        row.select_button = select
        row.index_label = index_label
        row.title_label = title
        row.duration_label = duration_label
        row.move_buttons = (up, down)
        list_item.set_child(row)

    def _queue_item_bind(self, _factory, list_item) -> None:
        w = self.w
        row = list_item.get_child()
        item = list_item.get_item()
        row.queue_item = item
        row.add_css_class("current") if item.current else row.remove_css_class("current")
        path = item.path
        w._queue_check_buttons_by_path[path] = row.select_button
        index = w.queue.index(path) if path in w.queue else list_item.get_position()
        title = w._queue_display_title(path)
        active = (path == w.now_playing and
                  (w.session is not None and w.session.state is not None or w.external))
        row.select_button.set_sensitive(not active)
        row.select_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [f"Currently playing: {title}" if active else f"Select {title} for removal"],
        )
        row.select_button.set_active(
            not active and path in getattr(w, "_queue_bulk_selected_paths", set()))
        row.index_label.set_text(str(index + 1))
        row.title_label.set_text(title)
        row.set_tooltip_text(title)
        duration = w.queue_durations.get(path)
        row.duration_label.set_text(fmt_time(duration) if duration else "")
        row.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [queue_row_accessibility.label(title, index + 1, len(w.queue), item.current)],
        )
        def update_current(_item, *_args):
            row.add_css_class("current") if item.current else row.remove_css_class("current")
            row.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [queue_row_accessibility.label(
                    row.title_label.get_text(), list_item.get_position() + 1,
                    len(w.queue), item.current)],
            )
            active = (path == w.now_playing and
                      (w.session is not None and w.session.state is not None or w.external))
            row.select_button.set_sensitive(not active)
            if active:
                getattr(w, "_queue_bulk_selected_paths", set()).discard(path)
                row.select_button.set_active(False)
            w._refresh_bulk_queue_remove()

        row._current_handler = item.connect("notify::current", update_current)
        for button, allowed in ((row.move_buttons[0], index > 0),
                                (row.move_buttons[1], index + 1 < len(w.queue))):
            button.set_sensitive(allowed)

    def _queue_item_unbind(self, _factory, list_item) -> None:
        row = list_item.get_child()
        item = getattr(row, "queue_item", None)
        handler = getattr(row, "_current_handler", None)
        if item is not None and handler is not None:
            item.disconnect(handler)
        path = getattr(item, "path", None)
        check_buttons = getattr(self.w, "_queue_check_buttons_by_path", {})
        if path is not None and check_buttons.get(path) is row.select_button:
            check_buttons.pop(path, None)
        row.queue_item = None

    def _queue_item_matches(self, item) -> bool:
        if not self.w.queue_search.get_text().strip():
            return True
        return self._queue_row_matches(item)

    def _queue_display_title(self, path: str) -> str:
        w = self.w
        entry = w._media_cache.get(path)
        media = (entry[1] if isinstance(entry, tuple) and len(entry) == 2
                 and entry[1] is not None else None)
        display_name = getattr(w, "_portal_queue_display_names", {}).get(path)
        # Rendering and search use cached metadata only. Cast preflight still
        # revalidates the source fingerprint before using it for playback.
        return queue_metadata.media_title(path, media, display_name)


    @staticmethod
    def _show_queue_moves(row, hovering: bool) -> None:
        list_item = getattr(row, "_list_item", None)
        visible = hovering or (list_item is not None and list_item.get_selected())
        for button in getattr(row, "move_buttons", ()):
            if button.get_visible() != visible:
                button.set_visible(visible)


    def _queue_row_matches(self, row) -> bool:
        w = self.w
        path = (row if isinstance(row, str) else
                getattr(row, "path", None) or getattr(row, "source_path", "") or "")
        return playlist_control.matches_query(
            path, w.queue_search.get_text(),
            display_title=w._queue_display_title(path),
        )

    @classmethod
    def install(cls, window) -> "QueueRowController":
        """Bind every method onto ``window`` and return the controller."""
        controller = cls(window)
        for name in QUEUE_ROW_CONTROLLER_METHODS:
            setattr(window, name, getattr(controller, name))
        return controller


QUEUE_ROW_CONTROLLER_METHODS = ('_move_queue', '_drop_queue_row', '_create_queue_list',
                                '_queue_item_setup', '_queue_item_bind', '_queue_item_unbind',
                                '_queue_item_matches', '_queue_display_title', '_show_queue_moves',
                                '_queue_row_matches')
