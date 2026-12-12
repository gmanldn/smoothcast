#!/usr/bin/env python3
"""GTK-free watch-history recording (split from bookmark_ui, GTK retirement).

The desktop mixin inherits it and the headless host calls it directly, so the
history logic outlives the bookmark dialogs.
"""
from __future__ import annotations

import time
from typing import Any

import fingerprint
import watch_history
from config_persistence import save_config
from settings import HistorySettings, TrackSettings


class WatchRecorder:
    # Supplied by the host classes that mix this in.
    session: Any
    _preview_path: Any
    _preview_position: Any
    now_playing: Any
    tracker: Any
    media: Any
    queue_durations: Any
    cfg: Any

    def _record_watch(self, event: str) -> None:
        """Append a bounded watch-state entry for the current film."""
        previewing = self.session is None and self._preview_path is not None
        path = self._preview_path if previewing else self.now_playing
        if not path:
            return
        source = "preview" if previewing else "cast"
        position = self._preview_position if previewing else (self.tracker.value() or 0.0)
        duration = self.tracker.duration or (self.media.duration if self.media else 0.0)
        if not duration and previewing:
            duration = self.queue_durations.get(path, 0.0)
        tracks = {
            "audio": TrackSettings.from_config(self.cfg).audio_by_file.get(path),
            "subtitle": TrackSettings.from_config(self.cfg).subtitle_by_file.get(path),
        }
        stamp = watch_history.fingerprint(path)
        content_key = fingerprint.KEYS.get(path)   # non-blocking; None until hashed
        history = watch_history.record(
            HistorySettings.from_config(self.cfg).watch_history, path, event, position, time.time(),
            source=source, duration=duration, fingerprint=stamp, tracks=tracks,
            content_key=content_key,
        )
        if event == "start" and position:
            history = watch_history.record(
                history, path, "resumed", position, time.time(), source=source,
                duration=duration, fingerprint=stamp, tracks=tracks, content_key=content_key,
            )
        self.cfg["watch_history"] = history
        save_config(self.cfg)
