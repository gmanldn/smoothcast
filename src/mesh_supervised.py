"""Supervisor adapter for the mesh facade (ARCH-04, #692 slice). GTK-free.

``MeshService.start`` reports failure by returning ``False`` rather than raising,
which a ``supervisor.Service`` would read as success. This adapter turns that
into an exception so the supervisor records the failure and applies its
restart backoff; ``healthy`` and ``stop`` delegate unchanged.
"""
from __future__ import annotations

from typing import Any


class MeshSupervised:
    def __init__(self, service: Any) -> None:
        self._service = service

    def start(self) -> None:
        if not self._service.start():
            detail = getattr(self._service, "error", "") or getattr(self._service, "state", "")
            raise RuntimeError(f"mesh did not start: {detail}"[:200])

    def healthy(self) -> bool:
        return bool(self._service.healthy())

    def stop(self) -> None:
        self._service.stop()
