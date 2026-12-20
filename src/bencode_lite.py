"""Bounded bencode reader shared by torrent inspection and tracker scrapes."""
from __future__ import annotations

import re


class Bencode:
    """Bounded parser retaining the exact bytes of the top-level info value."""
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.nodes = 0
        self.info: bytes | None = None

    def read(self, depth=0):
        self.nodes += 1
        if depth > 24 or self.nodes > 40000 or self.pos >= len(self.data):
            raise ValueError("metadata bounds")
        start = self.pos
        kind = self.data[self.pos:self.pos + 1]
        self.pos += 1
        if kind == b"i":
            end = self.data.index(b"e", self.pos)
            raw = self.data[self.pos:end]
            if len(raw) > 20 or not re.fullmatch(rb"0|-?[1-9][0-9]*", raw):
                raise ValueError("integer")
            self.pos = end + 1
            return int(raw)
        if kind in {b"l", b"d"}:
            items = [] if kind == b"l" else {}
            while self.data[self.pos:self.pos + 1] != b"e":
                if kind == b"l":
                    items.append(self.read(depth + 1))
                else:
                    key = self.read(depth + 1)
                    if not isinstance(key, bytes) or key in items:
                        raise ValueError("dictionary")
                    value_start = self.pos
                    items[key] = self.read(depth + 1)
                    if depth == 0 and key == b"info":
                        self.info = self.data[value_start:self.pos]
            self.pos += 1
            return items
        end = self.data.index(b":", start)
        raw = self.data[start:end]
        if len(raw) > 8 or not re.fullmatch(rb"0|[1-9][0-9]*", raw):
            raise ValueError("string length")
        length = int(raw)
        self.pos = end + 1 + length
        if self.pos > len(self.data):
            raise ValueError("truncated string")
        return self.data[end + 1:self.pos]

