"""GUI-free health probe for staged SmoothCast generations (#580).

``managed_activation.verify_release`` hash-verifies a staged generation's
files before the probe runs; this probe answers a different question: can the
runtime run the staged generation right now? It reuses the installer's
GUI-free checks (Python 3.10+, cast dependencies, the web daemon payload
importing without ``gi``, GTK bindings only when SMOOTHCAST_REQUIRE_GTK is set,
media executables) and starts no GUI, window, network service or media file.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import bootstrap

APP_ENTRY = "src/cast_control.py"
DAEMON_ENTRY = "src/sc_core_daemon.py"  # the GTK-free launch target after the cutover (#2007)
ENTRIES = (APP_ENTRY, DAEMON_ENTRY)
VENV_PYTHONS = (".venv/bin/python", ".venv/bin/python3", ".venv/Scripts/python.exe")


def entry_present(generation: Path) -> bool:
    """True when the generation carries a launchable entry: the GTK app or the daemon.

    Either one counts so a generation staged before, during and after the cutover
    (and one that already dropped ``cast_control.py``) is probed the same way.
    """
    return any((Path(generation) / entry).is_file() for entry in ENTRIES)


def install_runtime(root: Path) -> Path | None:
    """The installation's own runtime interpreter, or None when it is absent.

    Staged generations share this one install-owned runtime (the deliberate
    shared-runtime decision in ``managed_activation``); callers fingerprint and
    record it with ``managed_activation.runtime_reference`` before activating.
    """
    root = Path(root)
    return next((root / part for part in VENV_PYTHONS if (root / part).is_file()), None)


DAEMON_IMPORT_CHECK = (
    "import sys; import sc_core_daemon; "
    "sys.exit(1 if 'gi' in sys.modules else 0)"
)


def _prepared_bytecode() -> str | None:
    """Where ``auto_update.warm_bytecode`` put this release's bytecode, which the daemon itself runs from."""
    try:
        import paths
        return str(paths.cache_dir() / "bytecode")
    except Exception:  # noqa: BLE001 - only saves time; without it the check compiles the sources itself
        return None


def daemon_importable(generation: Path, python: Path | str) -> bool:
    """True when the generation's web daemon imports under *python* without loading ``gi``.

    Imports only (no portal, socket, receiver or media) and never writes bytecode into
    the verified generation. It reads what was compiled ahead (#10798): Python compares
    that with each source's date and size, so changed source is compiled afresh.
    """
    env = {key: value for key, value in os.environ.items()
           if key not in ("PYTHONPATH", "PYTHONHOME")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(Path(generation) / "src")  # not a sys.path edit (#690)
    prepared = _prepared_bytecode()
    if prepared:
        env["PYTHONPYCACHEPREFIX"] = prepared
    try:
        result = subprocess.run(
            [str(python), "-c", DAEMON_IMPORT_CHECK],
            cwd=str(generation), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def default_probe(generation: Path, *, fallback_python: Path | None = None) -> bool:
    """Return True only when the runtime satisfies the staged generation."""
    generation = Path(generation)
    if not entry_present(generation):
        return False
    fallback = Path(fallback_python) if fallback_python is not None else Path(sys.executable)
    python = next((generation / part for part in VENV_PYTHONS
                   if (generation / part).is_file()), fallback)
    if not bootstrap.python_ok(python):
        return False
    # Legacy GTK opt-in applies only to a generation that still has a native
    # entry. A daemon-only release must not depend on stale desktop settings.
    legacy_opt_in = os.environ.get("SMOOTHCAST_REQUIRE_GTK", "").strip().lower() in {"1", "true", "yes", "on"}
    if (generation / APP_ENTRY).is_file() and not (generation / DAEMON_ENTRY).is_file() and legacy_opt_in:
        if not bootstrap.works(python, bootstrap.GUI_CHECK):
            return False
    if not bootstrap.works(python, bootstrap.CAST_DEPENDENCIES_CHECK):
        return False
    if (generation / DAEMON_ENTRY).is_file() and not daemon_importable(generation, python):
        return False
    return not bootstrap.check_tools()
