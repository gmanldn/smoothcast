"""VLC input-adapter parity matrix (Refs #8199, parent #8178).

Pure classification: maps an input locator to an explicit status so an
unsupported source is a recorded gap, never a silent refusal counted as a pass.
No network, device or drive access happens here.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

SUPPORTED = "supported"      # existing SmoothCast path plays it
GAP = "gap"                  # VLC plays it; SmoothCast path unresolved
EXCLUDED = "excluded"        # legal/platform exclusion, recorded
UNKNOWN = "unknown"          # not classified; must not count as parity

LIVE = "live"
SEEKABLE = "seekable"
DISC = "disc"
CAPTURE = "capture"
PLAYLIST = "playlist"


@dataclass(frozen=True)
class InputClass:
    family: str
    status: str
    semantics: str
    note: str


_SCHEMES = {
    "http": InputClass("network", SUPPORTED, SEEKABLE, "HTTP(S) file or stream"),
    "https": InputClass("network", SUPPORTED, SEEKABLE, "HTTP(S) file or stream"),
    "rtsp": InputClass("network", GAP, LIVE, "needs FFmpeg RTSP ingest adapter"),
    "rtp": InputClass("network", GAP, LIVE, "needs FFmpeg RTP ingest adapter"),
    "udp": InputClass("network", GAP, LIVE, "unicast/multicast; SSRF policy required"),
    "smb": InputClass("share", GAP, SEEKABLE, "legacy share; credentials policy required"),
    "nfs": InputClass("share", GAP, SEEKABLE, "legacy share; platform dependent"),
    "dvd": InputClass("disc", GAP, DISC, "unencrypted only; title/chapter navigation"),
    "dvdsimple": InputClass("disc", GAP, DISC, "unencrypted only"),
    "bluray": InputClass("disc", GAP, DISC, "unencrypted only; libbluray"),
    "cdda": InputClass("disc", GAP, DISC, "audio CD track navigation"),
    "vcd": InputClass("disc", GAP, DISC, "VCD track navigation"),
    "v4l2": InputClass("capture", GAP, CAPTURE, "hardware evidence required"),
    "dshow": InputClass("capture", GAP, CAPTURE, "Windows only; hardware evidence"),
    "screen": InputClass("capture", GAP, CAPTURE, "platform capture API; consent"),
}
_PLAYLIST_EXT = (".m3u", ".m3u8", ".pls", ".xspf", ".asx", ".wpl")
_HLS_DASH = {".m3u8": "HLS", ".mpd": "DASH"}


def classify_input(locator: str) -> InputClass:
    """Classify *locator*; never raises and never returns a silent pass."""
    text = (locator or "").strip()
    if not text:
        return InputClass("unknown", UNKNOWN, SEEKABLE, "empty locator")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    path = parts.path.lower()
    if scheme in ("http", "https"):
        for ext, label in _HLS_DASH.items():
            if path.endswith(ext):
                return InputClass("network", SUPPORTED, LIVE, f"{label} manifest")
        if path.endswith(_PLAYLIST_EXT):
            return InputClass(PLAYLIST, GAP, SEEKABLE, "remote playlist expansion")
        return _SCHEMES[scheme]
    if scheme in _SCHEMES:
        return _SCHEMES[scheme]
    if len(scheme) == 1 or not scheme or scheme == "file":
        if path.endswith(_PLAYLIST_EXT) or text.lower().endswith(_PLAYLIST_EXT):
            return InputClass(PLAYLIST, GAP, SEEKABLE, "local playlist expansion")
        if text.lower().endswith(".iso"):
            return InputClass("disc", GAP, DISC, "ISO image; unencrypted only")
        return InputClass("file", SUPPORTED, SEEKABLE, "local file")
    return InputClass("unknown", UNKNOWN, SEEKABLE, f"unclassified scheme {scheme!r}")


def parity_counts(locators) -> dict:
    """Count by status; UNKNOWN and GAP never count toward parity."""
    out = {SUPPORTED: 0, GAP: 0, EXCLUDED: 0, UNKNOWN: 0}
    for loc in locators:
        out[classify_input(loc).status] += 1
    return out
