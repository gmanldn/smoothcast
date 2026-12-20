"""Text search over already-loaded timed subtitle cues (#5150). Pure, GTK-free."""
from __future__ import annotations

import re
import unicodedata

import search_query
from subtitle_encoding import TimedCues

MAX_SEARCH_QUERY = 100
MAX_SEARCH_RESULTS = 50


def _fold(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).casefold()
    folded = search_query.fold_letters("".join(c for c in folded if not unicodedata.combining(c)))
    return " ".join(re.sub(r"[\W_]+", " ", folded).split())


def search_cues(cues: TimedCues, query: object, limit: int = MAX_SEARCH_RESULTS) -> list[tuple[float, str]]:
    """Time-ordered (start, caption) cues containing every query word (#5150).

    Accent, case and punctuation insensitive; duplicate (start, text) cues are
    dropped and query length and result count are capped. Starts are
    subtitle-clock hints, not exact audio timing.
    """
    if not isinstance(query, str) or len(query) > MAX_SEARCH_QUERY:
        return []
    words = _fold(query).split()
    if not words or isinstance(limit, bool) or not isinstance(limit, int):
        return []
    limit = max(0, min(limit, MAX_SEARCH_RESULTS))
    out: list[tuple[float, str]] = []
    seen: set[tuple[float, str]] = set()
    for start, _end, caption in cues.cues:
        if len(out) >= limit:
            break
        folded = _fold(caption)
        if (start, caption) not in seen and all(w in folded for w in words):
            seen.add((start, caption))
            out.append((start, caption))
    return out
