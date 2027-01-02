"""Typo-tolerant external Find query helpers (#2070). Pure and GTK-free.

Terms are alphanumeric only (callers split on ``[^\\W_]+``), so a fuzzy clause can
never smuggle query syntax. Tolerance is one edit, and only for longer words, so
short terms stay exact and unrelated words do not match.
"""
from __future__ import annotations

import re
import time

from catalogue_fields import _normal

MIN_FUZZY_LEN = 5
_OPERATORS = {"and", "or", "not", "to"}
_FILLER = {"a", "an", "and", "in", "of", "on", "the", "to"}
_BRITISH = re.compile(r"(?<=\w{3})is(e|es|ed|er|ing|ation|ations)$")
_COPY_ACT = re.compile(r"\b(?:tribute|karaoke)\b", re.I)
_COPY_NOTE = re.compile(r"[(\[][^)\]]*\b(?:tribute|karaoke|cover|made famous by|originally performed|in the style of)\b", re.I)


def copy_of_another(query: str, title: str, creator: str) -> bool:
    """A declared tribute, karaoke or cover recording, unless the query asks for one."""
    return (not re.search(r"\b(?:tribute|karaoke|cover)\b", query, re.I)
            and bool(_COPY_ACT.search(creator) or _COPY_NOTE.search(title)))


