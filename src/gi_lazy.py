"""Deferred GTK namespaces for desktop-only code paths (#2007, #961). GTK-free to import.

``from gi_lazy import GLib, Gtk`` gives module-level names that resolve the real
``gi.repository`` module on first attribute access. A controller whose logic is
shared with headless owners can then be imported (and unit tested) without
PyGObject; only the methods that open a dialog or touch a widget need GTK.
Every remaining desktop touchpoint is findable with ``grep gi_lazy``.
"""
from __future__ import annotations

import importlib

_VERSIONS = {"Gtk": "4.0", "Adw": "1"}


class _Namespace:
    __slots__ = ("_name", "_module")

    def __init__(self, name: str) -> None:
        self._name = name
        self._module = None

    def _load(self):
        if self._module is None:
            import gi  # desktop-only: first use of a GTK namespace

            for namespace, version in _VERSIONS.items():
                try:
                    gi.require_version(namespace, version)
                except ValueError:
                    pass  # already pinned, or not installed for a namespace we do not use
            self._module = importlib.import_module(f"gi.repository.{self._name}")
        return self._module

    def __getattr__(self, attribute: str):
        return getattr(self._load(), attribute)

    def __repr__(self) -> str:
        return f"<gi_lazy {self._name}>"


Adw = _Namespace("Adw")
Gio = _Namespace("Gio")
GLib = _Namespace("GLib")
Gtk = _Namespace("Gtk")
