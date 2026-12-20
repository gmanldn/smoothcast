"""Shared release policy and version-banner parser for FFmpeg callers."""
from __future__ import annotations

import re


MINIMUM = (5, 0)
_HEADER = re.compile(
    r"^ffmpeg version n?(?P<major>[0-9]+)\.(?P<minor>[0-9]+)"
    r"(?:\.[0-9]+)?(?:[-+~][^\s]+)?(?:\s|$)",
    re.IGNORECASE,
)


def parse_version(output: str) -> tuple[int, int] | None:
    """Read the actual binary banner; never guess from a filename or package."""
    if not isinstance(output, str):
        return None
    first = output.splitlines()[0].strip() if output.splitlines() else ""
    match = _HEADER.match(first)
    return (int(match["major"]), int(match["minor"])) if match else None
