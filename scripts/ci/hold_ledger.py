"""Durable record of deterministic integration refusals (#8387).

A PR the coordinator refuses for a reason only its author can fix (a removed test, an unregistered
browser suite) used to be retried on every sweep, forever, and the queue report said only "outcome
not established". The ledger remembers, per PR head, the real reason and how many times it was
seen. Retries then back off exponentially, the owner is told once the count reaches THRESHOLD, and
``queue_health`` prints the reason. A new head starts a fresh entry, so a push always retries.
Pure functions over a JSON file; only the serial coordinator writes it.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

HOLDS_NAME = "sc-integration-holds.json"
THRESHOLD = 3          # identical refusals before the owner is notified and backoff begins
BACKOFF_BASE = 300     # seconds; doubles per refusal past THRESHOLD
BACKOFF_CAP = 6 * 3600  # a develop change may fix a hold, so never stop retrying entirely
MAX_ENTRIES = 256
_SHA = re.compile(r"[0-9a-f]{40}")


def load(path: Path | None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def store(data: dict, path: Path | None) -> None:
    if path is None:
        return
    data = dict(sorted(data.items(), key=lambda kv: kv[1].get("last", 0))[-MAX_ENTRIES:])
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def record(path: Path | None, number: int, head: str, reason: str, now: float) -> dict | None:
    """Count one refusal of (*number*, *head*) for *reason*; returns the stored entry."""
    if path is None or not _SHA.fullmatch(head) or type(number) is not int or number < 1:
        return None
    reason = " ".join(str(reason).split())[:400]
    data = load(path)
    old = data.get(str(number))
    same = isinstance(old, dict) and old.get("head") == head and old.get("reason") == reason
    entry = {"head": head, "reason": reason, "count": (old.get("count", 0) + 1) if same else 1,
             "since": old.get("since", now) if same else now, "last": now,
             "notified": bool(same and old.get("notified"))}
    data[str(number)] = entry
    store(data, path)
    return entry


def mark_notified(path: Path | None, number: int, head: str) -> None:
    data = load(path)
    entry = data.get(str(number))
    if isinstance(entry, dict) and entry.get("head") == head:
        entry["notified"] = True
        store(data, path)


def delay(entry: dict) -> float:
    """Seconds to wait after the last refusal before the next attempt."""
    extra = int(entry.get("count", 0)) - THRESHOLD
    return 0.0 if extra < 0 else min(BACKOFF_BASE * 2 ** min(extra, 20), BACKOFF_CAP)


def suppressed(path: Path | None, number: int, head: str, now: float) -> dict | None:
    """The entry while PR *number* at *head* is still inside its backoff window, else None."""
    entry = load(path).get(str(number))
    if (not isinstance(entry, dict) or entry.get("head") != head
            or not isinstance(entry.get("last"), (int, float))
            or now - entry["last"] >= delay(entry)):
        return None
    return entry


def needs_owner(entry: dict | None) -> bool:
    return bool(entry) and entry.get("count", 0) >= THRESHOLD and not entry.get("notified")


def owner_comment(number: int, entry: dict) -> str:
    return (f"Integration cannot admit this PR at source head `{entry['head']}`: {entry['reason']}.\n\n"
            f"The coordinator has refused the same head {entry['count']} times. This is a fix only the "
            "author can make; retries now back off and a new push is retried at once.")


def describe(entry: dict, now: float) -> str:
    """One line for the queue report."""
    mins = max(0, int((now - entry.get("since", now)) // 60))
    state = "needs owner fix" if entry.get("count", 0) >= THRESHOLD else "held"
    return f"{state} x{entry.get('count', 0)} for {mins} min: {entry.get('reason', '')}"
