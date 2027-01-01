"""Where a long recognised line may be cut: between words, or between characters in writing without spaces (#8530)."""
from __future__ import annotations

import math

SECONDS = 7.0
CHARS, WIDE_CHARS = 90, 36  # two rows on a screen, of Latin letters or of Chinese and Japanese ones
STOPS = "、。，．！？,.!?"
REACH = 6  # characters a cut may move
STAYS = "、。，．！？」』）】〉》,.!?)”’…ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ"  # never first on a line


def wide(words: str) -> bool:
    """Mostly characters twice as wide as Latin letters, written without spaces."""
    return sum(ord(char) >= 0x2E80 for char in words) * 2 > len(words)


def longest(words: str) -> int:
    return WIDE_CHARS if wide(words) else CHARS


def _near(text: str, cut: int) -> int:
    """The best place within a few characters of ``cut``: after a stop or comma, else not inside a number or Latin word."""
    def bad(at: int) -> int:
        before, after = text[at - 1], text[at]
        if after in STAYS or (before + after).isascii() and (before + after).isalnum():
            return 2
        return 0 if before in STOPS else 1
    return min((at for at in range(cut - REACH, cut + REACH + 1) if 0 < at < len(text)), key=lambda at: (bad(at), abs(at - cut)), default=cut)


def parts(text: str, seconds: float) -> list[str]:
    """``text`` in as few pieces of about equal length as fit its time and the screen."""
    text, spaced = " ".join(text.split()), not wide(text)
    words = text.split() if spaced else list(text)
    wanted = max(math.ceil(seconds / SECONDS), math.ceil(len(text) / longest(text)))
    number = max(1, min(wanted, len(words)))
    cuts = [part * len(words) // number for part in range(number + 1)]
    if not spaced:
        cuts[1:-1] = [_near(text, cut) for cut in cuts[1:-1]]
    return [(" " if spaced else "").join(words[first:last]).strip() for first, last in zip(cuts, cuts[1:])] or [""]
