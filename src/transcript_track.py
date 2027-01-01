"""Transcripts made in this run of SmoothCast, by film: what a player is offered as one more subtitle track (#8530).

They live in memory; ``transcript_kept`` also keeps them on disk when the host wants that. One read from the queue goes when its film leaves the queue, one read from
a cast when that cast ends, and all of them when SmoothCast closes. A text belongs to one soundtrack of one file's exact contents: the same recording
under another name finds it again, and a file that was changed does not.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
import os
from pathlib import Path
import textwrap
import threading
import time
from typing import Any

import error_log
import subtitle_lines

NO_LINES = 60.0  # seconds with hardly a line before a chosen language is doubted
# Characters for each second of speech; a Chinese or Japanese one says more and counts twice. 120 readings in the
# right language, with the three models, had 4.2 or more for each second of the whole recording. Of fourteen in a
# wrong one, with the standard model, twelve had fewer than 3.
HARDLY = 3.0
ENOUGH = 30.0  # seconds of speech, before a few lines say anything
LINE = 42       # characters of a subtitle line; the usual measure for Latin writing
WIDE_LINE = 18  # of one written without spaces between words, whose characters are twice as wide


class Text:
    """One reading of one soundtrack. ``session`` holds the cues in film order."""

    def __init__(self, film: str, sound: int, session: Any, serial: int, *, others: int = 0, label: str = "",
                 asked: str = "") -> None:
        self.film, self.sound, self.session, self.serial = film, sound, session, serial
        self.seen = seen(film)
        self.finished = self.silent = False
        self.others = others  # soundtracks of the film besides this one
        self.label = label    # the soundtrack's name
        self.asked = asked    # the language it was read as, when somebody chose one
        self.heard, self.began = 0.0, time.monotonic()  # seconds of speech so far; when the reading began
        self.queued = False   # read from the queue, so from its beginning on and without gaps
        self.reached = self.joined = 0.0  # film time read so far; where the reading went on after a restart
        self.read_as = asked  # the language to go on in
        self.model = ""       # the larger speech model that read it; "" for the standard ones
        self.content = ""     # SHA-256 of the file, worked out only when it could match another

    @property
    def revision(self) -> int:
        """Never the same for two states of any text: one reading's lines and corrections only add up."""
        return (self.serial << 20) + len(self.session.cues) + len(self.session.fixes)

    @property
    def doubt(self) -> bool:
        """Read as a language somebody chose, and next to nothing comes of what is said."""
        cues = list(self.session.cues)
        said = sum(2 if ord(char) >= 0x2E80 else 1 for cue in cues for char in cue.text)
        few = said < HARDLY * self.heard and self.heard >= (ENOUGH if cues else 0.1)
        return bool(self.asked and few and (self.finished or time.monotonic() - self.began > NO_LINES))

    def one_script(self, cue: dict[str, Any]) -> None:
        """Chinese the way somebody chose, else as the first line that shows a way of writing."""
        import chinese_script  # first use: only a Chinese film needs the tables
        wanted = self.asked if "-" in self.asked else next(
            filter(None, (chinese_script.script(text) for text in (*(line.text for line in self.session.cues), cue["text"]))), "")
        if wanted:
            chinese_script.unify(cue, wanted)

    def go_on(self, earlier: "Text", at: float) -> int:
        """Take over what was read up to ``at``; returns the first free number for a voice, which is not
        recognised again: the voices heard before are not kept."""
        self.session.cues.extend(cue for cue in earlier.session.cues if cue.start < at)
        self.heard, self.reached, self.joined, self.read_as = earlier.heard, at, at, earlier.read_as
        return 1 + max((cue.speaker for cue in self.session.cues if cue.speaker is not None), default=-1)

    @property
    def language(self) -> str:
        return spoken(self.session)


def spoken(session: Any) -> str:
    """The language most of it is in, "" when nothing says."""
    count: dict[str, int] = {}
    for cue in list(session.cues):
        code = getattr(cue, "language", "")
        count[code] = count.get(code, 0) + 1
    return max(count, key=count.__getitem__) if count else ""


