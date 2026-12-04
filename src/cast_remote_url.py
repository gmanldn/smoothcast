"""Casting a remote URL or YouTube link straight to the receiver."""
from __future__ import annotations
from gi_lazy import Adw, Gtk  # desktop-only namespaces, loaded on first use
import gui_link_add


class RemoteUrlCastMixin:
    """The GTK dialogs; ``_cast_remote_url`` itself is ``remote_url_handoff.RemoteUrlHandoffMixin``."""
    def _open_url(self) -> None:
        dialog = Adw.AlertDialog.new("Open URL", "Paste a stream URL")
        entry = Gtk.Entry()
        entry.set_placeholder_text("https://...")
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Stream URL"])
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("open", "Open")
        dialog.set_default_response("open")
        dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        def on_resp(d, r):
            if r == "open":
                url = entry.get_text().strip()
                if url and gui_link_add.is_youtube(url):
                    self._add_youtube_link(url)    # a page, not media: acquire into Up Next
                elif url:
                    self._cast_remote_url(url)
        dialog.connect("response", on_resp)
        dialog.present(self)

    def _add_youtube(self) -> None:
        gui_link_add.show_dialog(self)

    def _add_youtube_link(self, url: str) -> None:
        gui_link_add.add_link(self, url)
