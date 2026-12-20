"""GTK-free profile loading and shared config persistence wiring."""
from __future__ import annotations

import logging
from pathlib import Path
import threading
from typing import Callable

import config_control
import config_defaults
import paths

_path: Path | None = None
_defaults: dict | None = None
_writer: config_control.DebouncedWriter | None = None
_on_error: Callable[[str], None] | None = None
_lock = threading.Lock()


def load_config(path: Path | None = None, defaults: dict | None = None) -> dict:
    """Load the validated profile without starting a GUI or a writer.

    New headless callers resolve the canonical platform path on demand. The
    legacy GTK adapter supplies its existing path explicitly, so an installed
    profile is not relocated by this extraction.
    """
    profile = paths.config_dir() / "config.json" if path is None else path
    schema = config_defaults.DEFAULTS if defaults is None else defaults
    return config_control.load_file(profile, schema)


def configure(path: Path, defaults: dict, on_error: Callable[[str], None]) -> None:
    global _path, _defaults, _on_error
    _path = Path(path)
    _defaults = defaults
    _on_error = on_error


def _config_writer() -> config_control.DebouncedWriter:
    global _writer
    if _path is None:
        raise RuntimeError("config persistence is not configured")
    with _lock:
        if _writer is None:
            _writer = config_control.DebouncedWriter(
                lambda cfg: config_control.save_file(_path, cfg, snapshot_only=True),
                on_error=_on_error or logging.error,
            )
    return _writer


def save_config(cfg: dict) -> None:
    _config_writer().submit(cfg)


def refresh_config(cfg: dict) -> bool:
    if _path is None or _defaults is None:
        return False
    return config_control.refresh_file(_path, cfg, _defaults)


def flush_config() -> bool:
    if _writer is None:
        return True
    ok = _writer.flush()
    if not ok and _on_error is not None:
        _on_error("SmoothCast settings did not finish saving during shutdown")
    return ok



def confirm_room_name(name: str) -> bool:
    """Confirm a completed write and the exact persisted label, off the owner loop."""
    path = _path
    if path is None or not flush_config():
        return False
    raw = config_control._read_object(path)
    return bool(raw is not None and raw.get("schema_version") == config_control.SCHEMA_VERSION
                and raw.get("room_name") == name)
