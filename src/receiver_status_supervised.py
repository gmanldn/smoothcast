"""Supervisor adapter for the receiver status feed (ARCH-04, #692 slice). GTK-free.

``supervisor.Service`` over ``receiver_watch.ReceiverStatus``: ``healthy`` is
"the feed loop has not died", ``start`` (the supervisor's restart) replaces a
dead feed on the same receiver without disturbing the armed item, and ``stop``
closes the feed (keeping the armed item) within the supervisor's bounded stop.
"""
from __future__ import annotations

from typing import Any


class ReceiverStatusSupervised:
    def __init__(self, status: Any) -> None:
        self._status = status

    def start(self) -> None:
        self._status.restart()

    def healthy(self) -> bool:
        return bool(self._status.healthy())

    def stop(self) -> None:
        self._status.stop_feed()
