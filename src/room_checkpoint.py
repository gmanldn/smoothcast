"""Private, conservative persistence for a shared room's queue only."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
import json
import math
import os
from pathlib import Path
import stat
import re
from typing import Iterable, Mapping

import cache_privacy
import native_youtube


SCHEMA_VERSION = 1
MAX_ITEMS = 1000
MAX_PATH_CHARS = 4096
MAX_TITLE_CHARS = 512
MAX_CHECKPOINT_BYTES = 20 * 1024 * 1024
MAX_RESUME_SECONDS = 7 * 86400


@dataclass(frozen=True)
class LoadResult:
    items: tuple[str, ...] = ()
    unavailable: int = 0
    error: str | None = None
    display_names: tuple[tuple[str, str], ...] = ()
    resume: tuple[str, float, float] | None = None  # (item, position seconds, saved-at epoch)
    journaled: bool = False  # written while the queue journal held every edit (#9374)
    payload: dict | None = None  # as read, with ``items`` from the journal when that was used


def queue_display_names(items: Iterable[str], names: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Keep bounded public labels only for the queue, not guest/session state."""
    result = {}
    for item in items:
        name = names.get(item)
        if (isinstance(name, str) and name.strip() and len(name) <= MAX_TITLE_CHARS
                and all(char.isprintable() for char in name)):
            result[item] = name.strip()
    return tuple(result.items())


def resume_record(item: object, position: object, saved_at: object, items=()) -> dict | None:
    """A bounded one-shot resume marker for a queued item, or None when any field is unsafe."""
    if (not isinstance(item, str) or item not in items
            or not isinstance(position, (int, float)) or not isinstance(saved_at, (int, float))
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in (position, saved_at))
            or not 0 <= position <= MAX_RESUME_SECONDS or saved_at <= 0):
        return None
    return {"item": item, "position": float(position), "saved_at": float(saved_at)}


