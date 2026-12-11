"""Canonical, privacy-safe identity keys for public media; a leaf with no project imports."""
from __future__ import annotations

import json
import re


def identity_key(youtube_id=None, query=None):
    if isinstance(youtube_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
        return "youtube:" + youtube_id
    if not isinstance(query, tuple) or len(query) != 4:
        return None
    kind, name, a, b = query
    if (kind not in ("film", "episode") or not isinstance(name, str)
            or not 1 <= len(name) <= 200 or any(c in "/\\:@" or not c.isprintable() for c in name)
            or type(a) is not int or type(b) is not int):
        return None
    if kind == "film" and not (1920 <= a <= 2049 and b == 0):
        return None
    if kind == "episode" and not (0 <= a <= 99 and 1 <= b <= 999):
        return None
    return json.dumps((kind, " ".join(name.casefold().split()), a, b), ensure_ascii=True)


def programme_key(query):
    if (isinstance(query, tuple) and len(query) == 4 and query[0] == "programme"
            and isinstance(query[1], str) and 1 <= len(query[1]) <= 200
            and all(ch.isprintable() and ch not in "/\\:@" for ch in query[1])
            and query[2:] == (0, 0)):
        return json.dumps(("programme", " ".join(query[1].casefold().split()), 0, 0),
                          ensure_ascii=True)
    return None
