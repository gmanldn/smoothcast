"""Pure normalisers for untrusted catalogue fields, and the public identity they yield."""
from __future__ import annotations

from html.parser import HTMLParser
import re


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _summary(value):
    """Turn catalogue HTML into short plain text; it is never rendered as markup."""
    if not isinstance(value, str) or len(value) > 16000:
        return None
    parser = _PlainText()
    try:
        parser.feed(value)
        parser.close()
    except (ValueError, AssertionError):
        return None
    text = " ".join("".join(parser.parts).split())
    text = re.sub(r"(?i)https?://\S+", "", text)
    text = "".join(ch if ch.isprintable() else " " for ch in text).split()
    return " ".join(text)[:500] or None


def _genres(value):
    rows = value if isinstance(value, list) else [value]
    found = []
    for row in rows:
        if isinstance(row, str):
            text = " ".join(row.split())
            if 1 <= len(text) <= 40 and all(c.isprintable() and c not in "/\\@" for c in text):
                if text.casefold() not in {item.casefold() for item in found}:
                    found.append(text)
        if len(found) == 3:
            break
    return found


def series_score(provider, kind, value):
    """TVmaze's own average for a whole series, out of 10; None for any other source or kind."""
    if (provider != "TVmaze" or kind not in ("series", "episode")
            or type(value) not in (int, float) or not 0 < value <= 10):
        return None
    return round(float(value), 1) or None


def _imdb(value):
    return value if isinstance(value, str) and re.fullmatch(r"tt[0-9]{7,10}", value) else None


def canonical_identity(record):
    """Stable public identity, derived only from a catalogue ID or IMDb cross-ID."""
    if not isinstance(record, dict):
        return None
    provider, kind, provider_id = record.get("provider"), record.get("kind"), record.get("provider_id")
    if type(provider_id) is int and 0 < provider_id <= 2**53 - 1:
        if provider == "Apple" and kind == "film":
            return f"apple:movie:{provider_id}"
        if provider == "Apple" and kind == "music":
            return f"apple:song:{provider_id}"
        if provider == "Apple" and kind == "book":
            return f"apple:ebook:{provider_id}"
        if provider == "Apple" and kind == "audiobook":
            return f"apple:audiobook:{provider_id}"
        if provider == "TVmaze" and kind == "series":
            return f"tvmaze:show:{provider_id}"
        if provider == "TVmaze" and kind == "episode":
            season, episode = record.get("season"), record.get("episode")
            if type(season) is int and 0 <= season <= 99 and type(episode) is int and 1 <= episode <= 999:
                return f"tvmaze:episode:{provider_id}:s{season:02d}e{episode:03d}"
    imdb_id = _imdb(record.get("imdb_id"))
    return f"imdb:title:{imdb_id}" if imdb_id else None


def _normal(value) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold())) if isinstance(value, str) else ""


def _display(value) -> str | None:
    """Catalogue text made safe to show and to hand back to the catalogue."""
    if not isinstance(value, str):
        return None
    text = " ".join("".join(c if c.isprintable() and c not in "/\\@" else " " for c in value).split())
    text = re.sub(r":(?!\s)", " ", text)[:160].strip()
    return text or None