def write_checkpoint(path: Path, items: Iterable[str], *,
                     display_names: Mapping[str, str] | None = None,
                     resume: Mapping | None = None, journaled: bool = False) -> None:
    """Atomically save queue order without session or participant credentials."""
    values = list(islice(items, MAX_ITEMS + 1))
    if len(values) > MAX_ITEMS:
        raise ValueError(f"Room queue exceeds the {MAX_ITEMS} item checkpoint limit")
    if any(not isinstance(item, str) or not item or len(item) > MAX_PATH_CHARS
           or "\x00" in item or (native_youtube.video_id(item) is None and not Path(item).is_absolute())
           for item in values):
        raise ValueError("Room queue checkpoint accepts absolute local file paths or canonical YouTube items only")
    payload = {"schema_version": SCHEMA_VERSION, "items": values}
    if journaled:
        payload["journaled"] = True
    names = queue_display_names(values, display_names or {})
    if names:
        payload["display_names"] = dict(names)
    if resume:
        marker = resume_record(resume.get("item"), resume.get("position"), resume.get("saved_at"), values)
        if marker:
            payload["resume"] = marker
    # Match the private writer's JSON encoding (store.Store pretty-prints with
    # sorted keys) before replacing the last readable checkpoint: escaped Unicode
    # and indentation may be much larger than the paths, and load_checkpoint
    # rejects any file above the limit.
    if len(json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")) > MAX_CHECKPOINT_BYTES:
        raise ValueError("Checkpoint is larger than the supported limit")
    cache_privacy.write_private_json_atomic(path, payload)


def set_journaled(path: Path, payload: Mapping, journaled: bool) -> None:
    """Rewrite a loaded checkpoint's journal mark, keeping every saved item (even unmounted ones)."""
    marked = {key: value for key, value in payload.items() if key != "journaled"}
    if journaled:
        marked["journaled"] = True
    cache_privacy.write_private_json_atomic(path, marked)


def load_checkpoint(path: Path, journal=None) -> LoadResult:
    """Read a private checkpoint and retain only currently readable files.

    ``journal()`` returns the journal's queue, which supersedes the items of a checkpoint
    that was written with that journal (never one written by the window or an older build).
    """
    if not path.exists():
        return LoadResult()
    try:
        cache_privacy.ensure_private_directory(path.parent)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                return LoadResult(error="Checkpoint is not a regular file")
            if os.name != "nt":
                if metadata.st_uid != os.getuid():
                    return LoadResult(error="Checkpoint belongs to another user")
                if stat.S_IMODE(metadata.st_mode) != 0o600:
                    os.fchmod(descriptor, 0o600)
            if metadata.st_size > MAX_CHECKPOINT_BYTES:
                return LoadResult(error="Checkpoint is larger than the supported limit")
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                content = stream.read(MAX_CHECKPOINT_BYTES + 1)
            if len(content) > MAX_CHECKPOINT_BYTES:
                return LoadResult(error="Checkpoint is larger than the supported limit")
            payload = json.loads(content.decode("utf-8"))
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except FileNotFoundError:
        return LoadResult()
    except (OSError, ValueError, RecursionError):
        return LoadResult(error="Checkpoint could not be read")

    if (not isinstance(payload, dict)
            or type(payload.get("schema_version")) is not int
            or payload.get("schema_version") != SCHEMA_VERSION):
        return LoadResult(error="Checkpoint version is unsupported")
    values = payload.get("items")
    journaled = payload.get("journaled") is True
    recorded = journal() if journal is not None and journaled else None
    if recorded is not None:
        values = recorded
        payload = {**payload, "items": recorded}
    if not isinstance(values, list) or (recorded is None and len(values) > MAX_ITEMS):
        return LoadResult(error="Checkpoint queue is invalid")

    restored: list[str] = []
    restored_names: dict[str, str] = {}
    seen: set[str] = set()
    names = payload.get("display_names", {})
    if not isinstance(names, dict):
        names = {}
    unavailable = 0
    for value in values:
        if native_youtube.video_id(value) is not None:
            if value not in seen:
                seen.add(value)
                restored.append(value)
                if value in names:
                    restored_names[value] = names[value]
            continue
        if (not isinstance(value, str) or not value
                or len(value) > MAX_PATH_CHARS or "\x00" in value
                or not Path(value).is_absolute()):
            unavailable += 1
            continue
        try:
            media = Path(value)
            # A completed progressive upload has a final-name hard link,
            # published only after all bytes arrive. Never restore a raw partial.
            resolved = media.resolve()
            if media.suffix.lower() == ".partial" or resolved.suffix.lower() == ".partial":
                # Never use a symlink to disguise an interrupted upload or
                # to manufacture a completed-upload alias.
                if media.is_symlink() or media.suffix.lower() != ".partial":
                    unavailable += 1
                    continue
                label = names.get(value)
                suffix = Path(label).suffix.lower() if isinstance(label, str) else ""
                if (not re.fullmatch(r"[A-Za-z0-9_-]{32}", media.stem)
                        or not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix)
                        or suffix == ".partial" or media.is_symlink()):
                    unavailable += 1
                    continue
                final = media.with_suffix(suffix)
                if final.is_symlink() or (media.exists() and not final.samefile(media)):
                    unavailable += 1
                    continue
                media = final
            metadata = media.stat()
            if not stat.S_ISREG(metadata.st_mode) or not os.access(media, os.R_OK):
                unavailable += 1
                continue
        except (OSError, RuntimeError, ValueError):
            unavailable += 1
            continue
        key = str(media)
        if key in seen:
            continue  # a queue holds each file once; an alias of a finished upload is that file
        seen.add(key)
        restored.append(key)
        if value in names:
            restored_names[key] = names[value]
    saved = payload.get("resume")
    marker = (resume_record(saved.get("item"), saved.get("position"), saved.get("saved_at"), restored)
              if isinstance(saved, dict) else None)
    return LoadResult(tuple(restored), unavailable,
                      display_names=queue_display_names(restored, restored_names),
                      resume=(marker["item"], marker["position"], marker["saved_at"]) if marker else None,
                      journaled=journaled, payload=payload)


def held_items(path: Path) -> tuple[str, ...] | None:
    """Every file the saved queue may still hold; ``None`` when that is unknown, so delete nothing.

    While a journal is live it is the real queue and the saved copy may be out of date (#10307).
    Never changes the journal, so it is safe beside the journal's writer.
    """
    saved = load_checkpoint(path)
    if saved.error is not None:
        return None
    if not saved.journaled:
        return tuple(saved.items)
    import room_journal  # it imports this module
    recorded = room_journal.peek_items(path.with_name(room_journal.JOURNAL_NAME))
    return None if recorded is None else (*saved.items, *recorded)
