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

# External counters are intentionally separate from owned media flows: a byte
# rate is not proof of a streaming provider, programme, or playback state.
COUNTER_MAX = (1 << 64) - 1
COUNTER_MIN_S = 0.25
COUNTER_TTL_S = 5.0


class AggregateCounterWindow:
    """One short-lived, explicitly authorised aggregate counter source.

    No socket, identity, history or payload. The permission owner must create
    a new instance after authorisation and close it on revocation or source
    replacement. The caller must not share it across devices or counter epochs.
    """

    def __init__(self, *, authorised: bool) -> None:
        self._lock = threading.Lock()
        self._closed = authorised is not True
        self._baseline: tuple[float, int] | None = None
        self._rate: float | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._baseline = None
            self._rate = None

    def sample(self, total_bytes: int, *, now: float) -> bool:
        """Accept a cumulative byte count on the local monotonic clock."""
        if (type(total_bytes) is not int or not 0 <= total_bytes <= COUNTER_MAX
                or type(now) not in (int, float) or not 0 <= now <= COUNTER_MAX):
            return False
        with self._lock:
            if self._closed:
                return False
            previous = self._baseline
            if previous is not None:
                elapsed = now - previous[0]
                if elapsed <= 0:
                    return False
                if total_bytes < previous[1] or elapsed >= COUNTER_TTL_S:
                    self._rate = None  # reset/wrap or a gap: no valid rate
                elif elapsed < COUNTER_MIN_S:
                    return False  # retain baseline; avoid oversampling
                else:
                    self._rate = (total_bytes - previous[1]) * 8 / elapsed
            self._baseline = (now, total_bytes)
            return True

    def snapshot(self, *, now: float) -> dict | None:
        """A fresh measured rate only; unknown is different from zero."""
        if type(now) not in (int, float) or not 0 <= now <= COUNTER_MAX:
            return None
        with self._lock:
            if (self._closed or self._baseline is None or self._rate is None
                    or not 0 <= now - self._baseline[0] < COUNTER_TTL_S):
                return None
            return {"bits_per_s": self._rate, "provenance": "aggregate_counter",
                    "playback_confirmed": False}


COUNTER_GRANT_TTL_S = 300.0
MAX_COUNTER_SOURCES = 32


class AggregateCounterRegistry:
    """Host-local grant owner for explicitly enrolled aggregate sources.

    The trusted caller verifies device-user and network-admin consent and
    authenticates the adapter before enrolment. The returned object is an
    in-process capability for that adapter, never a remote credential. A new
    enrolment rotates it and discards the old counter epoch. No I/O or storage.
    Call prune on the host's maintenance cadence to retire unused grants.
    """

    def __init__(self, clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._grants: dict[str, tuple[object, float, AggregateCounterWindow]] = {}
        self._closed = False

    @staticmethod
    def _valid_device(device: object) -> bool:
        return (isinstance(device, str) and 0 < len(device) <= 128
                and device.isprintable() and bool(device.strip()))

    def _retire(self, device: str) -> None:
        grant = self._grants.pop(device, None)
        if grant is not None:
            grant[2].close()

    def _live(self, device: str, now: float):
        grant = self._grants.get(device)
        if grant is not None and not 0 <= now - grant[1] < COUNTER_GRANT_TTL_S:
            self._retire(device)
            return None
        return grant

    def enrol(self, device: str, *, device_consent: bool, network_consent: bool) -> object | None:
        """Trusted host only: pass an opaque device identity, not an address."""
        if not self._valid_device(device):
            return None
        with self._lock:
            self._retire(device)
            if self._closed or device_consent is not True or network_consent is not True:
                return None
            now = self._clock()
            for existing in tuple(self._grants):
                self._live(existing, now)
            if not 0 <= now <= COUNTER_MAX or len(self._grants) >= MAX_COUNTER_SOURCES:
                return None
            capability = object()
            self._grants[device] = (capability, now, AggregateCounterWindow(authorised=True))
            return capability

    def sample(self, device: str, capability: object, total_bytes: int) -> bool:
        if not self._valid_device(device):
            return False
        with self._lock:
            now = self._clock()
            grant = self._live(device, now)
            return (grant is not None and grant[0] is capability
                    and grant[2].sample(total_bytes, now=now))

    def snapshot(self, device: str) -> dict | None:
        """Host-local read only; not a shared-room visibility decision."""
        if not self._valid_device(device):
            return None
        with self._lock:
            now = self._clock()
            grant = self._live(device, now)
            return None if grant is None else grant[2].snapshot(now=now)

    def revoke(self, device: str) -> None:
        if self._valid_device(device):
            with self._lock:
                self._retire(device)

    def prune(self) -> None:
        with self._lock:
            now = self._clock()
            for device in tuple(self._grants):
                self._live(device, now)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for device in tuple(self._grants):
                self._retire(device)
