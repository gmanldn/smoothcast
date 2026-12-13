"""Leaf text helpers shared by the Smart Share ledger and its transfer operations (no cycle)."""
from __future__ import annotations

import hashlib

MAX_NAME = 255
MAX_PERSON = 48


def entry_id(upload_id: str) -> str:
    """Opaque public id; the upload handle itself is a bearer-style secret."""
    return hashlib.sha256(f"share:{upload_id}".encode("utf-8")).hexdigest()[:20]


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ord(ch) >= 32)[:limit].strip()