def within_one_edit(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` differ by at most one insert, delete or substitution."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:]
    return a[i:] == b[i + 1:]


def term_matches(term: str, tokens: set[str]) -> bool:
    """Exact hit, or a one-edit hit when the term is long enough to be unambiguous."""
    if term in tokens:
        return True
    return len(term) >= MIN_FUZZY_LEN and any(
        len(t) >= MIN_FUZZY_LEN and within_one_edit(term, t) for t in tokens)


def count_matches(terms: set[str], tokens: set[str]) -> int:
    return sum(term_matches(term, tokens) for term in terms)


def archive_clause(field: str, term: str) -> str:
    """One Archive/Lucene clause; long terms use a fuzzy ``~1`` match, never an operator."""
    folded = term.casefold()
    if len(folded) >= MIN_FUZZY_LEN and folded.isalnum() and folded not in _OPERATORS:
        return f"{field}:{folded}~1"
    return f'{field}:"{term}"'


def split_year(text: str) -> tuple[str, str]:
    """``("Title", "2008")`` for "Title (2008)", as Find writes an identified film; else the text and ""."""
    dated = re.fullmatch(r"(\S.*?)\s*\(((?:19|20)\d\d)\)", text.strip())
    return (dated[1], dated[2]) if dated else (text, "")


def of_year(titles: list, year: str) -> list:
    """The titles released in ``year``, or all of them when none is: a wrong year hides nothing."""
    return [title for title in titles if year and title.year == year] or titles


def title_order(query: str, title: object) -> int:
    """Sort key: same title, every word in the title, a near title, some word, then no word."""
    wanted = set(re.findall(r"[^\W_]+", query.casefold()))
    identity = title_identity_rank(query, title)
    if identity == 2:
        return 0
    words = set(re.findall(r"[^\W_]+", title.casefold())) if isinstance(title, str) else set()
    if wanted and wanted <= words:
        return 1
    if identity:
        return 2
    return 4 if wanted and not wanted & words else 3


def title_identity_rank(query: object, title: object) -> int:
    """2: same normalised title; 1: possible edition/typo; 0: related only.

    This is lexical evidence, never a claim that a file contains the full work.
    Extra words (trailers, reviews, clips, news) do not establish identity.
    """
    if not isinstance(query, str) or not isinstance(title, str):
        return 0
    wanted = re.findall(r"[^\W_]+", query.casefold())
    actual = re.findall(r"[^\W_]+", title.casefold())
    if not wanted or not actual:
        return 0
    if wanted == actual:
        return 2
    if split_year(query)[1] and wanted[:-1] == actual:
        return 1   # "Title (2008)": only a bracketed year is surely not part of the name
    if (len(actual) == len(wanted) + 1
            and re.fullmatch(r"(?:18|19|20)\d{2}", actual[-1])):
        actual = actual[:-1]
        if wanted == actual:
            return 1
    differences = [(a, b) for a, b in zip(wanted, actual) if a != b] if len(wanted) == len(actual) else []
    if len(differences) == 1:
        a, b = differences[0]
        if term_matches(a, {b}):
            return 1
    # Never compare with both years removed: "Title (1999)" is not "The Title (2003)".
    return int(_same_name(query, title) or _same_name(split_year(query)[0], title)
               or _same_name(query, re.sub(r"\W+(?:18|19|20)\d{2}\W*$", "", title)))


def _spellings(text: str) -> list[list[str]]:
    """A title's words as typed, without apostrophes, and with hyphenated words joined; no leading article."""
    plain = re.sub(r"(?<=\w)['\u2019](?=\w)", "", text.casefold())
    joined = re.sub(r"(?<=[^\W\d_])[-\u2010\u2011](?=\w)", "", plain)
    found = [re.findall(r"[^\W_]+", value) for value in (text.casefold(), plain, joined)]
    return [words[1:] if words[:1] in (["a"], ["an"], ["the"]) and set(words[1:]) - _FILLER else words
            for words in found]


def _same_name(query: str, title: str) -> bool:
    """The whole name in another spelling: article, apostrophe, hyphen or one joined word. Never part of a name."""
    return any(a == b or "".join(a) == "".join(b) and (a in _joined_once(b) or b in _joined_once(a))
               for a in _spellings(query) for b in _spellings(title) if a and b)


def _phrase(needle: list[str], haystack: list[str]) -> bool:
    return bool(needle) and any(haystack[i:i + len(needle)] == needle
                                for i in range(len(haystack) - len(needle) + 1))


def _joined_once(words: list[str]):
    for i, (left, right) in enumerate(zip(words, words[1:])):
        if (left.isalpha() and right.isalpha() and min(len(left), len(right)) >= 2
                and len(left) + len(right) >= 6):
            yield words[:i] + [left + right] + words[i + 2:]


def title_relevance_rank(query: object, title: object) -> int:
    """Find-only relevance: exact (2), ordered phrase or spelling variant (1).

    Allow one adjacent alphabetic join/split and internal apostrophe changes.
    This is never work identity or evidence of downloadable media availability.
    """
    if (not isinstance(query, str) or not isinstance(title, str)
            or not 0 < len(query) <= 200 or not 0 < len(title) <= 200):
        return 0
    wanted = re.findall(r"[^\W_]+", query.casefold())
    actual = re.findall(r"[^\W_]+", title.casefold())
    if not wanted or not actual:
        return 0
    if wanted == actual:
        return 2
    if _phrase(wanted, actual):
        return 1

    def words(value):
        return re.findall(r"[^\W_]+", re.sub(r"(?<=\w)['’](?=\w)", "", value.casefold()))

    wanted, actual = words(query), words(title)
    # Ignore a leading definite article only for a nontrivial title.
    if wanted[:1] == ["the"] and len("".join(wanted[1:])) >= 6:
        wanted = wanted[1:]
    if _phrase(wanted, actual):
        return 1
    if any(_phrase(variant, actual) for variant in _joined_once(wanted)):
        return 1
    if any(_phrase(wanted, variant) for variant in _joined_once(actual)):
        return 1
    return 0


def release_mark(row, year, this_year=None):
    """``{"unreleased": True}`` for a later year or a store date still to come."""
    later = (year or 0) > (this_year or time.gmtime().tm_year)
    return {"unreleased": True} if later or row.get("unreleased") is True else {}


def unreleased_last(works: list) -> list:
    """``works`` with films not out yet after the other films, keeping every other order (#10295)."""
    films = [work for work in works if work.get("kind") == "film"]
    films.sort(key=lambda work: work.get("unreleased") is True)
    ordered = iter(films)
    return [next(ordered) if work.get("kind") == "film" else work for work in works]


def work_order(rows, query: str = ""):
    """Sort key for recognised works (#9016): unreleased last, then title match,
    then the better-known film (Wikidata sitelinks, where the reply carried them).
    Music lists declared copies last and earlier releases first (#9188): a cover
    never predates its original. Books come before audiobooks that have no book
    here (#10604). Other kinds list newest first."""
    known: dict[tuple[str, object], int] = {}
    for row in rows:
        if isinstance(row, dict) and type(row.get("sitelinks")) is int and isinstance(row.get("title"), str):
            edition = (_normal(row["title"]), row.get("year"))
            known[edition] = max(row["sitelinks"], known.get(edition, 0))

    def key(work):
        title = _normal(work["title"])
        links = known.get((title, work.get("year")), 0) if work["kind"] == "film" else 0
        music = work["kind"] == "music"
        copy = music and copy_of_another(query, work["title"], work.get("artist") or "")
        released = work.get("year", 9999) if music else -work.get("year", 0)
        return (work.get("unreleased", False), copy or work.get("format") == "audiobook", -work["match_rank"],
                -links, released, title, _normal(work.get("artist") or work.get("author")), work.get("identity_id", ""))

    return key


def _work_words(value: str) -> list[str]:
    """Words with initials joined ("B.I.G." is "big") and one -ise/-ize spelling."""
    return [_BRITISH.sub(r"iz\1", word)
            for word in join_initials(re.findall(r"[^\W_]+", value.casefold()))]


def join_initials(words: list[str]) -> list[str]:
    """Runs of single letters are one word: "b", "i", "g" is "big", not three hits."""
    joined, initials = [], ""
    for word in [*words, ""]:
        if len(word) == 1 and word.isalpha():
            initials += word
            continue
        if initials:
            joined.append(initials)
            initials = ""
        if word:
            joined.append(word)
    return joined


def names_work(query: str, title: str, creator: str, about: str = "") -> bool:
    """True when ``query`` names this work by its whole title plus words about it.

    "big hypnotise" is Hypnotize by The Notorious B.I.G.; edition notes in brackets
    are not part of the title. Words found only in the description ("strike running
    grave") count for titles of two or more words, never a single common one.
    """
    heading = set(_work_words(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title))) - _FILLER
    named = set(_work_words(query)) - _FILLER
    if not heading or not heading <= named:
        return False
    known = set(_work_words(creator))
    if len(heading) > 1:  # short words such as "uk" appear in almost any description
        known |= {word for word in _work_words(about) if len(word) > 3}
    return named - heading <= known


def listed_once(works: list[dict]) -> list[dict]:
    """A store lists one song or book under several IDs: rows that read alike are one.

    Films and shows stay distinct by catalogue ID.
    """
    once: dict[object, dict] = {}
    for index, work in enumerate(works):
        key: object = index
        if work["kind"] in ("music", "book"):
            creator = work.get("artist") or work.get("author") or ""
            key = (work["title"].casefold(), work.get("year"), creator.casefold())
        once.setdefault(key, work)
    return list(once.values())
