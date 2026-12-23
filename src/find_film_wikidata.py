"""Film titles from Wikidata full-text search when Apple lists none (#8802).

Apple's movie search can answer with an empty list for every query. One bounded
request returns titles and descriptions, and matches words such as a director's
name that are not part of the title. Titles only: no availability claim.
"""
from __future__ import annotations

import difflib
import re
from urllib.parse import urlencode

import task_runtime

_FILM = "haswbstatement:P31=Q11424"
_DESCRIBED = re.compile(r"((?:18|19|20|21)\d{2})\b.*\bfilm\b")
_ADULT = re.compile(r"\b(?:porn\w*|erotic)\b", re.IGNORECASE)


_PAIR_SECONDS = 8.0  # longer than any one bounded read
_FILLER = {"a", "an", "and", "in", "of", "on", "the", "to"}


def url(text: str, language: str = "en") -> str:
    return "https://www.wikidata.org/w/api.php?" + urlencode({
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{text} {_FILM}", "gsrlimit": "20", "prop": "entityterms",
        "wbetterms": "label|description", "wbetlanguage": language})


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", value.casefold())


def _pages(data) -> dict:
    query = data.get("query") if isinstance(data, dict) else None
    pages = query.get("pages") if isinstance(query, dict) else None
    return pages if isinstance(pages, dict) else {}


def _both(first, second) -> tuple:
    """Run two reads together: each costs about a second through the sandbox."""
    done = []
    runtime = task_runtime.shared()
    # A runtime-owned thread, not a pool slot: this already runs inside one.
    thread = runtime.spawn_daemon("find-film-read", runtime.scope(), lambda _: done.append(second()),
                                  thread_name="find-film-read")
    one = first()
    if thread is None:  # the runtime is shutting down
        return one, second()
    thread.join(_PAIR_SECONDS)
    return one, done[0] if done else None


def _search(text: str, fetch) -> dict:
    """English titles, plus those Wikidata stores only as "all languages"."""
    pages, shared = map(_pages, _both(lambda: fetch(url(text)),
                                      lambda: fetch(url(text, "mul"))))
    for key, page in pages.items():
        if isinstance(page, dict) and not (page.get("entityterms") or {}).get("label"):
            label = ((shared.get(key) or {}).get("entityterms") or {}).get("label")
            if label:
                page.setdefault("entityterms", {})["label"] = label
    return pages


def _close(word: str, other: str) -> bool:
    """The same word, or one long enough to judge that differs by a typing slip."""
    return word == other or (len(word) > 2 and difflib.SequenceMatcher(
        None, word, other).ratio() >= 0.75)


def _rows(pages: dict, wanted: list[str], same=str.__eq__) -> list[dict]:
    ranked, named = [], set(wanted) - _FILLER or set(wanted)
    for page in pages.values():
        terms = page.get("entityterms") if isinstance(page, dict) else None
        if not isinstance(terms, dict):
            continue
        title = next(iter(terms.get("label") or []), None)
        description = next(iter(terms.get("description") or []), None)
        if not isinstance(title, str) or not isinstance(description, str):
            continue
        year = _DESCRIBED.match(description)
        title = " ".join(title.split())[:160]
        # The title itself must carry the search; other words may name people.
        if (not year or not title.isprintable() or _ADULT.search(description)
                or sum(any(same(word, other) for other in _words(title))
                       for word in named) < min(2, len(named))):
            continue
        index = page.get("index")
        ranked.append((index if type(index) is int else len(pages), {
            "kind": "film", "title": title, "year": int(year[1]),
            "provider": "Wikidata", "query_match": True}))
    return [row for _, row in sorted(ranked, key=lambda pair: pair[0])]


def find_films(name: str, fetch, cancelled) -> list[dict]:
    wanted = _words(name)
    if not wanted:
        return []
    rows = _rows(_search(" ".join(wanted), fetch), wanted)
    if rows or cancelled():
        return rows
    # A trailing actor's name may not be indexed: try without the last word,
    # and at the same time near spellings of the longer words.
    fuzzy = " ".join(word + "~" if len(word) > 2 and word not in _FILLER else word
                     for word in wanted)

    def shortened():
        return _rows(_search(" ".join(wanted[:-1]), fetch), wanted) if len(wanted) > 2 else []

    def near():
        return _rows(_search(fuzzy, fetch), wanted, _close)

    rows, close = _both(shortened, near)
    close = close or []
    if rows:
        return rows
    # A plain misspelling of one title should name that title alone.
    typed = [word for word in wanted if word not in _FILLER]
    whole = [row for row in close if len(found := [
        word for word in _words(row["title"]) if word not in _FILLER]) == len(typed)
        and all(map(_close, typed, found))]
    return whole or close
