"""The one timed-lyrics document that the singing screen reads. Pure.

``{recording, lines: [{t, end?, text, words: [{t, end?, text}]}], source, kind, checked, reference?}``.
Times are seconds on the source file's clock. The word texts of a line, joined, are the line.
A ``loose`` line has no time of its own: it is sung somewhere between its ``t`` and ``end``.
``kind`` is "word" only when words really have their own times; "line" promises no more than lines.
``reference`` is the sung melody: ``{by, hop, hz, unsure, unfit?}``, see ``karaoke_check.judge_by``.
"""
from __future__ import annotations

import lyrics_sync

MAX_SECONDS = 7 * 86400
MELODY = "rmvpe"  # how a ``reference`` was made; one made in an older way is not used


def _joined(line: dict) -> list[dict]:
    """The line's words including text before the first word time; [] when they do not fit it."""
    words = line["words"]
    said = "".join(word["text"] for word in words)
    text = line["text"].strip()
    if not words or not said.strip() or not text.endswith(said.strip()):
        return []
    lead = text[:len(text) - len(said.strip())]
    first = [{"t": line["t"], "text": lead}] if lead.strip() else []
    joined = [*first, *({**word} for word in words if word["text"])]
    times = [line["t"], *(word["t"] for word in joined)]
    return joined if all(a <= b for a, b in zip(times, times[1:])) else []


def lines(rows: list[dict]) -> list[dict]:
    """Bounded, ordered lines whose words, where given, agree with the text."""
    kept: list[dict] = []
    budget = lyrics_sync.MAX_WORDS
    for row in sorted(rows, key=lambda row: row["t"])[:lyrics_sync.MAX_LINES]:
        if not 0 <= row["t"] <= MAX_SECONDS:
            continue
        words = _joined(row)
        if len(words) > budget:
            words = []
        budget -= len(words)
        kept.append({**_times(row), "text": row["text"].strip()[:lyrics_sync.MAX_LINE_CHARS],
                     "words": [{**_times(word), "text": word["text"]} for word in words],
                     **({"loose": True} if row.get("loose") else {})})
    return kept


def _times(part: dict) -> dict:
    """Start, and the end where it is known: aligned lyrics have one, LRC files do not."""
    end = part.get("end")
    return {"t": round(part["t"], 3), **({"end": round(end, 3)} if end is not None and end >= part["t"] else {})}


def build(recording: str, rows: list[dict], source: str, *, checked: bool = False) -> dict | None:
    """The document, or None when no line both has a time and says something."""
    kept = lines(rows)
    sung = [line for line in kept if line["text"]]
    if not sung:
        return None
    timed = sum(bool(line["words"]) for line in sung)
    return {"recording": recording, "lines": kept, "source": source, "checked": checked,
            "kind": "word" if 2 * timed > len(sung) else "line"}


def from_lrc(recording: str, text: str, source: str) -> dict | None:
    parsed = lyrics_sync.parse(text)
    return build(recording, parsed["lines"], source) if parsed["synced"] else None


def sound(document: dict, recording: str) -> bool:
    """Whether a stored document still is one, for this recording; may raise on odd shapes."""
    if document["recording"] != recording or document["kind"] not in ("word", "line"):
        return False
    last = 0.0
    for line in document["lines"]:
        times = [line["t"], *(word["t"] for word in line["words"])]
        texts = [line["text"], *(word["text"] for word in line["words"])]
        if (not all(type(t) in (int, float) and 0 <= t <= MAX_SECONDS for t in times)
                or not all(isinstance(text, str) for text in texts)
                or line["t"] < last or times != sorted(times)):
            return False
        ends = [part["end"] for part in (line, *line["words"]) if "end" in part]
        if not all(type(end) in (int, float) and 0 <= end <= MAX_SECONDS for end in ends):
            return False
        last = line["t"]
    return bool(document["lines"])


def plain_words(text: str) -> str:
    """Untimed lyrics as clean lines, or "" when there is nothing to sing."""
    parsed = lyrics_sync.parse(text)
    return "\n".join(line["text"] for line in parsed["lines"] if line["text"])
