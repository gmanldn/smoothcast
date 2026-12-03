"""Preferences row that writes the redacted diagnostics bundle (#698).

Local only: the file lands in the home folder and nothing is uploaded. The write
runs off the GTK thread.
"""
from __future__ import annotations

from gi_lazy import Adw, Gtk  # desktop-only namespaces, loaded on first use (#961)

from ui_async import Async


class DiagnosePreferencesMixin:
    def _build_diagnose_row(self, group) -> None:
        self.diagnose_row = Adw.ActionRow(title="Save diagnostics bundle")
        self.diagnose_row.set_subtitle_lines(0)
        self.diagnose_row.set_use_markup(False)  # shows OS error text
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

        def work() -> str:
            try:
                return f"Saved {diagnose_bundle.write_default(paths.cache_dir(), paths.home())}"
            except OSError as exc:
                return f"Could not save: {exc.strerror or exc}"

        def done(text: str) -> None:
            self.diagnose_row.set_subtitle(text)
            self.diagnose_button.set_sensitive(True)

        Async.run(work, done=done, failed=done)