def correct(session: Any, line: int, words: str) -> bool:
    """Put a person's words in place of a line's; none at all removes it from what people read.

    Lines are counted in arrival order, as pages receive them."""
    with _lock:
        read = session.cues if session.log is None else session.log
        if not 0 <= line < len(read):
            return False
        old = read[line]
        cue = replace(old, text=words, word_timing=None)  # the times belonged to other words
        session.cues[next(n for n, other in enumerate(session.cues) if other is old)] = cue
        read[line] = cue
        session.fixes.append((line, words))
        return True


_lock = threading.RLock()
_texts: list[Text] = []


def seen(film: str) -> tuple | None:
    """Changes when the file is replaced or written to; None when it cannot be read."""
    try:
        info = os.stat(film)
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def add(text: Text) -> Text:
    with _lock:
        _texts.append(text)
    return text


def texts() -> list[Text]:
    with _lock:
        return list(_texts)


def has(text: Text) -> bool:
    with _lock:
        return text in _texts


def drop(text: Text) -> None:
    with _lock:
        if text in _texts:
            _texts.remove(text)


def keep_only(films: Iterable[str]) -> None:
    """Finished texts of any other film go. One still being read is its job's to end."""
    wanted = set(films)
    with _lock:
        _texts[:] = [text for text in _texts if text.film in wanted or not text.finished]


def find(film: str, sound: int | None = None) -> Text | None:
    """A text of this unchanged file, of any soundtrack unless one is named: a finished one if there is
    one, else the newest."""
    with _lock:
        mine = [text for text in reversed(_texts) if text.film == film and sound in (None, text.sound)]
    now = seen(film) if mine else None
    mine = [text for text in mine if text.seen is not None and text.seen == now]
    return max(mine, key=lambda text: text.finished) if mine else None


def same_recording(film: str, sound: int, scope: Any = None, asked: str = "") -> Text | None:
    """A finished text of the same contents under another name. Reads both files: for a worker only.

    Only a file of exactly the same size is worth reading, so this nearly always costs nothing."""
    now = seen(film)
    with _lock:
        alike = [text for text in _texts if text.finished and text.sound == sound and text.film != film
                 and asked in ("", text.asked)
                 and text.seen is not None and now is not None and text.seen[0] == now[0]]
    if not alike:
        return None
    import fingerprint  # first use: not at daemon import (import budget)
    try:
        content = fingerprint.exact_hash(film, scope=scope)
        for text in alike:
            text.content = text.content or (
                fingerprint.exact_hash(text.film, scope=scope) if seen(text.film) == text.seen else "")
            if text.content == content:
                twin = Text(film, sound, text.session, text.serial, others=text.others, label=text.label,
                            asked=text.asked)
                twin.finished, twin.silent, twin.content, twin.heard = True, text.silent, content, text.heard
                return add(twin)
    except OSError:
        error_log.log("A film could not be compared with one already transcribed", exc_info=True,
                      code="cast.backend_failure")
    return None


def lines(words: str) -> str:
    """At most as wide as a subtitle may be, and never one word alone on the last of two lines."""
    if subtitle_lines.wide(words):
        if len(words) <= WIDE_LINE:
            return words
        rows = -(-len(words) // WIDE_LINE)
        size = -(-len(words) // rows)
        return "\n".join(words[at:at + size] for at in range(0, len(words), size))
    if len(words) <= LINE:
        return words
    rows = len(textwrap.wrap(words, LINE))
    for width in range(len(words) // rows, LINE + 1):  # the narrowest that needs no further line
        folded = textwrap.wrap(words, width)
        if len(folded) <= rows:
            return "\n".join(folded)
    return "\n".join(textwrap.wrap(words, LINE))


def rows(film: Path, sound: int = 0) -> dict[str, Any] | None:
    """The track for a player that plays soundtrack ``sound``, or None when this film has no transcript.

    Seconds of the film, in order; plain words. ``revision`` changes with every change to them.
    ``soundtrack`` names the one that was read when it is not the one this player plays, else ""."""
    text = find(str(film), sound) or find(str(film))
    if text is None or not (text.session.cues or not text.finished):
        return None
    revision = text.revision  # before the cues: a line that arrives meanwhile is told of next time
    return {"language": text.language, "growing": not text.finished, "revision": revision,
            "soundtrack": "" if text.sound == sound else text.label or f"Soundtrack {text.sound + 1}",
            "cues": [[round(cue.start, 3), round(cue.end, 3), lines(cue.text), 0] for cue in list(text.session.cues) if cue.text]}
