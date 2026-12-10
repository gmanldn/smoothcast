"""Local timestamped subtitle and chapter search (#5150). Pure, GTK-free.

Parses already-authorised text subtitle (SRT/WebVTT) content and chapter
metadata into a bounded in-memory index. No ASR, network or file access:
callers supply text. Cue times are subtitle-clock hints, not exact audio timing.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from . import chapters as _chapters

MAX_CUES = 20000
MAX_TEXT = 500
MAX_QUERY = 100
MAX_RESULTS = 50
MAX_INPUT = 4 * 1024 * 1024

_TIME = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"

_TAG = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_WORDS = re.compile(r"[\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Cue:
    start: float
    text: str


@dataclass(frozen=True)
class Hit:
    kind: str  # "cue" or "chapter"
    start: float
    text: str

    @property
    def label(self) -> str:
        return _chapters.clock(self.start)


@dataclass(frozen=True)
class Index:
    entries: tuple  # (Hit, normalized text)
    fingerprint: str


def _seconds(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def normalize(text: str) -> str:
    """Casefolded, accent-folded, punctuation-free text for matching."""
    folded = unicodedata.normalize("NFKD", str(text)).casefold()
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(_WORDS.sub(" ", folded).split())


def parse_cues(content: object) -> list[Cue]:
    """Cues from SRT/WebVTT text; malformed blocks are skipped, input bounded."""
    if not isinstance(content, str):
        return []
    content = content[:MAX_INPUT].replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    seen: set[tuple[float, str]] = set()
    for block in re.split(r"\n{2,}", content):
        lines = block.split("\n")
        for i, line in enumerate(lines):
            m = re.match(r"\s*" + _TIME + r"\s*-->", line)
            if m:
                break
        else:
            continue
        start = _seconds(*m.groups())
        text = " ".join(_TAG.sub("", " ".join(lines[i + 1:])).split())[:MAX_TEXT]
        if not text or (start, text) in seen:
            continue
        seen.add((start, text))
        cues.append(Cue(start, text))
        if len(cues) >= MAX_CUES:
            break
    return cues


def build(cues, chapter_list=()) -> Index:
    """Index of *cues* and chapters, de-duplicated and time ordered."""
    hits = [Hit("cue", c.start, c.text) for c in cues]
    hits += [Hit("chapter", ch.start, ch.title) for ch in chapter_list]
    hits.sort(key=lambda h: (h.start, h.kind != "chapter"))
    entries = tuple((h, normalize(h.text)) for h in hits)
    digest = hashlib.sha256()
    for h, _ in entries:
        digest.update(f"{h.kind}\0{h.start}\0{h.text}\n".encode())
    return Index(entries, digest.hexdigest())


def search(index: Index, query: object, limit: int = MAX_RESULTS) -> list[Hit]:
    """Hits whose text contains every query word, in time order, capped."""
    if not isinstance(query, str) or len(query) > MAX_QUERY:
        return []
    words = normalize(query).split()
    if not words:
        return []
    limit = max(0, min(int(limit), MAX_RESULTS))
    out: list[Hit] = []
    for hit, text in index.entries:
        if all(w in text for w in words):
            out.append(hit)
            if len(out) >= limit:
                break
    return out
