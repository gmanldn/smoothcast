"""Group catalogue copies of one work and recommend a playable variant (#5155). Pure.

Copies group only on an explicit, equal (normalised title, year, edition); any
missing field keeps an item alone so distinct cuts, remakes and uncertain
metadata are never merged. ``recommend`` never substitutes an explicit choice.
"""
from __future__ import annotations


def _key(item):
    title = item.get("title")
    year, edition = item.get("year"), item.get("edition")
    if not isinstance(title, str) or not title.strip() or isinstance(year, bool) \
            or not isinstance(year, int) or not isinstance(edition, str) or not edition.strip():
        return None
    return (" ".join(title.lower().split()), year, edition.strip().lower())


def group(items) -> list[list[dict]]:
    """Groups of copies of the same established work and edition; order-stable."""
    groups: dict = {}
    out: list[list[dict]] = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        key = _key(item)
        if key is None:
            out.append([item])
        elif key in groups:
            groups[key].append(item)
        else:
            groups[key] = [item]
            out.append(groups[key])
    return out


def _height(item) -> int:
    h = item.get("height")
    return h if isinstance(h, int) and not isinstance(h, bool) and h > 0 else 0


def _playable(item, caps) -> bool:
    if item.get("available") is not True:
        return False
    codecs = caps.get("codecs")
    if codecs is not None and item.get("codec") not in codecs:
        return False
    if item.get("hdr") and not caps.get("hdr"):
        return False
    limit = caps.get("max_height")
    return not (isinstance(limit, int) and limit > 0 and _height(item) > limit)


def recommend(copies, lang=None, caps=None, explicit=None):
    """Best available, playable copy; an ``explicit`` id is returned untouched."""
    items = [i for i in copies or () if isinstance(i, dict)]
    if explicit is not None:
        return next((i for i in items if i.get("id") == explicit), None)
    caps = caps if isinstance(caps, dict) else {}
    ok = [i for i in items if _playable(i, caps)]
    if not ok:
        return None
    return min(ok, key=lambda i: (lang is not None and i.get("lang") != lang,
                                  -_height(i), str(i.get("id"))))
