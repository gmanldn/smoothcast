"""Bounded per-film settings maps where the newest write is always the last entry (#5984)."""
from __future__ import annotations

from collections.abc import MutableMapping

MAX_ENTRIES = 512


def remember(cfg: MutableMapping, config_key: str, path: object, value: object,
             *, limit: int = MAX_ENTRIES) -> None:
    """Store *value* for *path*, moving it to the newest slot and evicting the oldest past *limit*."""
    current = cfg.get(config_key)
    table = dict(current) if isinstance(current, dict) else {}
    key = str(path)
    table.pop(key, None)
    while len(table) >= max(1, limit):
        table.pop(next(iter(table)))
    table[key] = value
    cfg[config_key] = table
