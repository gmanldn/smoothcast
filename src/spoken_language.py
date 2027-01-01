"""Which language a film is read in: fixed once it is sure, and looked at again when next to nothing comes of it (#8530).

One piece of 20 s can be taken for another language, most of all accented or distant speech. Of 372 such pieces of
recorded speech in seven languages ``small`` named five wrong, up to 0.7 sure. Fixing the first one of 0.5, from
whatever piece a film begins, fixed a wrong one four times; adding the chances up never did.
"""
from __future__ import annotations

from typing import Any

import subtitle_asr

PLENTY = 10.0  # seconds of speech that say as much about the language as a whole piece
LEAD = 0.8     # the chances of the pieces heard so far are added up; the first language this far ahead is fixed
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
        self._chances: dict[str, float] = {}
        self._before = ""  # what it was read as until it was looked at again
        self._gone: set[str] = set()  # given up, and never taken again: so a film does not change to and fro
        self._looks, self._enough = 0, ENOUGH
        self.speech, self._said = 0.0, 0  # of the piece being read
        self._forget()

    def _forget(self) -> None:
        self._all_speech = self._all_said = 0.0  # of the pieces judged together
        self._empty: list[tuple[float, float, float]] = []  # (from, to, speech) of those that gave no line

    def piece(self, info: Any, full: bool) -> str:
        """The language to read this piece in; only a ``full`` one holds enough speech to go by."""
        self.speech, self._said = float(getattr(info, "duration_after_vad", 0.0)), 0
        if self.language is not None or not full:
            return self.language or info.language
        weight = min(1.0, self.speech / PLENTY) if hasattr(info, "duration_after_vad") else 1.0  # music has a guess too
        for language, chance in getattr(info, "all_language_probs", None) or [(info.language, info.language_probability)]:
            if language not in self._gone:
                self._chances[language] = self._chances.get(language, 0.0) + weight * chance
        best, *others = sorted(self._chances, key=lambda language: -self._chances[language]) or [info.language]
        self._looks -= 1
        if self._chances.get(best, 0.0) - (self._chances[others[0]] if others else 0.0) >= LEAD:
            self.language = best
        elif self._before and not self._looks:
            self.language = best = self._before
        if self.language:
            self._chances = {}
        return best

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
