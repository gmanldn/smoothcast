"""Measured facts about this computer's LAN link for the Mesh pane (#2093). GTK-free.

Everything here is read from the operating system's own counters: the interface
that carries the room address, its negotiated speed, traffic since the previous
sample, error and drop counters, Wi-Fi signal where Linux reports it, and how
many neighbours the kernel has recently spoken to. Nothing is probed, pinged or
scanned, and an unavailable reading is reported as ``None``, never guessed.
"""
from __future__ import annotations

import ipaddress
from pathlib import Path
import threading
import time
from typing import Callable

MIN_SAMPLE_GAP = 1.0
_WIRELESS = Path("/proc/net/wireless")
_ARP = Path("/proc/net/arp")


def _load_psutil():
    try:
        import psutil
    except ImportError:  # Source-only CI may run without app dependencies.
        return None
    return psutil


def _interface_for(psutil, address: str) -> tuple[str, str] | None:
    """(interface name, netmask) of the interface that owns ``address``."""
    try:
        table = psutil.net_if_addrs()
    except (OSError, RuntimeError):
        return None
    for name, rows in table.items():
        for row in rows:
            if getattr(row, "address", None) == address:
                return name, str(getattr(row, "netmask", "") or "")
    return None


def _wifi_signal(name: str, path: Path = _WIRELESS) -> dict | None:
    """Link quality (0-70 scale as a percentage) and level in dBm, Linux only."""
    try:
        lines = path.read_text("ascii", errors="replace").splitlines()[2:]
    except OSError:
        return None
    for line in lines:
        head, _, rest = line.partition(":")
        if head.strip() != name:
            continue
        parts = rest.split()
        try:
            quality = float(parts[1].rstrip("."))
            level = float(parts[2].rstrip("."))
        except (IndexError, ValueError):
            return None
        return {"quality_percent": max(0, min(100, round(quality / 70 * 100))),
                "level_dbm": round(level) if level < 0 else None}
    return None


def _neighbours(name: str, path: Path = _ARP) -> int | None:
    """Count of resolved entries in the kernel neighbour table for this interface."""
    try:
        lines = path.read_text("ascii", errors="replace").splitlines()[1:]
    except OSError:
        return None
    count = 0
    for line in lines:
        parts = line.split()
        # IP, HW type, flags, HW address, mask, device. Flags 0x0 is incomplete.
        if len(parts) >= 6 and parts[5] == name and parts[2] != "0x0":
            count += 1
    return count


def _kind(name: str, wifi: dict | None) -> str:
    lowered = name.lower()
    if wifi is not None or lowered.startswith(("wl", "wifi", "wi-fi", "ath", "ra")):
        return "wifi"
    if lowered.startswith(("en", "eth")) or "ethernet" in lowered:
        return "wired"
    return "unknown"


def describe(verdict_inputs: dict) -> str:
    """One plain-language line. Only states what the readings support."""
    if not verdict_inputs.get("up", True):
        return "The network link is down."
    notes = []
    wifi = verdict_inputs.get("wifi")
    if wifi and wifi.get("quality_percent") is not None:
        quality = wifi["quality_percent"]
        notes.append("Wi-Fi signal is strong" if quality >= 70 else
                     "Wi-Fi signal is fair" if quality >= 40 else
                     "Wi-Fi signal is weak; video may stutter")
    lost = verdict_inputs.get("errors_per_s")
    if isinstance(lost, (int, float)) and lost >= 1:
        notes.append("the link is reporting errors or dropped packets")
    speed = verdict_inputs.get("speed_mbps")
    if isinstance(speed, int) and 0 < speed < 100:
        notes.append(f"the link negotiated only {speed} Mb/s")
    if not notes:
        return "No problems reported by this computer's network link."
    text = "; ".join(notes) + "."
    return text[0].upper() + text[1:]


class Sampler:
    """Rate-limited reader. Concurrent pollers share one sample, not one each."""

    def __init__(self, *, psutil=None, clock: Callable[[], float] = time.monotonic,
                 wireless: Path = _WIRELESS, arp: Path = _ARP) -> None:
        self._psutil = psutil if psutil is not None else _load_psutil()
        self._clock = clock
        self._wireless, self._arp = wireless, arp
        self._lock = threading.Lock()
        self._previous: tuple[str, float, object] | None = None
        self._cached: tuple[str, float, dict] | None = None

    def sample(self, address: str) -> dict:
        with self._lock:
            now = self._clock()
            cached = self._cached
            if cached is not None and cached[0] == address and now - cached[1] < MIN_SAMPLE_GAP:
                return dict(cached[2])
            result = self._read(address, now)
            self._cached = (address, now, result)
            return dict(result)

    def _read(self, address: str, now: float) -> dict:
        result: dict = {"available": False, "address": address, "interface": None,
                        "network": None, "kind": "unknown", "up": None, "speed_mbps": None,
                        "rx_bps": None, "tx_bps": None, "errors_per_s": None,
                        "wifi": None, "neighbours": None}
        psutil = self._psutil
        found = _interface_for(psutil, address) if psutil is not None else None
        if found is None:
            result["summary"] = "This computer did not report details for its network link."
            return result
        name, netmask = found
        result.update(available=True, interface=name)
        try:
            result["network"] = str(ipaddress.IPv4Network(f"{address}/{netmask}", strict=False))
        except ValueError:
            pass
        try:
            stats = psutil.net_if_stats().get(name)
        except (OSError, RuntimeError):
            stats = None
        if stats is not None:
            result["up"] = bool(stats.isup)
            speed = int(getattr(stats, "speed", 0) or 0)
            result["speed_mbps"] = speed if speed > 0 else None
        wifi = _wifi_signal(name, self._wireless)
        result["wifi"] = wifi
        result["kind"] = _kind(name, wifi)
        result["neighbours"] = _neighbours(name, self._arp)
        try:
            counters = psutil.net_io_counters(pernic=True).get(name)
        except (OSError, RuntimeError):
            counters = None
        previous = self._previous
        if counters is not None:
            if previous is not None and previous[0] == name and now - previous[1] >= 0.2:
                span, old = now - previous[1], previous[2]
                rx = counters.bytes_recv - old.bytes_recv
                tx = counters.bytes_sent - old.bytes_sent
                bad = sum(getattr(counters, field, 0) - getattr(old, field, 0)
                          for field in ("errin", "errout", "dropin", "dropout"))
                if rx >= 0 and tx >= 0:  # Counters reset when an interface restarts.
                    result["rx_bps"] = int(rx * 8 / span)
                    result["tx_bps"] = int(tx * 8 / span)
                if bad >= 0:
                    result["errors_per_s"] = round(bad / span, 2)
            self._previous = (name, now, counters)
        result["summary"] = describe(result)
        return result
