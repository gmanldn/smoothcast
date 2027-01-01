"""Which language a film is read in: fixed once it is sure, and looked at again when next to nothing comes of it (#8530).

One piece of 20 s can be taken for another language, most of all accented or distant speech. Of 372 such pieces of
recorded speech in seven languages the standard model named none wrong, and ``small`` five, none of them surer than 0.71.
"""
from __future__ import annotations

from typing import Any

import subtitle_asr

SURE = 0.9     # one piece is enough from here on
LIKELY = 0.5   # two pieces in a row that agree
HARDLY = 3.0   # characters for each second of speech; fewer and it is hardly the right language (see transcript_track)
ENOUGH = 30.0  # seconds of speech before that is asked
LOOKS = 3      # pieces to look at again before the old choice stays


def characters(text: str) -> int:
    """A Chinese or Japanese character says more than a letter and counts twice."""
    return sum(2 if ord(char) >= 0x2E80 else 1 for char in text)


class Ear:
    """``language`` is what the next piece is read as; None lets the model say. One somebody chose is never doubted here."""

    def __init__(self, chosen: str | None) -> None:
        self.language, self._chosen = chosen, chosen is not None
        self._last = self._before = ""
        self._gone: set[str] = set()  # given up, and never taken again: so a film does not change to and fro
        self._looks, self._enough = 0, ENOUGH
        self.speech, self._said = 0.0, 0  # of the piece being read
        self._forget()

    def _forget(self) -> None:
        self._all_speech = self._all_said = 0.0  # of the pieces judged together
        self._empty: list[tuple[float, float, float]] = []  # (from, to, speech) of those that gave no line

    def piece(self, info: Any, full: bool) -> None:
        """A piece was read; only a ``full`` one holds enough speech to fix the language by."""
        self.speech, self._said = float(getattr(info, "duration_after_vad", 0.0)), 0
        if self.language is not None or not full:
            return
        found, sure = info.language, info.language_probability
        agreed = found not in self._gone and (sure >= SURE or sure >= LIKELY and found == self._last)
        self._last = found if sure >= LIKELY else ""
        self._looks -= 1
        if agreed or self._before and not self._looks:
            self.language, self._last = found if agreed else self._before, ""

    def line(self, cue: dict[str, Any]) -> None:
        if cue["confidence"] >= subtitle_asr.MIN_CONFIDENCE:  # others are not shown
            self._said += characters(cue["text"])

    def read(self, start: float, end: float) -> list[list[float]]:
        """The piece is done. Returns the empty ones to be read again, now that the language is another; their
        speech is taken off ``speech``, so that it is counted once."""
        if self._chosen:
            return []
        if self._before and self.language:  # it was looked at again
            again, other = self._empty, self.language != self._before
            self._enough = ENOUGH if other else 2 * self._enough
            if other:
                self._gone.add(self._before)
            self._before = ""
            self._forget()
            if not other:
                return []
            self.speech -= sum(speech for _from, _to, speech in again)
            return [[first, last] for first, last, _speech in again]
        self._all_speech, self._all_said = self._all_speech + self.speech, self._all_said + self._said
        if not self._said:
            self._empty.append((start, end, self.speech))
        if self.language and self._all_speech >= self._enough:
            if self._all_said < HARDLY * self._all_speech:
                self._before, self.language, self._looks = self.language, None, LOOKS
            else:
                self._forget()
        return []
