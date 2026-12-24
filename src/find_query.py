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
    if (len(actual) == len(wanted) + 1
            and re.fullmatch(r"(?:18|19|20)\d{2}", actual[-1])):
        actual = actual[:-1]
        if wanted == actual:
            return 1
    if len(wanted) != len(actual):
        return 0
    differences = [(a, b) for a, b in zip(wanted, actual) if a != b]
    if len(differences) == 1:
        a, b = differences[0]
        if term_matches(a, {b}):
            return 1
    return 0


def release_mark(row, year, this_year=None):
    """``{"unreleased": True}`` for a later year or a store date still to come."""
    later = (year or 0) > (this_year or time.gmtime().tm_year)
    return {"unreleased": True} if later or row.get("unreleased") is True else {}


def work_order(rows):
    """Sort key for recognised works (#9016): unreleased last, then title match,
    then the better-known film (Wikidata sitelinks, where the reply carried them)."""
    known = {}
    for row in rows:
        if isinstance(row, dict) and type(row.get("sitelinks")) is int and isinstance(row.get("title"), str):
            edition = (_normal(row["title"]), row.get("year"))
            known[edition] = max(row["sitelinks"], known.get(edition, 0))

    def key(work):
        title = _normal(work["title"])
        links = known.get((title, work.get("year")), 0) if work["kind"] == "film" else 0
        return (work.get("unreleased", False), -work["match_rank"], -links, -work.get("year", 0),
                title, _normal(work.get("artist") or work.get("author")), work.get("identity_id", ""))

    return key
