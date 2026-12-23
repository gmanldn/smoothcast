"""Read-only snapshots of media playing on discovered LAN receivers."""
from __future__ import annotations

from concurrent.futures import Future, as_completed
import ipaddress
import playback_state
import math
import re
import time
from typing import Callable, cast

import castctl
import dlna
import task_runtime
from progress_model import ReceiverInfo


ACTIVE_STATES = frozenset({"PLAYING", "BUFFERING", "PAUSED"})
MAX_RECEIVERS = 32
TITLE_LIMIT = 160


def _safe_lan_host(value: object) -> str:
    host = str(value or "").strip()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return ""
    if (address.version != 4 or not address.is_private or address.is_loopback
            or address.is_unspecified or address.is_link_local or address.is_multicast
            or address.is_reserved):
        return ""
    return str(address)


def _safe_title(value: object, fallback: str) -> str:
    title = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    title = " ".join(title.split())[:TITLE_LIMIT]
    return title or fallback


def _number(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, parsed) if math.isfinite(parsed) else None


def _active_entry(protocol: str, receiver: str, host: str, info: object) -> dict | None:
    if not isinstance(info, dict):
        return None
    state = castctl.player_state(cast(ReceiverInfo, info))
    if state not in ACTIVE_STATES:
        return None
    return {
        "protocol": protocol,
        "receiver": _safe_title(receiver, "Unknown receiver"),
        "host": host,
        "title": _safe_title(info.get("title") or info.get("media_title") or playback_state.reported_title(info), "Media title unavailable"),
        "state": state,
        "position": _number(info.get("current_time")),
        "duration": _number(info.get("duration")),
    }


def snapshot(
    cast_devices: list[castctl.Device],
    dlna_renderers: list[dlna.Renderer],
    *,
    cast_status: Callable[..., ReceiverInfo | dict | None] = castctl.observe_discovered,
    dlna_status: Callable[[dlna.Renderer], ReceiverInfo | dict | None] | None = None,
) -> list[dict]:
    """Poll at most 32 discovered receivers with four concurrent read-only calls.

    Cast receivers are addressed by their discovered IP rather than a friendly
    name, which can be duplicated or changed. Missing IPs and duplicate
    discovered endpoints are ignored. Inactive, offline and unrecognized
    states are omitted instead of guessing that media is playing.
    """
    jobs: list[tuple[str, str, str, Callable[[], ReceiverInfo | dict | None]]] = []
    status_fn: Callable[[dlna.Renderer], ReceiverInfo | dict | None] = (
        dlna_status or (lambda renderer: dlna.info(renderer, include_volume=False)))
    seen: set[tuple[str, str]] = set()
    for device in cast_devices:
        host = _safe_lan_host(device.host)
        identity = ("Google Cast", host)
        if not host or identity in seen:
            continue
        seen.add(identity)
        def cast_job(target: str = host) -> ReceiverInfo | dict | None:
            return cast_status(target, timeout=10)

        jobs.append(("Google Cast", device.name, host, cast_job))
    for renderer in dlna_renderers:
        host = str(renderer.host or "").strip()
        identity = ("DLNA", host)
        if not host or identity in seen:
            continue
        seen.add(identity)
        def dlna_job(target: dlna.Renderer = renderer) -> ReceiverInfo | dict | None:
            return status_fn(target)

        jobs.append(("DLNA", renderer.name, host, dlna_job))

    results: list[dict] = []
    runtime = task_runtime.shared()
    scope = runtime.scope(deadline=120.0)
    futures: dict[Future, tuple[str, str, str]] = {}
    try:
        for protocol, name, host, job in jobs[:MAX_RECEIVERS]:
            def run_job(_scope: task_runtime.Scope,
                        task: Callable[[], ReceiverInfo | dict | None] = job) -> ReceiverInfo | dict | None:
                return task()

            future = runtime.submit("network", scope, run_job)
            if future is not None:
                futures[future] = (protocol, name, host)
        for future in as_completed(futures):
            protocol, name, host = futures[future]
            try:
                entry = _active_entry(protocol, name, host, future.result())
            except Exception:  # noqa: BLE001 - one unresponsive or malformed receiver does not hide others
                # One unresponsive or malformed receiver does not hide others.
                continue
            if entry is not None:
                results.append(entry)
    finally:
        scope.cancel()
        for future in futures:
            future.cancel()
    return sorted(results, key=lambda item: (item["receiver"].casefold(), item["protocol"]))


def portal_entries(entries: list[dict], local_host: str = "", updated: float | None = None) -> list[dict]:
    """Return privacy-trimmed dashboard rows without LAN addresses."""
    local_host = str(local_host or "").strip()
    # How old the receiver reading is, so viewers can advance a playing position.
    age_ms = (min(600_000, max(0, int((time.monotonic() - updated) * 1000)))
              if isinstance(updated, (int, float)) else None)
    rows = [
        {
            "protocol": str(item.get("protocol", "")),
            "receiver": str(item.get("receiver", "")),
            "title": str(item.get("title", "")),
            "state": str(item.get("state", "")),
            "position": item.get("position"),
            "duration": item.get("duration"),
            "is_local": bool(local_host and item.get("host") == local_host),
        }
        for item in entries[:MAX_RECEIVERS]
    ]
    if age_ms is not None:
        for row in rows:
            row["observed_age_ms"] = age_ms
    return rows
