"""Bounded, never-raising read of config.json for small policy modules (#1235).

A runaway, hostile or deeply nested file must degrade to "use defaults", never crash start-up or a
playback path: the read is capped, and nesting/overflow/type failures are swallowed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_CONFIG_BYTES = 4 * 1024 * 1024


def read_config(path: Path | str, max_bytes: int = MAX_CONFIG_BYTES) -> Any | None:
    """The parsed JSON value, or None when missing, oversized, unreadable or malformed."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            return None
        return json.loads(data.decode("utf-8-sig"))  # a hand-edited file may carry a BOM, as config_control tolerates
    except (OSError, ValueError, RecursionError, OverflowError, TypeError, MemoryError):
        return None
