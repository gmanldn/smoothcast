"""Playback telemetry for the queue downloader's bandwidth arbiter (#8193). GTK-free.

``PlaybackFeed`` is the callable behind ``CommandProvider.playback_state``. It reports the
stream watchdog's fresh buffer-ahead seconds and keeps the arbiter's hysteresis flag. Background
jobs are decided from buffer seconds alone, so throughput and bitrate are reported as 0
(unmeasured). Missing, stale or failing telemetry returns None, which keeps the 8M default.
"""
from __future__ import annotations

import time

import torrent_bandwidth


class PlaybackFeed:
    def __init__(self, watchdog, clock=time.monotonic) -> None:
        self._watchdog = watchdog      # callable returning the current StreamWatchdog or None
        self._clock = clock
        self._throttled = False

    def __call__(self) -> dict | None:
        try:
            watchdog = self._watchdog()
            ahead = None if watchdog is None else watchdog.fresh_buffer_ahead(self._clock())
        except Exception:  # noqa: BLE001 - telemetry must never affect a download
            ahead = None
        if ahead is None:
            self._throttled = False
            return None
        state = {"throughput_bps": 0, "buffer_s": ahead, "playback_bps": 0,
                 "was_throttled": self._throttled}
        self._throttled = torrent_bandwidth.next_throttled(ahead, self._throttled)
        return state
