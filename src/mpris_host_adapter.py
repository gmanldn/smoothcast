"""MPRIS ports over ``HeadlessOwner`` for the windowless daemon (slice 8b). GTK-free.

``HostAdapter`` is both the ``CommandPort`` and the ``StatePort`` that
``mpris_service.Ports`` needs, so media keys and desktop widgets drive the same
owner the local API does. Refused commands are ignored (the owner already
reports why); nothing here touches a receiver or the bus.
"""
from __future__ import annotations

import os

import headless_owner
import mpris_service


class HostAdapter:
    def __init__(self, owner: headless_owner.HeadlessOwner) -> None:
        self._owner = owner
        self._volume = 1.0

    # -- state ---------------------------------------------------------------
    def _state(self) -> tuple[dict, bool]:
        snap = self._owner.snapshot()
        playback = snap["playback"]
        mine = playback["owner"] == headless_owner.OWNER_ID and playback["status"] != "idle"
        return snap, mine

    def snapshot(self) -> mpris_service.MprisSnapshot:
        snap, mine = self._state()
        if not mine:
            return mpris_service.MprisSnapshot(
                volume=self._volume, can_play=self._owner.has_receiver and bool(snap["queue"]["items"]),
                can_control=self._owner.has_receiver)
        playback = snap["playback"]
        item = str(playback["item"] or "")
        items = [entry["item"] for entry in snap["queue"]["items"]]
        index = items.index(item) if item in items else -1
        position = playback["position"]
        paused = playback["status"] == "paused"
        return mpris_service.MprisSnapshot(
            playback_status="Paused" if paused else "Playing",
            title=os.path.basename(item) or item,
            track_id=mpris_service._track_id(f"track:{item}"),
            position_us=int(max(0.0, float(position or 0.0)) * 1_000_000),
            volume=self._volume,
            can_play=True, can_pause=True, can_seek=True, can_control=True,
            can_go_next=0 <= index < len(items) - 1,
            can_go_previous=index > 0)

    # -- commands (a refusal is already reported by the owner; never raise) --
    def _status(self) -> str:
        snap, mine = self._state()
        return snap["playback"]["status"] if mine else "idle"

    def play(self) -> None:
        status = self._status()
        if status == "paused":
            self._owner.handle("resume", {})
        elif status == "idle":
            items = self._owner.snapshot()["queue"]["items"]
            if items:
                self._owner.handle("play", {"media": items[0]["item"]})

    def pause(self) -> None:
        if self._status() == "playing":
            self._owner.handle("pause", {})

    def play_pause(self) -> None:
        if self._status() == "playing":
            self.pause()
        else:
            self.play()

    def stop(self) -> None:
        self._owner.handle("stop", {})

    def next(self) -> None:
        self._owner.step(1)

    def previous(self) -> None:
        self._owner.step(-1)

    def seek_to(self, seconds: float) -> None:
        self._owner.handle("seek", {"position": max(0.0, float(seconds))})

    def set_volume(self, level: float) -> None:
        level = min(1.0, max(0.0, float(level)))
        if self._owner.handle("volume", {"level": level}).get("accepted"):
            self._volume = level
