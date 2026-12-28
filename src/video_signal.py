"""Source video signal diagnostics from probe metadata (#6381).

Pure and receiver-independent: only reports values the probe measured, lists
what is unavailable, and never infers a counter. No I/O except via a caller's probe.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping

_HDR = {"smpte2084": "pq", "arib-std-b67": "hlg", "bt709": "sdr", "smpte170m": "sdr",
        "bt470bg": "sdr", "iec61966-2-1": "sdr"}
_FIELDS = ("codec", "width", "height", "frame_rate", "color_range", "color_primaries",
           "color_transfer", "pix_fmt", "hdr")


def _dimension(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= 16384 else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value and value != "unknown" else None


def _rate(value: object) -> float | None:
    if not isinstance(value, str) or "/" not in value:
        return None
    num, _, den = value.partition("/")
    try:
        n, d = int(num), int(den)
    except ValueError:
        return None
    rate = n / d if n > 0 and d > 0 else None
    return rate if rate is not None and rate <= 1000 else None


def source_signal(stream: Mapping[str, object] | None) -> dict:
    """Normalise one ffprobe-style video stream; absent or invalid fields are None."""
    s = stream if isinstance(stream, Mapping) else {}
    transfer = _text(s.get("color_transfer"))
    avg, raw = _rate(s.get("avg_frame_rate")), _rate(s.get("r_frame_rate"))
    out = {
        "codec": _text(s.get("codec_name")),
        "width": _dimension(s.get("width")),
        "height": _dimension(s.get("height")),
        "frame_rate": avg,
        "color_range": _text(s.get("color_range")),
        "color_primaries": _text(s.get("color_primaries")),
        "color_transfer": transfer,
        "pix_fmt": _text(s.get("pix_fmt")),
        "hdr": _HDR.get(transfer) if transfer else None,
        "vfr": bool(avg and raw and abs(avg - raw) / raw > 0.01),
    }
    out["unavailable"] = [name for name in _FIELDS if out[name] is None]
    return out


class SignalCache:
    """Small LRU keyed by source identity, so hidden tabs never re-probe."""

    def __init__(self, limit: int = 16) -> None:
        self._limit = max(1, limit)
        self._items: OrderedDict[object, dict] = OrderedDict()

    def get(self, identity: object, probe: Callable[[object], Mapping[str, object] | None]) -> dict:
        if identity in self._items:
            self._items.move_to_end(identity)
            return self._items[identity]
        signal = source_signal(probe(identity))
        self._items[identity] = signal
        while len(self._items) > self._limit:
            self._items.popitem(last=False)
        return signal


def observations(source: dict, *, local: Mapping | None = None, cast: Mapping | None = None,
                 mesh: Mapping | None = None) -> dict:
    """Keep local, Cast and mesh observations separate; None means not measured."""
    return {"source": source, "local": dict(local) if local is not None else None,
            "cast": dict(cast) if cast is not None else None,
            "mesh": dict(mesh) if mesh is not None else None}
