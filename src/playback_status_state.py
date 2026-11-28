"""GTK-free current receiver/playback status owned by the application window."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PlaybackStatusState:
    """Small mutable read model shared by transport and presentation controllers."""

    device_info: dict | None = None
    device_state: str = "IDLE"
    external: bool = False
    now_playing: str | None = None
    url_cast_url: str | None = None
    url_cast_seen: bool = False
