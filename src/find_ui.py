"""Desktop "Find in the house" window: search every shared library (#413)."""
from __future__ import annotations

import find_results
from gi_lazy import Adw, GLib, Gtk
from portal_errors import PortalRequestError
from ui_async import Async

DEBOUNCE_MS = 150
RENDER_BATCH_SIZE = 50


class FindWindow:
    def __init__(self, owner) -> None:
        self.window = Adw.Window(transient_for=owner, modal=False, title="Find in the house")
        self.owner = owner
        self._timer = 0
        self._ticket = 0
        self._render_source = 0
        self.window.set_default_size(560, 600)
        self.entry = Gtk.SearchEntry(placeholder_text="Search films, shows and music in every computer")
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["Search every computer"])
        self.entry.connect("search-changed", self._queue_search)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.add_css_class("dim-label")
        self.status.set_accessible_role(Gtk.AccessibleRole.STATUS)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow(vexpand=True, child=self.list)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                      margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        box.append(self.entry)
        box.append(self.status)
        box.append(scroller)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(box)
        self.window.set_content(view)
        self.entry.grab_focus()

    def get_visible(self) -> bool:
        return self.window.get_visible()

    def present(self) -> None:
        self.window.present()

    def _queue_search(self, _entry) -> None:
        self._ticket += 1
        if self._render_source:
            GLib.source_remove(self._render_source)
            self._render_source = 0
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(DEBOUNCE_MS, self._run)

    def _run(self) -> bool:
        self._timer = 0
        text = self.entry.get_text().strip()
        self._ticket += 1
        ticket = self._ticket
        if not text:
            self._render({"groups": []}, "")
            return False
        self.status.set_text("Searching...")
        Async.run(lambda: self.owner._house_search(text),
                  done=lambda data: ticket == self._ticket and self._render(data, text),
                  failed=lambda _e: ticket == self._ticket and self.status.set_text(
                      "Search is unavailable right now."),
                  domain="media", valid=lambda: self.get_visible())
        return False

    def _render(self, data: dict, text: str) -> None:
        if self._render_source:
            GLib.source_remove(self._render_source)
            self._render_source = 0
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        rows = find_results.flatten(data)
        pending = len(data.get("pending_origins") or [])
        self._append_result_batch(rows, 0, self._ticket, text, pending)

    def _append_result_batch(self, rows, start: int, ticket: int,
                             text: str, pending: int) -> bool:
        if ticket != self._ticket:
            # A stale idle may already be dispatched when a new query replaces
            # it. Do not clear the new query's source handle here.
            return False
        end = min(start + RENDER_BATCH_SIZE, len(rows))
        for item in rows[start:end]:
            row = Adw.ActionRow(title=GLib.markup_escape_text(item.title),
                                subtitle=GLib.markup_escape_text(item.subtitle))
            if item.key:
                button = Gtk.Button(label="Add to Up Next", valign=Gtk.Align.CENTER,
                                    sensitive=item.can_add)
                if not item.can_add:
                    button.set_tooltip_text("Its computer is offline")
                button.connect("clicked", lambda b, key=item.key: self._add(b, key))
                row.add_suffix(button)
            self.list.append(row)
        if end < len(rows):
            self._render_source = GLib.idle_add(
                self._append_result_batch, rows, end, ticket, text, pending)
            return False
        self._render_source = 0
        if rows:
            self.status.set_text(f"{len(rows)} result{'s' if len(rows) != 1 else ''}"
                                 + (f" - still checking {pending} computer{'s' if pending != 1 else ''}"
                                    if pending else ""))
        else:
            self.status.set_text(f"Nothing in the house matches “{text}”." if text else "")

    def _add(self, button, key: str) -> None:
        button.set_sensitive(False)
        try:
            message = self.owner._portal_queue_action("queue_add_key", {"key": key})
        except PortalRequestError as exc:
            self.owner.toast(exc.message, error=True)
            button.set_sensitive(True)
            return
        self.owner.toast(message or "Added to Up Next")
        button.set_label("Added")


class FindController:
    """Composition replacement for FindMixin (#691): MainWindow entry points for the Find window."""

    def __init__(self, window) -> None:
        self.w = window
        self._window = None

    def action_find_house(self) -> None:
        window = self._window
        if window is None or not window.get_visible():
            window = FindWindow(self.w)
            self._window = window
        window.present()

    def house_search(self, text: str) -> dict:
        """Federated search when the mesh library is running, else this computer only."""
        mesh = getattr(self.w, "_mesh_library", None)
        if mesh is not None:
            return mesh.search_service.search(text, 50)
        indexer = getattr(self.w, "_library_indexer", None)
        return indexer.search(text, 50) if indexer is not None else {"groups": []}
