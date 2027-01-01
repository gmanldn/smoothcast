"""Which films of the queue were being transcribed, so that this goes on after a restart (#8530).

Beside the saved queue and with its lifetime: the queue's own ids, the soundtrack and the language, never a word
of a transcript. An entry goes when its film leaves the queue or its transcript ends.
"""
from __future__ import annotations

from collections.abc import Iterable
import json
from pathlib import Path

import error_log
import queue_metadata
import store

NAME = "room-transcripts.json"


def write(path: Path | None, jobs: Iterable) -> None:
    """Without ``path`` the room does not save its queue, and nothing is written."""
    if path is None:
        return
    rows = [[queue_metadata.portal_queue_id(job.film), job.sound, job.asked] for job in jobs]
    try:
        if rows:
            store.replace_bytes(path, json.dumps(rows).encode("ascii"))
        else:
            path.unlink(missing_ok=True)
    except OSError:
        error_log.log("The films being transcribed could not be noted", exc_info=True, code="cast.backend_failure")


def read(path: Path, films: Iterable[str]) -> list[tuple[str, int, str]]:
    """(film, soundtrack, language) of those still in the queue."""
    here = {queue_metadata.portal_queue_id(film): film for film in films}
    try:
        return [(here[name], sound, asked) for name, sound, asked in json.loads(path.read_bytes())
                if name in here and type(sound) is int and type(asked) is str]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, RecursionError):
        path.unlink(missing_ok=True)
        return []
