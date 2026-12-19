"""GTK-free pre-cast preview state owned by the application window.

The window keeps the preview picture and the local-playback handoff widgets and
drives decoding; this object owns only the generation/ownership bookkeeping so
the coalescing rules can be reasoned about and tested without a display.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PreviewState:
    """Mutable state for the local preview and its local-playback handoff."""

    path: str | None = None
    position: float = 0.0
    generation: int = 0
    pending: tuple[str, float, int] | None = None
    busy: bool = False
    timer_id: int = 0
    sparse: bool = False
    fast: bool = False
    inflight_sparse: bool = False
    head: float | None = None
    shown: tuple[str, int, float] | None = None
    local_video_path: str | None = None
    local_start_pending: float | None = None


class PreviewField:
    """Forward a window attribute to the GTK-free :class:`PreviewState`.

    ``MainWindow`` keeps a single ``_preview_state`` object; these descriptors
    preserve the legacy ``self._preview_*`` / ``self._local_*`` attribute names
    the transport and preview controllers already use, without keeping the
    fields themselves on the window. An optional ``coerce`` callable preserves
    the boolean coercion the old property setters applied.
    """

    __slots__ = ("name", "coerce")

    def __init__(self, name: str, coerce=None) -> None:
        self.name = name
        self.coerce = coerce

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return getattr(obj._preview_state, self.name)

    def __set__(self, obj, value) -> None:
        if self.coerce is not None:
            value = self.coerce(value)
        setattr(obj._preview_state, self.name, value)
