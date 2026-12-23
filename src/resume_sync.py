"""``resume.delta`` peer message for :class:`person_resume.ResumeStore` (#5764). Pure and bounded.

One message carries changed rows plus the forgotten-resident tombstones, so a deletion
reaches peers together with the rows it supersedes and cannot be undone by a stale peer.
"""
from __future__ import annotations

from person_resume import ResumeStore

TYPE = "resume.delta"
MAX_MESSAGE_ROWS = 500
MAX_MESSAGE_TOMBSTONES = 500


def build_message(store: ResumeStore, since: float = 0.0) -> dict:
    """Newest ``MAX_MESSAGE_ROWS`` rows changed after ``since`` and the newest tombstones."""
    rows = sorted(store.delta(since), key=lambda r: r["updated_at"], reverse=True)[:MAX_MESSAGE_ROWS]
    newest = sorted(store.forgotten.items(), key=lambda kv: kv[1], reverse=True)[:MAX_MESSAGE_TOMBSTONES]
    return {"type": TYPE, "records": rows, "forgotten": dict(newest)}


def apply_message(store: ResumeStore, message: object) -> int:
    """Merge a peer message (tombstones first); returns changes. Malformed input changes nothing."""
    if not isinstance(message, dict) or message.get("type") != TYPE:
        return 0
    tombs, rows = message.get("forgotten"), message.get("records")
    changed = 0
    if isinstance(tombs, dict):
        changed += store.apply_tombstones(dict(list(tombs.items())[:MAX_MESSAGE_TOMBSTONES]))
    if isinstance(rows, list):
        changed += store.apply([r for r in rows[:MAX_MESSAGE_ROWS] if isinstance(r, dict)])
    return changed
