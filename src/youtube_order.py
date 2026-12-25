"""Find's YouTube ordering (#9363): words matched, then source quality, then YouTube's rank.

Pure and applied to one page at a time, so a later page only ever appends.
"""
from __future__ import annotations

import re

_SHORT_SECONDS = 60
_OFFICIAL_TITLE = re.compile(r"\bofficial\b|\bremaster(?:ed)?\b", re.I)
_OFFICIAL_CHANNEL = re.compile(r"(?:\s-\sTopic|VEVO|\bOfficial)\s*$", re.I)
_DERIVED = re.compile(r"#shorts?\b|\b(?:shorts?|clips?|reacts?|reaction|reacting|compilation|re-?upload(?:ed)?"
                      r"|cover(?:ed)? by|fan ?made|sped up|slowed|nightcore|8d audio|1 hour|10 hours)\b", re.I)


def _words(text: object) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold()) if isinstance(text, str) else []


def ranked(query: object, rows: list[dict]) -> list[dict]:
    """Stable order: all query words, then most, then few; official before
    ordinary before shorts, clips, reactions and repeat uploads."""
    wanted = set(_words(query))
    asked = {match.group(0).casefold() for match in _DERIVED.finditer(query if isinstance(query, str) else "")}
    titles: set[str] = set()
    keyed = []
    for index, row in enumerate(rows):
        title, channel = str(row.get("title") or ""), str(row.get("channel") or "")
        found = wanted & set(_words(title) + _words(channel))
        match = 0 if found == wanted else 1 if 2 * len(found) >= len(wanted) else 2
        same = " ".join(_words(re.sub(r"[(\[].*?[)\]]", " ", title)))
        seconds = row.get("duration")
        official = bool(_OFFICIAL_TITLE.search(title) or _OFFICIAL_CHANNEL.search(channel))
        derived = (any(m.group(0).casefold() not in asked for m in _DERIVED.finditer(title))
                   or bool(seconds and seconds <= _SHORT_SECONDS)
                   or (not official and bool(same) and same in titles))
        titles.add(same)
        keyed.append(((match, 2 if derived else 0 if official else 1, index), row))
    return [row for _, row in sorted(keyed, key=lambda item: item[0])]
