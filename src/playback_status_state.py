"""GTK-free current receiver/playback status owned by the application window."""
from __future__ import annotations

from dataclasses import dataclass, field

import stream_watchdog
import ab_repeat


@dataclass
class PlaybackStatusState:
    """Small mutable read model shared by transport and presentation controllers."""

    device_info: dict | None = None
    device_state: str = "IDLE"
    external: bool = False
    now_playing: str | None = None
    url_cast_url: str | None = None
    url_cast_seen: bool = False
    stream_watchdog: stream_watchdog.StreamWatchdog = field(
        default_factory=stream_watchdog.StreamWatchdog
    )
    ab_repeat: ab_repeat.ABRepeat = field(default_factory=ab_repeat.ABRepeat)
