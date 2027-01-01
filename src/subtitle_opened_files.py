"""Files opened from the room page for the film on the TV: where they are kept, and how they go (#8528).

Apart from ``subtitle_open``, which answers the page: the cast modules, and with them the
isolated cast agent, need only this much (docs/CAST_AGENT.md section 1). GTK-free.
"""
from __future__ import annotations

from pathlib import Path

import error_log
import paths

PICKER_INDEX = 8189  # beside the indexes in cast_receiver_subtitles, which imports this module


def folder() -> Path:
    return paths.data_dir() / "opened-captions"


def remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        error_log.log("An opened subtitle file could not be removed", exc_info=True,
                      code="cast.backend_failure")


def sweep() -> None:
    """Startup only: files a killed run left behind. Only names this module generates."""
    try:
        for old in folder().glob("caption-*.srt"):
            remove(old)
    except OSError:
        error_log.log("Opened subtitle files could not be removed", exc_info=True,
                      code="cast.backend_failure")
