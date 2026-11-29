"""GTK-free flags for in-flight receiver operations."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class OperationState:
    """Shared state used to prevent overlapping casts, polls and scans."""

    busy: bool = False
    poll_busy: bool = False
    scan_busy: bool = False
