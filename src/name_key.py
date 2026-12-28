"""Comparison key for user-visible names that must be unique (rooms, residents, presets).

Two names that look the same to a person must collide: composed vs decomposed
accents (macOS vs Linux input), case differences beyond ASCII (``Straße`` vs
``STRASSE``), zero-width and other invisible format characters, and runs of
whitespace. The stored name is never changed; only the comparison key is folded.
"""
from __future__ import annotations

import unicodedata


def name_key(name: object) -> str:
    text = unicodedata.normalize("NFC", str(name or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(text.casefold().split())
