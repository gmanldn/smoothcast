"""Pure decision: may the HLS stream carry the source video unchanged (``-c:v copy``)? (#2363)

Re-encoding costs a CPU/GPU core, quality and start-up time, so a source the receiver
already plays is copied. Anything uncertain re-encodes: this module only ever says "copy"
for plain 8-bit 4:2:0 H.264 at or below High@4.1 with every video filter inactive.
No GTK, process or network dependency.
"""
from __future__ import annotations

COPY_PROFILES = frozenset({"baseline", "constrained baseline", "main", "high"})
COPY_PIX_FMTS = frozenset({"yuv420p", "yuvj420p"})
MAX_COPY_HEIGHT = 1080
MAX_COPY_WIDTH = 1920
MAX_COPY_LEVEL = 41  # High@4.1, the encoder path's own ceiling
MAX_COPY_FPS = 30.01  # the encoder path already caps above this with -r 30


def video_copy_reason(media, *, speed: float = 1.0, rotation: int = 0, burn_subtitles: bool = False,
                      picture_adjusted: bool = False, hdr: bool = False, aspect_changed: bool = False,
                      offset_seconds: float = 0.0) -> str:
    """"" when the video may be copied, else the first reason it must be encoded."""
    checks = (
        (str(getattr(media, "vcodec", "")).lower() != "h264", "source is not H.264"),
        (str(getattr(media, "vprofile", "")).strip().lower() not in COPY_PROFILES, "H.264 profile not copyable"),
        (not 0 < int(getattr(media, "vlevel", 0) or 0) <= MAX_COPY_LEVEL, "H.264 level unknown or above 4.1"),
        (str(getattr(media, "pix_fmt", "")).lower() not in COPY_PIX_FMTS, "not 8-bit 4:2:0"),
        (not 0 < int(getattr(media, "height", 0) or 0) <= MAX_COPY_HEIGHT, "taller than 1080p or unknown"),
        (not 0 < int(getattr(media, "width", 0) or 0) <= MAX_COPY_WIDTH, "wider than 1920 or unknown"),
        (offset_seconds > 0, "resume offset needs a frame-accurate start"),
        (not 0 < float(getattr(media, "fps", 0) or 0) <= MAX_COPY_FPS, "frame rate above 30 or unknown"),
        (speed != 1.0, "playback speed changed"),
        (rotation != 0, "rotation requested"),
        (burn_subtitles, "subtitles are burned in"),
        (picture_adjusted, "picture adjustments active"),
        (hdr, "HDR tone-mapping needed"),
        (aspect_changed, "aspect override"),
        (getattr(media, "browser_source", None) is not None, "live browser source"),
    )
    for failed, why in checks:
        if failed:
            return why
    return ""


def video_copy_args() -> list[str]:
    """Output codec args for a copied stream; replaces ``_codec_args`` output (no filters, no -r,
    no forced keyframes: segments cut on the source's own keyframes)."""
    return ["-c:v", "copy", "-bsf:v", "h264_mp4toannexb"]
