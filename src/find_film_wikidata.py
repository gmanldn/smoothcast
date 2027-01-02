"""Film titles from Wikidata full-text search when Apple lists none (#8802).

Apple's movie search can answer with an empty list for every query. One bounded
request returns titles and descriptions, and matches words such as a director's
name that are not part of the title. Titles only: no availability claim.
"""
from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlencode

import find_query
import task_runtime

_FILM = "haswbstatement:P31=Q11424"
_HUMAN = "haswbstatement:P31=Q5"
_QID = re.compile(r"Q[1-9]\d{0,11}")
_DESCRIBED = re.compile(r"((?:18|19|20|21)\d{2})\b.*\bfilm\b")
_ADULT = re.compile(r"\b(?:porn\w*|erotic)\b", re.IGNORECASE)


_PAIR_SECONDS = 8.0  # longer than any one bounded read
_CAST_SLOTS = threading.BoundedSemaphore(2)
_FILLER = {"a", "an", "and", "in", "of", "on", "the", "to"}


def _query_url(search: str, language: str = "en") -> str:
    return "https://www.wikidata.org/w/api.php?" + urlencode({
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": search, "gsrlimit": "20", "prop": "entityterms|pageprops", "ppprop": "wb-sitelinks",
        "wbetterms": "label|description", "wbetlanguage": language})


def url(text: str, language: str = "en") -> str:
    return _query_url(f"{text} {_FILM}", language)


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


def _term(terms, field):
    values = terms.get(field) if isinstance(terms, dict) else None
    first = values[0] if isinstance(values, list) and values else None
    return first if isinstance(first, str) and first.strip() else None


def _merge_pages(primary: dict, shared: dict) -> dict:
    """Union independent language observations without mutating provider data."""
    pages = {}
    for key in dict.fromkeys((*primary, *shared)):
        first, second = primary.get(key), shared.get(key)
        first = first if isinstance(first, dict) else {}
        second = second if isinstance(second, dict) else {}
        if not first and not second:
            continue
        # Never borrow terms across conflicting entity identities.
        if first.get("title") and second.get("title") and first["title"] != second["title"]:
            second = {}
        page = dict(first or second)
        terms = {}
        for field in ("label", "description"):
            value = _term(first.get("entityterms"), field) or _term(second.get("entityterms"), field)
            if value is not None:
                terms[field] = [value]
        page["entityterms"] = terms
        pages[key] = page
    return pages


def _search(text: str, fetch) -> dict:
    """English titles, plus those Wikidata stores only as "all languages"."""
    pages, shared = map(_pages, _both(lambda: fetch(url(text)),
                                      lambda: fetch(url(text, "mul"))))
    return _merge_pages(pages, shared)


def _close(word: str, other: str) -> bool:
    """The same word, or one long enough to judge that differs by a typing slip."""
    import difflib
    return word == other or (len(word) > 2 and difflib.SequenceMatcher(
        None, word, other).ratio() >= 0.75)


def _names_film(named: set, title: str, description: str, same) -> bool:
    """The title carries the search, or the whole title plus words that describe it."""
    heading = find_query.join_initials(_words(title))
    found = {word for word in named if any(same(word, other) for other in heading)}
    if len(found) >= min(2, len(named)):
        return True
    # #dogma: "dogma kevin smith" is a one-word title and its director.
    title_words = set(heading) - _FILLER
    described = set(_words(description))
    return bool(found and title_words
                and all(any(same(word, other) for word in found) for other in title_words)
                and all(word in described for word in named - found))


def _rows(pages: dict, wanted: list[str], same=str.__eq__) -> list[dict]:
    typed = set(find_query.join_initials(wanted))
    ranked, named = [], typed - _FILLER or typed
    for page in pages.values():
        terms = page.get("entityterms") if isinstance(page, dict) else None
        if not isinstance(terms, dict):
            continue
        title = _term(terms, "label")
        description = _term(terms, "description")
        if not isinstance(title, str) or not isinstance(description, str):
            continue
        year = _DESCRIBED.match(description)
        title = " ".join(title.split())[:160]
        if (not year or not title or not title.isprintable() or _ADULT.search(description)
                or not _names_film(named, title, description, same)):
            continue
        index = page.get("index")
        row = {"kind": "film", "title": title, "year": int(year[1]),
               "provider": "Wikidata", "query_match": True}
        props = page.get("pageprops")
        links = props.get("wb-sitelinks") if isinstance(props, dict) else None
        if isinstance(links, str) and re.fullmatch(r"\d{1,6}", links):
            row["sitelinks"] = int(links)  # #9016: how widely known the work is
        if isinstance(page.get("title"), str) and _QID.fullmatch(page["title"]):
            row["wikidata_id"] = page["title"]  # #10295: asks for the exact release date
        ranked.append((index if type(index) is int else len(pages), row))
    return [row for _, row in sorted(ranked, key=lambda pair: pair[0])]


