"""Preferences row that writes the redacted diagnostics bundle (#698).

Local only: the file lands in the home folder and nothing is uploaded. The write
runs off the GTK thread.
"""
from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk


class DiagnosePreferencesMixin:
    def _build_diagnose_row(self, group) -> None:
        self.diagnose_row = Adw.ActionRow(title="Save diagnostics bundle")
        self.diagnose_row.set_subtitle_lines(0)
        self.diagnose_row.set_subtitle(
            "Writes recent cast attempts and timings to your home folder with media paths and "
            "tokens removed. Nothing is sent anywhere.")
        self.diagnose_button = Gtk.Button(label="Save", valign=Gtk.Align.CENTER)
        self.diagnose_button.connect("clicked", lambda _b: self._run_diagnose())
        self.diagnose_row.add_suffix(self.diagnose_button)
        group.add(self.diagnose_row)

    def _run_diagnose(self) -> None:
        import diagnose_bundle
        import paths
        self.diagnose_button.set_sensitive(False)

        def work() -> None:
            try:
                text = f"Saved {diagnose_bundle.write_default(paths.cache_dir(), Path.home())}"
            except OSError as exc:
                text = f"Could not save: {exc.strerror or exc}"
            GLib.idle_add(done, text)

        def done(text: str) -> bool:
            self.diagnose_row.set_subtitle(text)
            self.diagnose_button.set_sensitive(True)
            return False

        threading.Thread(target=work, name="diagnose-bundle", daemon=True).start()
