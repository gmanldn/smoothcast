"""``GET /api/flows``: the host's bounded, metadata-only view of recent media flows (#8096).

Peers are LAN addresses, so the route is host-only (capability ``room:host``). Nothing
here stores or returns file names, titles or paths; the ring holds timings and byte counts.
"""
from __future__ import annotations

import time

import flow_ring
import media_activity

PATH = "/api/flows"


def document(ring: flow_ring.FlowRing, now: float) -> dict:
    return ring.summary(now)


def get(handler, path: str) -> bool:
    if path != PATH:
        return False
    handler._send(200, document(media_activity.shared.flows, time.monotonic()))
    return True
