"""Dialogue compressor preset workflow (#6225): save/load, previous/next, A/B, copy/paste. Pure model.

A *book* is a plain JSON-able dict: ``{"version": 1, "user": {name: settings}, "active": key,
"ab": {"a": settings|None, "b": settings|None}}``. Every function returns a new book and every
settings value passes through ``dialogue_compressor.clamp``, so a hand-edited or corrupt file can
never inject an out-of-range value. ``load_book`` and ``save_book`` are the only I/O.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

import dialogue_compressor as dc

VERSION = 1
MAX_USER = 32
MAX_NAME = 40
MAX_CLIP_BYTES = 2048
CLIP_TAG = "smoothcast-dialogue-compressor"


def empty_book() -> dict:
    return {"version": VERSION, "user": {}, "active": "broadcast", "ab": {"a": None, "b": None}}


def clean_name(name) -> str:
    """Printable single-line name, trimmed and bounded; empty if unusable."""
    text = "".join(ch for ch in str(name or "") if ch.isprintable()).strip()
    return text[:MAX_NAME].strip()


def keys(book) -> list[str]:
    """Navigation order: built-in presets first, then user presets alphabetically."""
    return list(dc.PRESETS) + sorted(book.get("user", {}), key=str.casefold)


def settings_of(book, key) -> dict | None:
    if key in dc.PRESETS:
        return dc.settings_for(key)
    user = book.get("user", {})
    return dc.clamp(user[key]) if key in user else None


def save_preset(book, name, settings) -> dict:
    """Store ``settings`` as a user preset; built-in names are reserved, the count is bounded."""
    label = clean_name(name)
    if not label:
        raise ValueError("preset name is empty")
    if label.casefold() in {k.casefold() for k in dc.PRESETS}:
        raise ValueError("preset name is reserved")
    user = dict(book.get("user", {}))
    existing = next((k for k in user if k.casefold() == label.casefold()), None)
    if existing is None and len(user) >= MAX_USER:
        raise ValueError("preset limit reached")
    user[existing or label] = dc.clamp(settings)
    return {**book, "user": user, "active": existing or label}


def delete_preset(book, name) -> dict:
    user = {k: v for k, v in book.get("user", {}).items() if k != name}
    active = book.get("active")
    return {**book, "user": user, "active": active if active in dc.PRESETS or active in user
            else "broadcast"}


def step(book, direction: int) -> dict:
    """Move the active preset to the previous (-1) or next (+1) one, wrapping."""
    order = keys(book)
    try:
        index = order.index(book.get("active"))
    except ValueError:
        index = 0 if direction >= 0 else -1
        return {**book, "active": order[index]}
    return {**book, "active": order[(index + (1 if direction >= 0 else -1)) % len(order)]}


def store_ab(book, slot, settings) -> dict:
    if slot not in ("a", "b"):
        raise ValueError("slot must be 'a' or 'b'")
    return {**book, "ab": {**book.get("ab", {}), slot: dc.clamp(settings)}}


def compare(book, slot):
    """Settings held in A/B slot, or None when empty (the UI must show that honestly)."""
    held = book.get("ab", {}).get(slot)
    return dc.clamp(held) if isinstance(held, dict) else None


def export_text(settings) -> str:
    return json.dumps({"format": CLIP_TAG, "version": VERSION, "settings": dc.clamp(settings)},
                      sort_keys=True)


def import_text(text) -> dict:
    """Parse clipboard text; raises ValueError for anything that is not our own payload."""
    if not isinstance(text, str) or len(text.encode("utf-8", "ignore")) > MAX_CLIP_BYTES:
        raise ValueError("clipboard text is not a compressor preset")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError("clipboard text is not a compressor preset") from exc
    if not isinstance(data, dict) or data.get("format") != CLIP_TAG \
            or not isinstance(data.get("settings"), dict):
        raise ValueError("clipboard text is not a compressor preset")
    return dc.clamp(data["settings"])


def sanitize_book(raw) -> dict:
    """Rebuild a trusted book from untrusted JSON; unknown fields are dropped."""
    book = empty_book()
    if not isinstance(raw, dict):
        return book
    for name, values in (raw.get("user") or {}).items() if isinstance(raw.get("user"), dict) else ():
        try:
            book = save_preset(book, name, values) if isinstance(values, dict) else book
        except ValueError:
            continue
    ab = raw.get("ab") if isinstance(raw.get("ab"), dict) else {}
    for slot in ("a", "b"):
        if isinstance(ab.get(slot), dict):
            book = store_ab(book, slot, ab[slot])
    active = raw.get("active")
    book["active"] = active if active in keys(book) else "broadcast"
    return book


def load_book(path) -> dict:
    """Read the book; a missing, unreadable or corrupt file yields an empty book."""
    try:
        return sanitize_book(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return empty_book()


def save_book(path, book) -> None:
    """Atomic write (temp file in the same directory, then replace)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(sanitize_book(book), handle, indent=1, sort_keys=True)
        os.replace(tmp, target)
    except BaseException:  # noqa: BLE001 - remove the temp file, then re-raise
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
