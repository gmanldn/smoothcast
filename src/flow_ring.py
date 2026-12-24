"""Bounded flow ring: what the network did, in words a viewer can act on (#8096).

Pure and GTK-free. Producers (the media server, Cast control, mesh fetches) call
:meth:`FlowRing.record` with *metadata only*: which peer, how many bytes, when.
No payload is ever stored. The ring holds at most ``maxlen`` samples, so memory is
fixed however long playback runs, and :meth:`FlowRing.summary` turns the recent
window into per-flow throughput, stall gaps and one plain-language cause.

This is the in-app tier of a "Wireshark ring buffer": it sees exactly the flows
SmoothCast terminates, needs no capture privilege and works the same on Linux,
macOS and Windows.
"""
from __future__ import annotations

from collections import deque
import math
import threading

MAXLEN = 2048
WINDOW_S = 30.0
STALL_GAP_S = 2.0          # no bytes for this long while a flow is open = a stall
KINDS = ("media", "control", "discovery", "mesh")
EVENTS = ("open", "data", "close", "reset", "timeout")


def _number(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class FlowRing:
    def __init__(self, maxlen: int = MAXLEN) -> None:
        self._lock = threading.Lock()
        self._samples: deque[tuple[float, str, str, str, int]] = deque(maxlen=max(16, int(maxlen)))

    def record(self, peer: str, kind: str, event: str, nbytes: int = 0, *, now: float) -> bool:
        """Append one sample; refuse anything malformed instead of storing it."""
        at, size = _number(now), _number(nbytes)
        if (at is None or size is None or size < 0 or kind not in KINDS or event not in EVENTS
                or not isinstance(peer, str) or not peer or len(peer) > 128):
            return False
        with self._lock:
            self._samples.append((at, peer, kind, event, int(size)))
        return True

    def clear(self) -> None:
        with self._lock:
            self._samples.clear()

    def aggregate_summary(self, now: float) -> dict:
        """Identifier-free, coarse diagnostics; never export individual flow samples."""
        with self._lock:
            recent = tuple(self._samples)
            at_capacity = len(recent) == self._samples.maxlen
        counts = {kind: dict.fromkeys(EVENTS, 0) for kind in KINDS}
        totals = dict.fromkeys(KINDS, 0)
        for at, _, kind, event, size in recent:
            if now - WINDOW_S <= at <= now:
                counts[kind][event] += 1
                if event == "data":
                    totals[kind] += size
        return {"schema": 1, "coverage": "smoothcast_owned_flows", "window_s": WINDOW_S,
                "sample_count": sum(sum(row.values()) for row in counts.values()),
                "at_capacity": at_capacity, "event_counts": counts,
                "data_64kib_blocks": {kind: min(size // 65536, 2**32 - 1)
                                     for kind, size in totals.items()}}

    def summary(self, now: float, window: float = WINDOW_S) -> dict:
        """Per-flow throughput, stalls and one plain cause for the last ``window`` seconds."""
        horizon = now - window
        with self._lock:
            recent = [s for s in self._samples if horizon <= s[0] <= now]
        flows: dict[tuple[str, str], dict] = {}
        for at, peer, kind, event, size in recent:
            flow = flows.setdefault((peer, kind), {"peer": peer, "kind": kind, "bytes": 0, "stalls": 0,
                                                   "longest_stall": 0.0, "resets": 0, "timeouts": 0,
                                                   "open": False, "_last": None})
            if event == "open":
                flow["open"], flow["_last"] = True, at
            elif event == "close":
                flow["open"], flow["_last"] = False, None
            elif event == "reset":
                flow["resets"] += 1
                flow["open"], flow["_last"] = False, None
            elif event == "timeout":
                flow["timeouts"] += 1
            else:
                last = flow["_last"]
                if last is not None and at - last >= STALL_GAP_S:
                    flow["stalls"] += 1
                    flow["longest_stall"] = max(flow["longest_stall"], at - last)
                flow["bytes"] += size
                flow["_last"], flow["open"] = at, True
        rows = []
        for flow in flows.values():
            last = flow.pop("_last")
            if flow["open"] and last is not None and now - last >= STALL_GAP_S:   # stalled right now
                flow["stalls"] += 1
                flow["longest_stall"] = max(flow["longest_stall"], now - last)
                flow["stalled_now"] = True
            else:
                flow["stalled_now"] = False
            flow["bytes_per_s"] = round(flow["bytes"] / window, 1) if window > 0 else 0.0
            flow["longest_stall"] = round(flow["longest_stall"], 1)
            rows.append(flow)
        rows.sort(key=lambda f: (f["kind"], f["peer"]))
        return {"window_s": window, "samples": len(recent), "flows": rows, "cause": explain(rows)}


def explain(rows: list[dict]) -> str:
    """One sentence a viewer can act on; says "unknown" rather than guessing."""
    if not rows:
        return "No network activity recorded yet."
    media = [f for f in rows if f["kind"] == "media"]
    if any(f["resets"] for f in media):
        return "The TV closed the video connection. Try again; if it repeats, restart the TV's cast app."
    if any(f["stalled_now"] for f in media):
        return "The TV stopped reading the video. This is usually Wi-Fi or the TV itself, not the file."
    if any(f["stalls"] for f in media):
        return "The video connection paused briefly. A weak Wi-Fi signal is the most likely cause."
    if any(f["timeouts"] for f in rows if f["kind"] == "control"):
        return "The TV is slow to answer commands. Check that it is on and on the same network."
    if any(f["resets"] or f["timeouts"] for f in rows):
        return "A device on the network dropped a connection. Playback itself looks healthy."
    return "Network looks healthy."

# Re-exported: counters live in flow_counters to keep this module small.
from flow_counters import (
    COUNTER_GRANT_TTL_S as COUNTER_GRANT_TTL_S,
    COUNTER_MAX as COUNTER_MAX,
    COUNTER_MIN_S as COUNTER_MIN_S,
    COUNTER_TTL_S as COUNTER_TTL_S,
    MAX_COUNTER_SOURCES as MAX_COUNTER_SOURCES,
    AggregateCounterRegistry as AggregateCounterRegistry,
    AggregateCounterWindow as AggregateCounterWindow,
)
