"""Pure ordering for the receiver picker: pin favourites, then most-recently-used.

Discovered and manual targets are merged without duplicates. Pinned receivers
come first; within each group the most recently successful session sorts first.
Discovery order is preserved for equal keys, so a cold start keeps the LAN scan
order. No GTK and no I/O here.
"""
from __future__ import annotations

import math


def _stamp(value) -> float | None:
    """A usable last-used time, or None for bool, non-numeric and non-finite junk from settings."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        stamp = float(value)
    except (OverflowError, ValueError):
        return None
    return stamp if math.isfinite(stamp) else None


def ordered_names(
    discovered: list[str], manual: list[str], favourites: list[str],
    last_used: dict | None,
) -> list[str]:
    """Return unique target names: pinned first, then most recently used."""
    # Discovery rows and saved manual targets are untrusted text: keep real strings
    # only, and treat names that differ by surrounding whitespace as one receiver.
    seen: set[str] = set()
    names: list[str] = []
    for raw in list(discovered) + list(manual):
        if not isinstance(raw, str) or not raw.strip() or raw.strip() in seen:
            continue
        seen.add(raw.strip())
        names.append(raw)
    pinned = {f for f in favourites if isinstance(f, str)}
    recent = last_used or {}

    def key(name: str):
        used = _stamp(recent.get(name)) or 0.0
        return (0 if name in pinned else 1, -used)

    return sorted(names, key=key)


def record_use(last_used: dict | None, name: str, now: float, *, limit: int = 32) -> dict:
    """Return a bounded copy of *last_used* with *name* marked used at *now*."""
    updated = {
        key: stamp for key, value in (last_used or {}).items()
        if isinstance(key, str) and (stamp := _stamp(value)) is not None
    }
    if (stamp := _stamp(now)) is not None:
        updated[str(name)] = stamp
    if len(updated) > limit:
        oldest = sorted(updated, key=updated.__getitem__)[:len(updated) - limit]
        for key in oldest:
            updated.pop(key, None)
    return updated


def is_manual(name: str, manual: list[str]) -> bool:
    """True when *name* is a user-entered manual target, not a discovery."""
    return isinstance(name, str) and name in set(m for m in manual if isinstance(m, str))


CHOOSE_RECEIVER = "Choose a receiver…"


def select_index(names: list[str], device: str) -> int:
    """Index of *device* in *names*, adding a saved one (#239).

    With no receiver chosen, a placeholder row is added and selected: GTK's
    DropDown auto-selects item 0 of any non-empty list and cannot show "nothing
    selected", so without it the first real receiver looked chosen but was never
    saved, and picking it again fired no change.
    """
    if not device:
        names.insert(0, CHOOSE_RECEIVER)
        return 0
    if device not in names:
        names.insert(0, device)
    return names.index(device)
