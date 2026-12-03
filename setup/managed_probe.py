"""GUI-free health probe for staged SmoothCast generations (#580).

``managed_activation.verify_release`` hash-verifies a staged generation's
files before the probe runs; this probe answers a different question: can the
runtime run the staged generation right now? It reuses the installer's
GUI-free checks (Python 3.10+, cast dependencies, GTK bindings only when
SMOOTHCAST_REQUIRE_GTK is set,
media executables) and starts no GUI, window, network service or media file.
"""
from __future__ import annotations

import sys
from pathlib import Path

import bootstrap

APP_ENTRY = "src/cast_control.py"
VENV_PYTHONS = (".venv/bin/python", ".venv/bin/python3", ".venv/Scripts/python.exe")


def install_runtime(root: Path) -> Path | None:
    """The installation's own runtime interpreter, or None when it is absent.

    Staged generations share this one install-owned runtime (the deliberate
    shared-runtime decision in ``managed_activation``); callers fingerprint and
    record it with ``managed_activation.runtime_reference`` before activating.
    """
    root = Path(root)
    return next((root / part for part in VENV_PYTHONS if (root / part).is_file()), None)


def default_probe(generation: Path, *, fallback_python: Path | None = None) -> bool:
    """Return True only when the runtime satisfies the staged generation."""
    generation = Path(generation)
    if not (generation / APP_ENTRY).is_file():
        return False
    fallback = Path(fallback_python) if fallback_python is not None else Path(sys.executable)
    python = next((generation / part for part in VENV_PYTHONS
                   if (generation / part).is_file()), fallback)
    if not bootstrap.python_ok(python):
        return False
    # GTK is an optional extra: absent GTK must not fail an update (#350).
    if not bootstrap.gui_ok(python):
        return False
    if not bootstrap.works(python, bootstrap.CAST_DEPENDENCIES_CHECK):
        return False
    return not bootstrap.check_tools()
