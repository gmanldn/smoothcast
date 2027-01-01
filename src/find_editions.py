"""How a book, its audiobook and its TV series belong together in Find (#10604).

Pure: no I/O. Every link needs catalogue evidence. An audiobook is an edition of
a book with the same title by the same author. A TV series belongs to a book when
the series' own summary names the book's author and either both share a title or
the book's description names the series. Anything else stays unlinked.
"""
from __future__ import annotations

from collections import Counter
from html import unescape
import re

from catalogue_fields import _normal, canonical_identity
import find_query

MAX_BOOKS = 20
MAX_ALONE = 5
# What a store adds to an audiobook's title: "(Unabridged)", ": Harry Bosch Series, Book 1", ": Special Edition".
_SPOKEN = re.compile(r"\s*[(\[](?:un)?abridged[^)\]]*[)\]]", re.I)
_VOLUME = re.compile(r":\s(?:[^:]*\bbook \d{1,3}|special edition)$", re.I)


def _names(needle, haystack) -> bool:
    """Whole words only: the author "Lee" is not in "sleep"."""
    needle = _normal(needle)
    return bool(needle) and f" {needle} " in f" {_normal(haystack)} "


def subject_terms(about, *, title="", creator="", maximum=2, asked=""):
    """Bounded repeated proper-name hints from a matched book's description, typed words first."""
    if not isinstance(about, str) or not about or type(maximum) is not int or not 1 <= maximum <= 3:
        return []
    plain = unescape(re.sub(r"<[^>]*>", " ", about))
    excluded = set(_normal(f"{title} {creator}").split())
    words = [word for word in re.findall(r"\b[A-Z][a-z]{3,}\b", plain)
             if word.casefold() not in excluded]
    counts = Counter(word.casefold() for word in words)
    display = {word.casefold(): word for word in words}
    typed = set(_normal(asked).split())
    ranked = sorted((word for word, count in counts.items() if count >= 2),
                    key=lambda word: (word not in typed, -counts[word], -len(word), word))
    return [display[word] for word in ranked[:maximum]]


def series_hint(query, books) -> list:
    """The one series name to ask the TV catalogue about: a typed one, else the best match's own."""
    typed, hints = set(_normal(query).split()), []
    for book in books:
        if book.get("query_match") is True and book.get("kind") != "audiobook":
            hints += subject_terms(book.get("about"), title=book.get("title", ""), creator=book.get("author", ""),
                                   maximum=1, asked=query)
    return next(([hint] for hint in hints if _normal(hint) in typed), hints[:1])


def book_supports_show_alias(book, show, alias) -> bool:
    """Require two reviewed catalogues to support the same book-series link."""
    if (not isinstance(book, dict) or not isinstance(show, dict)
            or book.get("kind") != "book" or book.get("provider") != "Apple"
            or show.get("kind") != "series" or show.get("provider") != "TVmaze"
            or book.get("query_match") is not True
            or not canonical_identity(book) or not canonical_identity(show)):
        return False
    about, summary = book.get("about"), show.get("description")
    author, title = book.get("author"), show.get("title")
    if not all(isinstance(value, str) and value for value in (summary, author, title, alias)):
        return False
    if title.casefold() != alias.casefold() or not _names(author, summary):
        return False
    return _normal(book.get("title")) == _normal(title) or (_names(alias, about) and _names(alias, summary))


def link_series(books, shows, alias="") -> None:
    """Write the supported series' identities on each book, as ``adapted_as``."""
    for book in books:
        named = {_normal(book.get("title")), _normal(alias)}
        linked = [canonical_identity(show) for show in shows
                  if _normal(show.get("title")) in named and book_supports_show_alias(book, show, show["title"])]
        if linked:
            book["adapted_as"] = list(dict.fromkeys(linked))


def by_author(query, title, creator, about) -> bool:
    """The query is this author's whole name plus words of the title or description."""
    filler = find_query._FILLER
    asked = set(find_query._work_words(query)) - filler
    author = set(find_query._work_words(creator)) - filler
    rest = asked - author
    if len(author) < 2 or not author <= asked or not rest or min(map(len, rest)) <= 3:
        return False
    return rest <= set(find_query._work_words(f"{title} {about}"))


def near_titles(query, rows) -> list:
    """Rows one typing slip away, for a query that matched no title as typed."""
    return [{**row, "query_match": True} for row in rows
            if find_query.title_identity_rank(query, row.get("title")) == 1]


def with_audiobooks(books, spoken) -> list:
    """Put each audiobook on its book; one without a listed book stays a row of its own."""
    shelf, alone, taken = [dict(book) for book in books], [], set()
    for audio in spoken:
        key = (_normal(_VOLUME.sub("", _SPOKEN.sub("", audio["title"]))), _normal(audio.get("author")))
        same = [book for book in shelf if (_normal(book.get("title")), _normal(book.get("author"))) == key]
        if not same:
            alone.append(audio)
        elif key not in taken:
            taken.add(key)
            years = [book.get("year") for book in same]
            year = audio.get("year") if audio.get("year") in years else years[0]
            for book in same:
                if book.get("year") == year:   # a store repeats one book under several ids
                    book["audiobook"] = {name: audio.get(name) for name in (
                        "kind", "provider", "provider_id", "title", "year", "catalogue_url")}
    # Neither list may crowd the other out of the one shelf; a book with an audiobook is cut last.
    shelf.sort(key=lambda book: "audiobook" not in book)
    return (shelf[:max(MAX_BOOKS - MAX_ALONE, MAX_BOOKS - len(alone))]
            + alone[:max(MAX_ALONE, MAX_BOOKS - len(shelf))])


def projected(row, page) -> dict:
    """The reader's fields of one candidate; ``page`` checks a catalogue address against its identity."""
    out = {"format": "audiobook"} if row.get("kind") == "audiobook" else {}
    audio = row.get("audiobook")
    identity = canonical_identity(audio)
    if identity and identity.startswith("apple:audiobook:"):
        facts = {"identity_id": identity, "title": audio["title"]}
        if type(audio.get("year")) is int:
            facts["year"] = audio["year"]
        if address := page(identity, audio.get("catalogue_url")):
            facts["catalogue_url"] = address
        out["audiobook"] = facts
    if series := [one for one in row.get("adapted_as") or [] if isinstance(one, str)][:5]:
        out["adapted_as"] = series
    return out
