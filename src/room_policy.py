"""Per-room guest capability policy: host-selectable presets (#2886).

GTK-free. A non-host portal session holds only the capabilities of the room's
preset; ``room:host`` is never grantable to guests. A missing, unreadable or
invalid file reads as the least-privilege default.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import store

SCHEMA = 1
FILE_NAME = "room_capability_policy.json"
DEFAULT_PRESET = "least_privilege"
HOST_ONLY = frozenset({"room:host"})

# Every capability a route may require, and whether a guest may ever hold it.
CAPABILITIES: dict[str, str] = {
    "media:read": "browse the library and stream media",
    "room:read": "see room state and the queue",
    "link:search": "search for media",
    "link:acquire": "acquire media from links",
    "room:write": "add to and change the queue",
    "uploads:create": "upload media",
    "uploads:manage": "manage uploads",
    "mesh:read": "read mesh peers and their libraries",
    "room:host": "receivers, settings, room access and deletion",
}

PRESETS: dict[str, frozenset[str]] = {
    "view_only": frozenset({"media:read", "room:read", "link:search"}),
    DEFAULT_PRESET: frozenset({"media:read", "room:read", "link:search",
                               "room:write", "uploads:create"}),
    "open": frozenset(CAPABILITIES) - HOST_ONLY,
}


class PolicyError(ValueError):
    """Raised for an unknown preset or capability, or malformed input."""


def validate(data: Any) -> dict[str, Any]:
    """Return a normalised ``{"preset": name}`` record or raise PolicyError."""
    if not isinstance(data, dict):
        raise PolicyError("room policy must be an object")
    preset = data.get("preset", DEFAULT_PRESET)
    if not isinstance(preset, str) or preset not in PRESETS:
        raise PolicyError(f"unknown preset: {preset!r}")
    return {"preset": preset}


def capabilities_for(preset: str = DEFAULT_PRESET) -> frozenset[str]:
    """Capabilities a guest holds under ``preset``; unknown names raise."""
    if not isinstance(preset, str) or preset not in PRESETS:
        raise PolicyError(f"unknown preset: {preset!r}")
    return PRESETS[preset]


def allows(preset: str, capability: str) -> bool:
    """Whether a guest under ``preset`` holds ``capability``; unknown capability raises."""
    if capability not in CAPABILITIES:
        raise PolicyError(f"unknown capability: {capability!r}")
    return capability in capabilities_for(preset)


def _store(path: Path | str) -> store.Store:
    return store.Store(path, schema=SCHEMA)


def load(path: Path | str) -> str:
    """Return the persisted preset; missing or invalid data is the default."""
    try:
        return validate(_store(path).read())["preset"]
    except PolicyError:
        return DEFAULT_PRESET


def save(path: Path | str, preset: str) -> bool:
    """Validate and persist ``preset``; raises PolicyError before any write."""
    record = validate({"preset": preset})
    return _store(path).write(record)
