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
# Characters for each second of speech; a Chinese or Japanese one says more and counts twice. 120 readings in the
# right language, with the three models, had 4.2 or more for each second of the whole recording. Of fourteen in a
# wrong one, with the standard model, twelve had fewer than 3.
HARDLY = 3.0
ENOUGH = 30.0  # seconds of speech before that is asked, and before the first look for its own sake
HEARD = "?"    # before a language that was recognised, when a reading goes on after a restart
LOOKS = 3      # pieces to look at again before the old choice stays


def characters(text: str) -> int:
    """A Chinese or Japanese character says more than a letter and counts twice."""
    return sum(2 if ord(char) >= 0x2E80 else 1 for char in text)


def told(words: list[str]) -> str | None:
    """From the end of the reader's command: the language, and for a film gone on with who it is from."""
    return (HEARD if words[1:] == ["joined"] else "") + words[0] if words and words[0] else None


class Ear:
    """``language`` is what the next piece is read as; None lets the model say. One somebody chose is never doubted here,
    one marked with ``HEARD`` is where an earlier reading of the same film had got to."""

    def __init__(self, language: str | None) -> None:
        self._chosen = bool(language) and not language.startswith(HEARD)
        self.language = (language or "").removeprefix(HEARD) or None
        self._open = self.language is None  # not fixed when the last piece was done
        self._chances: dict[str, float] = {}
        self._before = ""  # what it was read as until it was looked at again
        self._looks, self._enough = 0, ENOUGH
        # Nonsense can be as long as sense, so it is looked at now and then whatever comes of it: after 30 s of speech
        # and each time twice as long, but steadily once a film has changed its language.
        self._since, self._due, self._few, self._changed = 0.0, ENOUGH, False, False
        self.speech, self._said, self._tongue = 0.0, 0, ""  # of the piece being read
        self._empty: list[tuple[str, float, float, float]] = []  # (read as, from, to, speech) of pieces without a line
        self._twice = 0.0  # speech of pieces to be read again
        self._forget(0)

    def _forget(self, empty: int) -> None:
        """Judge anew; the last ``empty`` pieces may be the beginning of a scene in another language."""
        self._empty = self._empty[len(self._empty) - empty:]
        self._last_empty = empty
        self._all_speech, self._all_said = sum((row[3] for row in self._empty), 0.0), 0  # of the pieces judged together

    def piece(self, info: Any, full: bool) -> str:
        """The language to read this piece in; only a ``full`` one holds enough speech to go by."""
        self.speech, self._said = float(getattr(info, "duration_after_vad", 0.0)), 0
        self._tongue = self.language or (self._likeliest(info) if full else info.language)
        return self._tongue

    def _likeliest(self, info: Any) -> str:
        weight = min(1.0, self.speech / PLENTY) if hasattr(info, "duration_after_vad") else 1.0  # music has a guess too
        for language, chance in getattr(info, "all_language_probs", None) or [(info.language, info.language_probability)]:
            self._chances[language] = self._chances.get(language, 0.0) + weight * chance
        best, *others = self._leading()
        self._looks -= bool(weight)  # nothing was heard: look at the next one
        if self._chances[best] - (self._chances[others[0]] if others else 0.0) >= LEAD:
            self.language = best
        elif self._before and not self._looks:
            self.language = best = self._before
        if self.language:
            self._chances = {}
        return best

    def _leading(self) -> list[str]:
        return sorted(self._chances, key=lambda language: -self._chances[language])

    def line(self, cue: dict[str, Any]) -> None:
        if cue["confidence"] >= subtitle_asr.MIN_CONFIDENCE:  # others are not shown
            self._said += characters(cue["text"])

    def read(self, start: float, end: float) -> list[list[float]]:
        """The piece is done. Once a language is fixed, returns the pieces that gave nothing in another one, to be read
        again; their speech is taken off ``speech``, so that it is counted once."""
        if self._chosen:
            return []
        again = self._settled()
        self._all_speech, self._all_said = self._all_speech + self.speech, self._all_said + self._said
        if self._said:
            self._last_empty = 0
        elif self.speech:  # not music or silence
            self._empty.append((self._tongue, start, end, self.speech))
            self._last_empty += 1
        if self.language:
            self._since += self.speech
            judged = self._all_speech >= self._enough
            self._few = judged and self._all_said < HARDLY * self._all_speech
            if self._few or self._since >= self._due:
                self._before, self.language, self._open, self._looks = self.language, None, True, LOOKS
            elif judged:
                self._forget(self._last_empty)
        self.speech, self._twice = self.speech - self._twice, 0.0
        return again

    def end(self) -> list[list[float]]:
        """Nothing is left to read. A short film may end before its language is sure: then it is the one that led."""
        if self._open and self._chances:
            self.language = self._leading()[0]
        return self._settled()

    def _settled(self) -> list[list[float]]:
        if not self._open or not self.language:
            return []
        self._open = False
        again = [row for row in self._empty if row[0] != self.language]
        self._empty = [row for row in self._empty if row[0] == self.language]
        self._last_empty = min(self._last_empty, len(self._empty))
        self._twice = sum(row[3] for row in again)
        self._all_speech -= self._twice
        if self._before:
            changed, self._before, self._since = self.language != self._before, "", 0.0
            self._changed |= changed
            if changed or self._few:  # twice as much speech before the next time, so a film of two languages does not flicker
                self._enough *= 2
                self._forget(0)
            self._due = self._enough if self._changed else 2 * self._due
        return [[row[1], row[2]] for row in again]
