"""The house library as a tree a TV app can browse: views, films, series, seasons, episodes, music.

Built from the library index (never from request paths) and rebuilt only when the index changes.
Item ids are 32 hex digits derived from the content key, so they survive a rename or a move.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Item:
    id: str                                     # 32 lower-case hex digits
    kind: str                                   # Jellyfin type: Movie, Series, Season, Episode, ...
    name: str
    key: str = ""                               # content key of the file; "" for a folder-like item
    parent: str = ""                            # id of the season, series, album or view above
    row: dict | None = None                     # the index entry, for items that are one file

    @property
    def saved_as(self) -> str:
        """What this item's watched state is stored under: the content key, so it survives a move
        and an import can write it; the id for a series or season, which has no file."""
        return self.key or self.id


def item_id(kind: str, key: str) -> str:
    return hashlib.sha256(f"tv-apps\0{kind}\0{key}".encode("utf-8", "surrogatepass")).hexdigest()[:32]


def clean_id(value: object) -> str:
    return str(value or "").replace("-", "").lower()


class Library:
    def __init__(self, indexer: Callable[[], Any]) -> None:
        """``indexer()`` is the live ``LibraryIndexer`` or None while the house has no folders."""
        self._indexer = indexer

    def item(self, value: object) -> Item | None:
        raise NotImplementedError

    def path(self, item: Item) -> Path | None:
        """The file to serve, re-checked against the index on every call; None when it is gone."""
        raise NotImplementedError

    def facts(self, item: Item) -> dict:
        """Probe facts (container, duration, streams) for a file item; {} when unknown."""
        raise NotImplementedError
