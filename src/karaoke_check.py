"""Decide what of a prepared song may be shown: the right words, timed, or an honest "not sure". Pure.

``sure`` is the mean log likelihood of a line's letters against the likeliest letter at the moment
the line was put. On the tuning songs the right words had a median of -0.5 to -3 per song and
another song's words -4.5 to -5.5.
"""
from __future__ import annotations

import re
import statistics

import karaoke_document
import lyrics_sync

SONG_SURE = -3.8  # the median line of the right words is above this
LINE_SURE = -4.5  # given words: a line below this keeps line timing only
HEARD_SURE = -4.0  # words a speech model heard must be found by the second model as well
HEARD_LINES = 4  # fewer than this is not a song's lyrics but a stray noise
SAME = 0.6  # seconds between given and heard line starts that still agree
AGREE = 0.7  # share of the lines
NOTES_AGREE = 0.48  # of a line's notes, below which a singer cannot be judged by them
USABLE = ("word", "partly", "line")  # the outcomes with something to sing from
NOTES = 0.4  # seconds of melody a line needs before the page judges it at all
HEADING = re.compile(r"^\s*[\[(](?:verse|chorus|bridge|intro|outro|refrain|hook|pre-?chorus|instrumental|solo)"
                     r"[^\])]*[\])]\s*:?\s*$", re.I)


def singable(rows: list[str]) -> list[str]:
    """The lines to place: no headings such as [Chorus] and no empty lines."""
    return [line for line in (" ".join(row.split()) for row in rows[:lyrics_sync.MAX_LINES])
            if line and not HEADING.match(line)]


def _timed(placed: list[dict], floor: float) -> tuple[list[dict], int]:
    """Lines for the document. One that was not heard well enough gets no time of its own: it is on
    show from the end of the line before until the next line starts, for it is sung in between."""
    rows: list[dict] = []
    waiting: list[str] = []

    def show_waiting(until: float) -> None:
        if waiting:
            start = rows[-1]["end"] if rows else 0.0
            rows.append({"t": min(start, until), "end": until, "text": " / ".join(waiting), "words": [], "loose": True})
            waiting.clear()

    for line in placed:
        if line["sure"] < floor:
            waiting.append(line["text"])
            continue
        show_waiting(line["t"])
        rows.append({"t": line["t"], "end": line["end"], "text": line["text"], "words": line["words"]})
    show_waiting(placed[-1]["end"])
    return rows, sum(line["sure"] >= floor for line in placed)


def _agreement(placed: list[dict], given: list[dict]) -> tuple[float, float]:
    """(shift, share): how far the given times lie off the voice, and how many lines then agree."""
    sung = [line for line in given if singable([line["text"]])]
    if len(sung) != len(placed) or not placed:
        return 0.0, 0.0
    gaps = [line["t"] - known["t"] for line, known in zip(placed, sung)]
    shift = statistics.median(gaps)
    return shift, sum(abs(gap - shift) <= SAME for gap in gaps) / len(gaps)


def settle(recording: str, placed: list[dict], given: dict | None, known: bool) -> tuple[dict | None, dict]:
    """The document to keep (None: nothing new) and, for the page, what came of the song."""
    said: dict = {"lines": len(placed), "sure": 0, "outcome": "unsure" if known else "nothing"}
    if not known:
        said["heard"] = True  # the page says that such words can be wrong
        placed = [line for line in placed if line["sure"] >= HEARD_SURE]
        if len(placed) < HEARD_LINES:
            return None, said
    if not placed or statistics.median(line["sure"] for line in placed) < SONG_SURE:
        return None, said
    rows, said["sure"] = _timed(placed, LINE_SURE)
    if given is not None:
        shift, share = _agreement(placed, given["lines"])
        said["shift"] = round(shift, 2)
        if share >= AGREE and given["kind"] == "word" and abs(shift) < 0.15:
            return {**given, "checked": True}, {**said, "outcome": "word"}  # a person's own word times
    document = karaoke_document.build(recording, rows, "aligned" if known else "heard", checked=True)
    if document is None:
        return None, said
    said["outcome"] = ("line" if document["kind"] == "line" else
                       "word" if said["sure"] == len(placed) else "partly")
    return document, said


def judge_by(melody: dict, lines: list[dict]) -> dict:
    """The notes a singer may be judged by: ``{by, hop, hz, unsure, unfit?}``.

    In a line whose notes are not trusted every step is -1: somebody sings there, but nobody knows
    what. ``unfit`` means that most lines are like that, so the song gets no score."""
    hop, hz, same = melody["hop"], list(melody["hz"]), melody["same"]
    long = unsure = 0
    for index, line in enumerate(lines):
        if not line["text"] or line.get("loose"):
            continue
        after = next((later["t"] for later in lines[index + 1:] if later["t"] > line["t"] and not later.get("loose")), float("inf"))
        first = max(0, round((line["t"] - 0.1) / hop))  # the page's own bounds of a line
        last = round(min(after - 0.1, line.get("end", float("inf")) + 0.3, line["t"] + 30) / hop)
        notes = [at for at in range(first, min(last, len(hz))) if hz[at] > 0]
        if len(notes) * hop < NOTES:
            continue
        long += 1
        if sum(same[at] for at in notes) < NOTES_AGREE * len(notes):
            unsure += 1
            hz[first:last] = [-1] * len(hz[first:last])
    return {"by": melody["by"], "hop": hop, "hz": hz, "unsure": unsure, **({"unfit": True} if 2 * unsure > long else {})}