def _person(pages: dict, wanted: list[str]) -> tuple[str, str] | None:
    """Resolve a unique full name; do not guess from a partial name or a tie."""
    candidates = {}
    for page in pages.values():
        if not isinstance(page, dict):
            continue
        qid, terms = page.get("title"), page.get("entityterms")
        if not isinstance(qid, str) or not _QID.fullmatch(qid) or not isinstance(terms, dict):
            continue
        labels = terms.get("label")
        label = labels[0] if isinstance(labels, list) and labels else None
        if not isinstance(label, str) or not label.isprintable() or len(label) > 160:
            continue
        found = _words(label)
        if len(found) != len(wanted):
            continue
        differences = [(a, b) for a, b in zip(wanted, found) if a != b]
        if len(differences) > 1:
            continue
        if differences and not all(min(len(a), len(b)) >= 4 and _close(a, b)
                                   for a, b in differences):
            continue
        candidates[qid] = (len(differences), label)
    if not candidates:
        return None
    best = min(score for score, _ in candidates.values())
    matches = [(qid, label) for qid, (score, label) in candidates.items() if score == best]
    return matches[0] if len(matches) == 1 else None


def _cast_films(wanted: list[str], fetch, cancelled) -> list[dict]:
    """Metadata-only reverse cast lookup, after a positively resolved human."""
    if not 2 <= len(wanted) <= 3 or not all(len(word) >= 2 for word in wanted) or cancelled():
        return []
    name = " ".join(word + "~" if len(word) >= 4 else word for word in wanted)
    resolved = _person(_pages(fetch(_query_url(f"{name} {_HUMAN}"))), wanted)
    if resolved is None or cancelled():
        return []
    qid, label = resolved
    # The fixed statement filter is provider evidence of a cast relationship.
    search = f"{_FILM} haswbstatement:P161={qid}"
    pages, shared = map(_pages, _both(lambda: fetch(_query_url(search)),
                                      lambda: fetch(_query_url(search, "mul"))))
    if cancelled():
        return []
    rows = _rows(_merge_pages(pages, shared), [])
    for row in rows:
        row["matched_person"] = label
    return rows[:20]


class CastLookup:
    """One bounded speculative person lookup; never hold up an exact Apple hit."""

    def __init__(self, name, fetch, cancelled):
        self._done = threading.Event()
        self._stop = threading.Event()
        self._rows = []
        self._cancelled = cancelled
        wanted = _words(name)
        if (not 2 <= len(wanted) <= 3 or not all(len(word) >= 2 for word in wanted)
                or cancelled() or not _CAST_SLOTS.acquire(blocking=False)):
            self._done.set()
            return
        runtime = task_runtime.shared()

        def stopped():
            return self._stop.is_set() or cancelled()

        def work(scope):
            try:
                def read(url):
                    return None if scope.cancelled or stopped() else fetch(url)
                self._rows = _cast_films(wanted, read, lambda: scope.cancelled or stopped())
            finally:
                self._done.set()
                _CAST_SLOTS.release()

        try:
            # run_after_cancel ensures the acquired slot is released on a
            # cancellation race before the worker enters its own finally.
            thread = runtime.spawn_daemon("find-person", runtime.scope(), work,
                                          thread_name="find-person", run_after_cancel=True)
        except BaseException:  # noqa: BLE001 - release the acquired slot, then re-raise
            _CAST_SLOTS.release()
            raise
        if thread is None:
            _CAST_SLOTS.release()
            self._done.set()

    def ready(self):
        return self._rows if self._done.is_set() and not self._cancelled() else []

    def take(self):
        end = time.monotonic() + _PAIR_SECONDS
        while not self._done.is_set() and not self._cancelled():
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            self._done.wait(min(0.05, remaining))
        return self.ready()

    def close(self):
        self._stop.set()


def find_films(name: str, fetch, cancelled, *, cast_lookup=None) -> list[dict]:
    wanted = _words(name)
    if not wanted:
        return []
    own_lookup = cast_lookup is None
    cast_lookup = cast_lookup or CastLookup(name, fetch, cancelled)
    try:
        # A verified actor may already be available from the concurrent Apple
        # phase. Otherwise keep the direct title lookup running alongside it.
        cast = cast_lookup.ready()
        if cast and not own_lookup:
            return cast
        pages = _search(" ".join(wanted), fetch)
        if cancelled():
            return []
        rows = _rows(pages, wanted)
        if rows:
            return rows
        cast = cast_lookup.take()
        if cast or cancelled():
            return cast
    finally:
        if own_lookup:
            cast_lookup.close()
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
