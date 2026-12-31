"""Give known words their times by listening to the separated voice.

A speech model says, 50 times a second, how likely each letter is; the words are then laid over
the song in order along the likeliest path (CTC forced alignment). Nothing here can add a word:
it can only place the words it was given, or say that a line was not heard where it was put.
Runs only in the preparation child; numpy comes with the speech engine.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
import unicodedata

RATE = 16000
FRAMES = 50  # per second
WINDOW, CONTEXT = 24.0, 2.0  # seconds heard at once, and how much of each side only gives context
BLANK = 0
MAX_LETTERS = 12000
UNHEARD = 4.0  # nats below the likeliest letter: how readily other singing passes between lines
SURE = -2.0  # a line whose letters score below this on average was not heard there
HEADING = re.compile(r"^\s*[\[(](?:verse|chorus|bridge|intro|outro|refrain|hook|pre-?chorus|instrumental|solo)"
                     r"[^\])]*[\])]\s*:?\s*$", re.I)


def vocabulary(path: Path) -> dict[str, int]:
    letters: dict[str, int] = {}
    with path.open(encoding="utf-8") as rows:
        for row in rows:
            letter, _gap, number = row.rstrip("\n").rpartition(" ")
            letters[letter or " "] = int(number)
    return letters


def spelled(word: str, letters: dict[str, int]) -> list[int]:
    """The word as the model writes it: small letters, no punctuation."""
    plain = unicodedata.normalize("NFKC", word.replace("\u2019", "'")).lower()
    return [letters[c] for c in plain.strip("'") if c in letters
            and (c == "'" or unicodedata.category(c)[0] in "LNM")]


def split_words(line: str) -> list[str]:
    """Words with the space after them; scripts written without spaces go letter by letter."""
    parts: list[str] = []
    for word in re.findall(r"\s*\S+\s*$|\s*\S+\s+", line):
        if any(unicodedata.name(c, "").startswith(("CJK", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER"))
               for c in word):
            for c in word:  # marks and spaces stay with the letter before them
                if parts and (c.isspace() or unicodedata.category(c)[0] in "MP"):
                    parts[-1] += c
                else:
                    parts.append(c)
        else:
            parts.append(word)
    return parts


def hear(session, samples, wanted: list[int], report: Callable[[float], None]):
    """Per frame: log likelihood of each wanted letter, of the likeliest letter, and which that is."""
    import numpy as np
    name, step = session.get_inputs()[0].name, WINDOW - 2 * CONTEXT
    length, at = len(samples) / RATE, 0.0
    scores, best, which = [], [], []
    while at < length:
        first, last = max(0.0, at - CONTEXT), min(length, at + step + CONTEXT)
        sound = samples[int(first * RATE):int(last * RATE)]
        if len(sound) < RATE:
            sound = np.pad(sound, (0, RATE - len(sound)))
        sound = (sound - sound.mean()) / np.sqrt(sound.var() + 1e-5)
        raw = session.run(None, {name: sound[None].astype(np.float32)})[0][0]
        top = raw.max(axis=1, keepdims=True)
        raw = raw - top - np.log(np.exp(raw - top).sum(axis=1, keepdims=True))
        skip = round((at - first) * FRAMES)
        rows = raw[skip:skip + round((min(length, at + step) - at) * FRAMES)]
        scores.append(rows[:, wanted])
        which.append(rows[:, BLANK + 1:].argmax(axis=1) + BLANK + 1)
        best.append(rows[:, BLANK + 1:].max(axis=1))
        at += step
        report(min(at, length))
    return np.concatenate(scores), np.concatenate(best), np.concatenate(which)


def path(scores, best, labels: list[int], loose: list[bool]):
    """The likeliest frame-by-frame way through ``labels``; a loose gap also lets other singing pass."""
    import numpy as np
    # Between letters there may be silence, so states alternate: gap, letter, gap, ... gap.
    count = 2 * len(labels) + 1
    column = np.zeros(count, np.int64)
    column[1::2] = labels
    skip = np.zeros(count, bool)
    skip[3::2] = column[3::2] != column[1:-2:2]
    gaps = np.array([2 * i for i, free in enumerate(loose) if free])
    other = best - UNHEARD
    low = np.float32(-1e9)
    now = np.full(count, low, np.float32)
    stay, one = [], []
    for at in range(len(scores)):
        heard = scores[at, column]
        heard[gaps] = np.maximum(heard[gaps], other[at])
        if not at:
            now[:2] = heard[:2]
            stay.append(np.packbits(np.ones(count, bool)))
            one.append(stay[0])
            continue
        step = np.concatenate([[low], now[:-1]])
        jump = np.where(skip, np.concatenate([[low, low], now[:-2]]), low)
        most = np.maximum(np.maximum(now, step), jump)
        stay.append(np.packbits(most == now))
        one.append(np.packbits(most == step))
        now = most + heard
    state = count - 1 if now[-1] >= now[-2] else count - 2
    states = np.zeros(len(scores), np.int64)
    for at in range(len(scores) - 1, -1, -1):
        states[at] = state
        byte, bit = state >> 3, 7 - (state & 7)
        if not stay[at][byte] >> bit & 1:
            state -= 1 if one[at][byte] >> bit & 1 else 2
    return states


def sung_lines(text: str) -> list[str]:
    """The lines to place: no headings such as [Chorus], no empty lines."""
    return [line for line in (" ".join(row.split()) for row in text.splitlines())
            if line and not HEADING.match(line)]


def align(session, samples, rows: list[str], letters: dict[str, int],
          report: Callable[[float], None] = lambda _seconds: None) -> list[dict]:
    """``rows`` with times: ``{t, end, text, words, sure}``; ``sure`` is how well each was heard."""
    import numpy as np
    space = letters[" "]
    words = [split_words(row) for row in rows]
    order = sorted({space} | {n for row in words for word in row for n in spelled(word, letters)})
    column = {number: index + 1 for index, number in enumerate(order)}  # column 0 is the gap
    labels, owner, loose = [column[space]], [(-1, -1)], [True, False]
    for r, row in enumerate(words):
        for w, word in enumerate(row):
            for number in spelled(word, letters):
                labels.append(column[number])
                owner.append((r, w))
                loose.append(False)
            if owner[-1] == (r, w):
                labels.append(column[space])
                owner.append((-1, -1))
                loose.append(False)
        loose[-1] = True  # what is sung between the lines need not be in the words
    if len(labels) > MAX_LETTERS or not any(o[0] >= 0 for o in owner):
        return []
    scores, best, _which = hear(session, samples, [BLANK, *order], report)
    if len(scores) < len(labels):
        return []
    states = path(scores, best, labels, loose)
    found: dict[tuple[int, int], list[float]] = {}
    for at, state in enumerate(states):
        if state % 2 and owner[state // 2][0] >= 0:
            place = owner[state // 2]
            gap = float(scores[at, labels[state // 2]] - max(best[at], scores[at, 0]))
            known = found.setdefault(place, [at, at, 0.0, 0])
            known[1], known[2], known[3] = at, known[2] + gap, known[3] + 1
    placed = []
    for r, row in enumerate(words):
        timed: list[dict] = []
        total = frames = 0.0
        lead = ""
        for w, word in enumerate(row):
            known = found.get((r, w))
            if known is None:  # nothing the model can spell: said together with its neighbour
                if timed:
                    timed[-1]["text"] += word
                else:
                    lead += word
                continue
            timed.append({"t": known[0] / FRAMES, "end": (known[1] + 1) / FRAMES, "text": lead + word})
            lead, total, frames = "", total + known[2], frames + known[3]
        if timed:
            placed.append({"t": timed[0]["t"], "end": timed[-1]["end"], "text": rows[r], "words": timed,
                           "sure": round(float(np.float64(total / frames)), 3)})
    return placed
