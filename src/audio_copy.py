"""Decide whether an audio stream may be stream-copied to a TV or renderer.

ffprobe reports HE-AAC (SBR/PS) and xHE-AAC with ``codec_name=aac`` too, so a
codec-name check alone treats them as plain AAC-LC. Desktop players decode
them, but TVs and DLNA/Cast renderers commonly drop the audio of a copied
HE-AAC stream and play the picture silently (#2253). Only MP3 and AAC-LC (or
an AAC stream whose profile ffprobe did not report) are copied; everything
else is re-encoded to AAC-LC by the caller.

No GTK, process or network dependency.
"""
from __future__ import annotations


def audio_copy_safe(codec: object, profile: object = "") -> bool:
    """True if *codec*/*profile* can be copied or direct-played unchanged."""
    name = str(codec or "").strip().lower()
    if name == "mp3":
        return True
    if name != "aac":
        return False
    if not isinstance(profile, str):
        return True  # profile not reported by the probe
    return profile.strip().lower() in {"", "lc"}
