"""Conservative, GTK-free HDR10-to-SDR conversion for unqualified receivers.

Only complete PQ / BT.2020 signalling is eligible. Unknown transfer or gamut
metadata must not be guessed into a colour conversion.
"""
from __future__ import annotations

from functools import lru_cache
import re
import subprocess

from async_jobs import UserFacingError
import errors
import media_tools

# Linearise the PQ signal before Hable tone mapping, then convert gamut,
# transfer and matrix to BT.709. Preserve the existing 8-bit 4:2:0 baseline.
SDR_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,"
    "tonemap=tonemap=hable:desat=0,"
    "zscale=t=bt709:m=bt709:p=bt709,format=yuv420p"
)


class TonemapUnavailable(UserFacingError):
    """FFmpeg cannot provide a safe SDR conversion for known HDR10 media."""


def filter_for(media: object) -> str | None:
    """Return an SDR filter only for verified HDR10 signalling."""
    transfer = str(getattr(media, "color_transfer", "") or "").lower()
    primaries = str(getattr(media, "color_primaries", "") or "").lower()
    matrix = str(getattr(media, "color_space", "") or "").lower()
    if transfer == "smpte2084" and primaries == "bt2020" and matrix in {
        "bt2020nc", "bt2020c"
    }:
        return SDR_FILTER
    return None


@lru_cache(maxsize=1)
def _listed_filters() -> frozenset[str]:
    """Filter names from a completed listing; failures raise so they are not cached."""
    result = subprocess.run(
        [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-filters"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=False,
    )
    if result.returncode:
        raise OSError(f"ffmpeg -filters exited with {result.returncode}")
    return frozenset(re.findall(r"(?m)^\s*[.A-Z|]{3}\s+(\w+)\s+", result.stdout))


def filters_available() -> bool:
    """Ask the selected FFmpeg once it answers. No device or GUI access is involved.

    A timed-out or failed probe (busy host) is retried on the next call (#3035).
    """
    try:
        names = _listed_filters()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return {"zscale", "tonemap"}.issubset(names)


filters_available.cache_clear = _listed_filters.cache_clear  # type: ignore[attr-defined]


def require_available(media: object) -> None:
    """Reject unsupported HDR before a current receiver session is replaced."""
    if filter_for(media) and not filters_available():
        spec = errors.CATALOGUE["ffmpeg.filters_missing"]
        raise TonemapUnavailable(
            spec.message,
            detail="HDR10 conversion requires FFmpeg filters zscale and tonemap",
            code=spec.code,
        )
