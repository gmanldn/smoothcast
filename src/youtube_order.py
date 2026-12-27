"""Find's YouTube ordering (#9363, #9656): words matched, then source quality,
then YouTube's rank. Pure, and stable over whatever list it is given.
"""
from __future__ import annotations

import re

_SHORT_SECONDS = 60
_OFFICIAL_CHANNEL = re.compile(r"(?:\s-\sTopic|VEVO|\bOfficial)\s*$", re.I)
_CHANNEL_SUFFIX = re.compile(r"(?:official|vevo|music|tv)$")
_ARTIST_LEAD = re.compile(r"\s[-\u2013\u2014~|]\s|:\s")
# Each group is one kind of derived upload; a query naming a kind keeps it in place.
_DERIVED = re.compile(
    r"(?P<short>#shorts?\b|\bshorts?\b)|(?P<clip>\bclips?\b)|(?P<reaction>\breact(?:s|ion|ing)?\b)"
    r"|(?P<compilation>\bcompilation\b)|(?P<reupload>\bre-?upload(?:ed)?\b)"
    r"|(?P<fanmade>\bfan ?made\b)|(?P<spedup>\bsped[ -]up\b)|(?P<slowed>\bslowed\b)"
    r"|(?P<nightcore>\bnightcore\b)|(?P<spatial>\b8d audio\b)"
    r"|(?P<karaoke>\bkaraoke\b)|(?P<lyrics>\blyrics?\b)", re.I)
# Versions of their own, not copies (owner, #9656): never sunk, as a kind or as a repeat.
_VERSION = re.compile(r"\b(?:cover|remix|mash-?up|parody|instrumental|loop|1 hour|1[02] hours?)\b", re.I)
# Channels that only ever carry derived uploads, whatever one title says.
_DERIVED_CHANNEL = re.compile(r"(?P<karaoke>karaoke)|(?P<lyrics>\blyrics?\b)", re.I)
_FILLER = frozenset("a an and for in of on the to".split())


def _words(text: object) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold()) if isinstance(text, str) else []


def _artist(channel: str) -> str:
    name = "".join(_words(channel))
    return _CHANNEL_SUFFIX.sub("", name) or name


def _kinds(pattern: re.Pattern, text: str) -> set[str]:
    return {match.lastgroup for match in pattern.finditer(text)}


def ranked(query: object, rows: list[dict]) -> list[dict]:
    """Stable order: all query words, then half, then any, then none; within
    that the artist's own uploads, ordinary ones, then derived and repeat ones.

    "Official" is read from the channel, never the title: a Topic, VEVO or
    Official channel, or one named as the artist leading a title in these rows.
    """
    words = set(_words(query))
    wanted = words - _FILLER or words
    asked = _kinds(_DERIVED, query if isinstance(query, str) else "")
    facts = [(str(row.get("title") or ""), str(row.get("channel") or ""), row.get("duration")) for row in rows]
    artists = {"".join(_words(parts[0])) for parts in (_ARTIST_LEAD.split(title, maxsplit=1)
                                                       for title, _, _ in facts) if len(parts) > 1}
    judged = []
    for title, channel, seconds in facts:
        derived = bool((_kinds(_DERIVED, title) | _kinds(_DERIVED_CHANNEL, channel)) - asked
                       or (seconds and seconds <= _SHORT_SECONDS))
        official = bool(_OFFICIAL_CHANNEL.search(channel) or _artist(channel) in artists - {""})
        same = "" if _VERSION.search(title) else " ".join(_words(re.sub(r"[(\[].*?[)\]]", " ", title)))
        judged.append((title, channel, derived, official, same))
    taken = {same for _, _, derived, official, same in judged if official and not derived}
    keyed = []
    for index, (row, (title, channel, derived, official, same)) in enumerate(zip(rows, judged)):
        found = wanted & set(_words(title) + _words(channel))
        match = 0 if found == wanted else 1 if 2 * len(found) >= len(wanted) else 2 if found else 3
        if not derived and not official and same:
            derived = same in taken
            taken.add(same)
        keyed.append(((match, 2 if derived else 0 if official else 1, index), row))
    return [row for _, row in sorted(keyed, key=lambda item: item[0])]
