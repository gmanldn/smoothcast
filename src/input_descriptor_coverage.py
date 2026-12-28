"""Descriptor coverage report for the VLC input-adapter matrix (Refs #8199).

Pure and offline: states which matrix schemes have a policy descriptor and
which remain explicit gaps. A descriptor is not playback; a scheme with no
descriptor is recorded as unresolved, never counted as parity.
"""
from __future__ import annotations

from input_adapter_matrix import _SCHEMES, GAP, SUPPORTED

_DESCRIPTOR = {
    "rtsp": "input_live_descriptor",
    "rtp": "input_live_descriptor",
    "udp": "input_live_descriptor",
    "smb": "input_network_share_descriptor",
    "nfs": "input_network_share_descriptor",
    "dvd": "input_disc_navigation_descriptor",
    "bluray": "input_disc_navigation_descriptor",
    "dvdsimple": "input_disc_navigation_descriptor",
    "cdda": "input_disc_navigation_descriptor",
    "vcd": "input_disc_navigation_descriptor",
    "v4l2": "input_capture_descriptor",
    "dshow": "input_capture_descriptor",
    "screen": "input_capture_descriptor",
}

SIMULATED, HARDWARE, NONE = "simulated", "hardware", "none"
# Evidence kind per scheme. Descriptors are pure/offline, so every described
# scheme is at best simulated; "hardware" needs a recorded real-device run.
_EVIDENCE = {s: SIMULATED for s in _DESCRIPTOR}


def evidence_kind(scheme: str) -> str:
    return _EVIDENCE.get(scheme, NONE)


def parity_claimed(scheme: str) -> bool:
    """Parity may be claimed only with hardware evidence (#8199 rule)."""
    return evidence_kind(scheme) == HARDWARE


def coverage_report() -> dict:
    """Return {'described': {scheme: module}, 'undescribed': [scheme, ...]}.

    Only GAP schemes need a descriptor; SUPPORTED ones already play.
    """
    gaps = sorted(s for s, c in _SCHEMES.items() if c.status == GAP)
    described = {s: _DESCRIPTOR[s] for s in gaps if s in _DESCRIPTOR}
    undescribed = [s for s in gaps if s not in _DESCRIPTOR]
    return {"described": described, "undescribed": undescribed,
            "supported": sorted(s for s, c in _SCHEMES.items() if c.status == SUPPORTED),
            "evidence": {s: evidence_kind(s) for s in sorted(_SCHEMES)}}
