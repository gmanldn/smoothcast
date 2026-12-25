"""Resumable "keep searching" passes over the reviewed magnet sources (Refs #9183).

A first Find answer verifies only the best few candidates. Each further pass walks
the same reviewed catalogue pages, in order, from where the last one stopped, so
every listed item is eventually checked. Words
are searched exactly, title matches first, with fuzzy words only when exact finds
nothing. A page over the byte limit is asked for again in smaller pieces and is
never an outage. Passes keep the normal deadline, single
search slot, provider cooldown, licence filter and torrent validation. State is
per normalised query and policy, short-lived and bounded; no search is persisted.
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from urllib.parse import quote, urlencode

import find_query
import find_schema
import guest_messages
import magnet_catalogue

TTL = 1800.0
MAX_SESSIONS = 8
ACTIVE_SECONDS = 90.0   # longer than a caller's retry wait plus one pass
MAX_ROWS = 1000          # accumulated answer rows per query
MAX_PAGES = 100          # catalogue pages per source and query
PASS_PAGES = 3           # page reads per source in one pass
MAX_FAILED_IN_A_ROW = 3  # stop a pass rather than hammer a failing source
ATTEMPTS = 2             # reads of one torrent before it is counted as unreadable
RESERVE = 7.0            # never start a read which the pass deadline would cut short
TORRENT_READS = 3        # torrents read side by side per source; the runtime lane holds both sources
ARCHIVES = ("archive", "archive_texts")
PAGE_SIZES = (30, 15, 5, 1)  # each divides the one before, so an offset stays on a page boundary
STAGES = (("title", ("title",), False), ("all", None, False), ("fuzzy", None, True))


@dataclass
class Cursor:
    offset: int = 0                              # listed items already read in this stage
    rows: int = PAGE_SIZES[0]                    # current page size
    fit: int = PAGE_SIZES[0]                     # largest page this walk has found to fit
    lean: bool = False                           # page asked for without descriptions
    stage: int = 0                               # index into STAGES
    matched: bool = False                        # an exact search has listed something usable
    held: bool = False                           # exact stages done; waiting one pass before fuzzy
    pending: list = field(default_factory=list)  # listed, not yet verified
    total: int | None = None
    seen: set = field(default_factory=set)       # archive identifiers already dealt with
    retries: dict = field(default_factory=dict)
    empty: int = 0
    failed: int = 0
    too_large: int = 0                           # torrents refused by the download size limit
    state: str = "more"                          # more, exhausted, incomplete, capped


class Session:
    def __init__(self, now: float):
        self.cursors = {name: Cursor() for name in ARCHIVES}
        self.rows: dict[str, dict] = {}
        self.films_done = False
        self.finished = False  # the last answer said there is nothing more to ask for
        self.used = now


_SESSIONS: OrderedDict[tuple, Session] = OrderedDict()
_LOCK = threading.Lock()
MAX_PAGE_FITS = 64
_PAGE_FITS: OrderedDict[str, int] = OrderedDict()  # listing query -> page size which fitted


def clear() -> None:
    with _LOCK:
        _SESSIONS.clear()
        _PAGE_FITS.clear()


def session_for(key: tuple, create, *, clock=time.monotonic) -> Session | None:
    """This query's session, or None while every place belongs to a search still being walked.

    Dropping a walked session would restart it from the first page on its next pass,
    which reads as progress, so its caller would never stop.
    """
    with _LOCK:
        now = clock()
        session = _SESSIONS.get(key)
        if session is None or now - session.used >= TTL:
            if session is None and len(_SESSIONS) >= MAX_SESSIONS:
                spare = next((old for old, held in _SESSIONS.items()
                              if held.finished or now - held.used >= ACTIVE_SECONDS), None)
                if spare is None:
                    return None
                del _SESSIONS[spare]
            session = _SESSIONS[key] = create(now)
        session.used = now
        _SESSIONS.move_to_end(key)
        return session


class _OutOfTime(Exception):
    """No time left to ask for a smaller page; the cursor remembers the size."""


def read_page(links, launcher, curl, params, at: Cursor, cancelled, limit):
    """Read the listing page at ``at.offset``, shrinking it until it fits the byte limit.

    Returns (rows, total, items consumed). rows is None when even one item without
    its description is too big: that item is skipped so the walk still advances.
    """
    words = dict(params)["q"]  # page weight depends on the words and fields, so remember per query
    with _LOCK:
        known = _PAGE_FITS.get(words)
    if known is not None and known < at.rows:  # sizes divide each other: the offset stays aligned
        at.rows, at.fit = known, max(known, PAGE_SIZES[-2])
    shrunk = False
    while True:
        size = at.rows
        query = [(key, str(size) if key == "rows" else value) for key, value in params
                 if not (at.lean and (key, value) == ("fl[]", "description"))]
        if at.offset:
            query.append(("page", str(at.offset // size + 1)))
        try:
            listed, total = links._archive_page(links._archive_fetch(
                launcher, curl, "https://archive.org/advancedsearch.php?" + urlencode(query),
                links.SEARCH_OUTPUT_LIMIT, cancelled, limit))
            if shrunk:
                with _LOCK:
                    _PAGE_FITS[words] = max(size, PAGE_SIZES[-2])
                    _PAGE_FITS.move_to_end(words)
                    while len(_PAGE_FITS) > MAX_PAGE_FITS:
                        _PAGE_FITS.popitem(last=False)
            return listed, total, size
        except links.OversizedResponse:
            shrunk = True
            smaller = next((step for step in PAGE_SIZES if step < size), None)
            if smaller:  # remembered, but one heavy item must not drop the walk to single rows
                at.rows, at.fit = smaller, max(smaller, PAGE_SIZES[-2])
            elif not at.lean:
                at.lean = True
            else:
                return None, None, size
            if limit - time.monotonic() < 1:
                raise _OutOfTime from None


def _advance(at: Cursor, size: int) -> None:
    at.offset += size
    # Past the heavy item: the biggest page which starts here, descriptions again.
    at.rows, at.lean = next(
        step for step in PAGE_SIZES if step <= at.fit and not at.offset % step), False


def first_listing(links, launcher, curl, text, cancelled, deadline, *, reserve, pages, texts=False):
    """A first answer's catalogue rows: title words, then every field, then fuzzy words.

    Each wider search runs only if the one before lists nothing usable. Title pages
    are small and leave time to read torrents. When they answer without filling
    the candidate list, the source is partial; the continuation passes walk the
    wider searches either way.
    Returns (rows, partial, failure). Only an outage is a failure.
    """
    stages = [links._archive_query_params(text, texts=texts, fuzzy=fuzzy,
                                          **({"fields": fields} if fields else {}))
              for _, fields, fuzzy in STAGES]
    for stage, params in enumerate(stages):
        if stage > 1 and params == stages[1]:
            continue
        at, rows, total, partial, failure = Cursor(), [], None, False, None
        while at.offset < pages * PAGE_SIZES[0]:
            if at.offset:
                if total is None or total <= at.offset:
                    break
                if deadline - time.monotonic() < reserve:
                    partial = True
                    break
            if cancelled():
                raise links.LinkError(403, guest_messages.ACCESS_REMOVED)
            try:
                listed, count, size = read_page(links, launcher, curl, params, at, cancelled,
                                                deadline - reserve if at.offset else deadline)
            except _OutOfTime:
                partial = True
                break
            except links.LinkError as exc:
                if not at.offset or exc.status not in (502, 503, 504):
                    raise
                partial, failure = True, exc
                break
            total = count if total is None else total
            if listed is None:
                partial = True
            elif not listed:
                partial = partial or bool(at.offset)
                break
            else:
                rows.extend(listed)
            _advance(at, size)
        if total is not None:  # books report only the pages they set out to read
            partial = partial or len(rows) < (min(total, pages * PAGE_SIZES[0]) if texts else total)
        usable = links._rank_archive_candidates(rows, text)
        if not stage and 0 < len(usable) < links.ARCHIVE_CANDIDATE_LIMIT:
            partial = True  # wider searches could add candidates: left to the continuation
        if usable or (partial and stage):
            break
    return rows, partial, failure


def read_torrents(links, launcher, curl, batch, cancelled, limit) -> list[tuple]:
    """Read one small batch side by side: (candidate, data, error) in batch order.

    Every read has finished before this returns, so none outlives the search slot.
    """
    runtime = links.task_runtime.shared()
    scope = runtime.scope(deadline=links.SEARCH_SECONDS)

    def read(candidate, worker):
        name = quote(candidate["archive_id"], safe="")
        try:
            return links._archive_fetch(
                launcher, curl, f"https://archive.org/download/{name}/{name}_archive.torrent",
                2 * 1024**2, lambda: worker.cancelled or cancelled(), limit), None
        except Exception as exc:  # noqa: BLE001 - re-raised or classified in batch order
            return None, exc

    try:
        futures = [runtime.submit("archive_reads", scope, partial(read, candidate)) for candidate in batch]
        outcomes = []
        for candidate, future in zip(batch, futures):
            answer = None if future is None else future.result()
            data, error = answer or (None, links.LinkError(503, "Magnet search worker unavailable."))
            outcomes.append((candidate, data, error))
        return outcomes
    finally:
        scope.cancel()


def archive_pass(links, session: Session, provider: str, launcher: str, curl: str, text: str,
                 cancelled, limit: float):
    """Verify as many further candidates of one Archive catalogue as fit before ``limit``.

    Works on a copy of the cursor: it is committed only when the coordinator
    accepts these rows, so a dropped answer is read again instead of lost.
    """
    with _LOCK:
        cursor = copy.deepcopy(session.cursors[provider])
    size = links.ARCHIVE_PAGE_SIZE
    texts = provider == "archive_texts"
    verify = links.archive_text_result if texts else links.archive_torrent_result
    rows: list[dict] = []
    failure = None
    listed_now = failed_in_a_row = 0
    progressed = False
    was_held = cursor.held

    def params():
        _, fields, fuzzy = STAGES[cursor.stage]
        return links._archive_query_params(text, texts=texts, fuzzy=fuzzy,
                                           **({"fields": fields} if fields else {}))

    def listed_all():
        return cursor.total is not None and cursor.offset >= cursor.total

    def next_stage() -> bool | None:
        """Title words, then every field; fuzzy words only if no source found them exactly.

        None holds fuzzy back one pass, so sources read alongside this one have committed.
        """
        following = cursor.stage + 1
        if following == len(STAGES):
            return False
        if STAGES[following][2]:
            words = set(re.findall(r"[^\W_]+", text.casefold()))
            with _LOCK:  # another source may already have it exactly
                found_exact = any(c.matched for c in session.cursors.values()) or any(
                    words <= set(re.findall(r"[^\W_]+", str(row.get("title") or "").casefold()))
                    for row in session.rows.values())
            previous = params()
            cursor.stage = following
            same = params() == previous
            if cursor.matched or found_exact or same:
                cursor.stage -= 1
                return False
            if not was_held:
                cursor.stage -= 1
                cursor.held = True
                return None
        else:
            cursor.stage = following
        cursor.offset, cursor.total, cursor.empty = 0, None, 0
        cursor.rows, cursor.lean = cursor.fit, False
        return True

    while (links._archive_query_params(text) and cursor.state == "more"
           and failed_in_a_row < MAX_FAILED_IN_A_ROW):
        if cancelled():
            raise links.LinkError(403, guest_messages.ACCESS_REMOVED)
        if not cursor.pending:
            if listed_all():
                if next_stage():
                    continue
                break
            if cursor.offset >= MAX_PAGES * size:
                cursor.state = "capped"
                break
        if limit - time.monotonic() < RESERVE or (progressed and links.search_waiting()):
            break  # out of time, or another request is waiting for the search slot
        if not cursor.pending:
            if listed_now >= PASS_PAGES * size:
                break
            try:
                listed, total, took = read_page(
                    links, launcher, curl, [*params(), ("sort[]", "identifier asc")],
                    cursor, cancelled, limit)
            except _OutOfTime:
                progressed = True  # the smaller size is worth keeping
                break
            except links.LinkError as exc:
                if exc.status not in (502, 503, 504):
                    raise
                failure = exc
                break
            listed_now += took
            cursor.total = total if total is not None else cursor.total
            if listed is None:  # one item too big to list: count it and move on
                cursor.failed += 1
                progressed = True
                _advance(cursor, took)
                continue
            if not listed:
                if listed_all() or cursor.total == 0:
                    cursor.total = cursor.offset
                    continue
                cursor.empty += 1
                failure = links.LinkError(502, "Archive search returned an empty page.")
                if cursor.empty >= ATTEMPTS:
                    cursor.state = "incomplete"
                break
            cursor.empty = 0
            _advance(cursor, took)
            progressed = True
            ranked = links._rank_archive_candidates(listed, text, limit=size)
            cursor.matched = cursor.matched or bool(ranked)
            cursor.pending = [c for c in ranked if c["archive_id"] not in cursor.seen]
            if cursor.total is None:  # no count: never guess that there are further pages
                cursor.total = cursor.offset
                cursor.failed += 1
            continue
        batch: dict[str, dict] = {}
        # Never more side by side than the failures still allowed, so a dead source is not hammered.
        while cursor.pending and len(batch) < min(TORRENT_READS, MAX_FAILED_IN_A_ROW - failed_in_a_row):
            candidate = cursor.pending.pop(0)
            if candidate["archive_id"] not in cursor.seen:
                batch[candidate["archive_id"]] = candidate
        for candidate, data, error in read_torrents(
                links, launcher, curl, list(batch.values()), cancelled, limit):
            ident = candidate["archive_id"]
            try:
                if error is not None:
                    raise error
                row = verify(candidate, data)
            except links.LinkError as exc:
                if exc.status in (413, 422) or isinstance(exc, links.OversizedResponse):  # refused for good
                    cursor.seen.add(ident)
                    cursor.too_large += exc.status == 413
                    progressed = True
                    continue
                if exc.status not in (502, 503, 504):
                    raise
                failure = exc
                failed_in_a_row += 1
                cursor.retries[ident] = cursor.retries.get(ident, 0) + 1
                if cursor.retries[ident] < ATTEMPTS:
                    cursor.pending.append(candidate)
                else:
                    cursor.seen.add(ident)
                    cursor.failed += 1
                continue
            failed_in_a_row = 0
            progressed = True
            cursor.seen.add(ident)
            rows.append(row)
    if cursor.state == "more" and not cursor.pending and listed_all() and next_stage() is False:
        cursor.state = "incomplete" if cursor.failed else "exhausted"
    if failure is not None and not progressed:
        with _LOCK:  # nothing to lose: keep the retry counts, then report the outage
            session.cursors[provider] = cursor
        raise failure
    found = links.MagnetSearchResults(rows, partial_sources=(provider,) if failure else ())
    found.cursor = cursor
    # Stopped on refusals: keep the rows, but the source must still cool down.
    found.refused = failed_in_a_row >= MAX_FAILED_IN_A_ROW and failure.status in (502, 503)
    return found


def commit(session: Session, provider: str, found) -> None:
    with _LOCK:
        cursor = getattr(found, "cursor", None)
        if cursor is not None:
            session.cursors[provider] = cursor
        elif provider == "webtorrent":
            session.films_done = not getattr(found, "partial_sources", ())
        for row in found:
            if row["id"] not in session.rows:
                if len(session.rows) >= MAX_ROWS:
                    for name in ARCHIVES:
                        session.cursors[name].state = "capped"
                    break
                session.rows[row["id"]] = row


def _position(session: Session) -> tuple:
    return (len(session.rows), session.films_done, *(
        (c.stage, c.offset, c.rows, c.lean, c.held, len(c.pending), len(c.seen), c.state)
        for c in session.cursors.values()))


@contextmanager
def _indexers(links, text: str, cancelled):
    """Ask the enrolled indexers alongside one pass; yields collect() -> (rows, coverage).

    Currency is judged against the stored policy, not the pass policy: a source
    which has nothing left to read is not a change of authority.
    """
    registry = links.torznab_enrollment.Registry()
    try:
        enrolled, unread = registry.active(), None
    except (OSError, ValueError):
        enrolled, unread = (), "unavailable"
    if not enrolled:
        yield lambda: ((), unread)
        return
    runtime = links.task_runtime.shared()
    scope = runtime.scope(deadline=links.SEARCH_SECONDS)
    deadline = time.monotonic() + links.SEARCH_SECONDS
    read_policy = links.magnet_sources.Policy().read
    stored = read_policy()

    def work(worker):
        catalogue = links.magnet_catalogue.Catalogue(
            links.paths.state_dir() / "magnet-catalogue" / "catalogue.sqlite", timeout=0.15)
        return links.torznab_search.search_enrolled_catalogues(
            text, registry, enrolled, catalogue, read_policy,
            lambda: worker.cancelled or cancelled(), deadline)

    future = runtime.submit("catalogue", scope, work)

    def collect():
        if future is None or not wait((future,), max(0.0, deadline - time.monotonic())).done:
            return (), "unavailable"
        try:
            outcome = None if future.cancelled() else future.result()
            if registry.active() != enrolled or read_policy() != stored:
                return (), "not_checked"
        except (OSError, ValueError):
            return (), "unavailable"
        if not isinstance(outcome, links.torznab_search.ReviewedResult):
            return (), "unavailable"
        return outcome.rows, ("complete" if outcome.complete else
                              "incomplete" if outcome.attempted else "not_checked")

    try:
        yield collect
    finally:
        scope.cancel()


def run(links, launcher: str, curl: str, text: str, cancelled, policy: dict, *, registry,
        on_source=None, measure=None):
    """One further pass; returns every row collected so far plus per-source state.

    ``links`` is link_acquisition, passed in so this module never imports it back.
    """

    def create(now):
        session = Session(now)
        # Rows from the first answer are already retained: show them, do not re-read them.
        for row in magnet_catalogue.cached_results(text, {**policy, "result_limit": 100}):
            session.rows[row["id"]] = row
            if row.get("provider") in ARCHIVES and row.get("archive_id"):
                session.cursors[row["provider"]].seen.add(row["archive_id"])
        return session

    key = (" ".join(re.findall(r"[^\W_]+", text.casefold())), json.dumps(policy, sort_keys=True))
    session = session_for(key, create)
    if session is None:  # 429: the caller waits, retries a few times, then stops
        raise links.LinkError(429, "Magnet search is busy. Try again shortly.")
    with _LOCK:
        before, known = _position(session), set(session.rows)
        live = {**policy, **{name: False for name in ARCHIVES if session.cursors[name].state != "more"}}
        if session.films_done:
            live["webtorrent"] = False

    def observe(provider, found):
        commit(session, provider, found)
        if found:
            magnet_catalogue.commit_observations(provider, list(found))

    unavailable: tuple = ()
    partial_sources: tuple = ()
    busy = False
    # Read before dispatch: a cooldown may expire during the pass, and a source
    # that was never contacted must not be reported as not answering.
    resting = {name for name in ("webtorrent", *ARCHIVES)
               if registry is not None and live.get(name) and not registry.ready(name)}
    with _indexers(links, text, cancelled) as indexed:
        if any(live.get(name) for name in ("webtorrent", *ARCHIVES)):
            try:
                found = links._archive_search_command(
                    launcher, curl, text, cancelled, registry=registry, policy=live, observe=observe,
                    on_source=on_source, result_cap=MAX_ROWS, continuation=True,
                    adapters={name: partial(archive_pass, links, session, name) for name in ARCHIVES})
                unavailable, partial_sources = found.unavailable_sources, found.partial_sources
            except links.LinkError as exc:
                if exc.status not in (429, 502, 503, 504) or not session.rows:
                    raise
                busy = exc.status == 429
                if not busy:
                    unavailable = tuple(name for name in ARCHIVES if live.get(name))
        indexer_rows, indexer_coverage = indexed()
    if cancelled():
        raise links.LinkError(403, guest_messages.ACCESS_REMOVED)
    commit(session, "torznab", indexer_rows)
    with _LOCK:
        fresh = [row for ident, row in session.rows.items() if ident not in known]
    if measure is not None and fresh:
        measure(fresh, policy, cancelled)
    with _LOCK:
        now = time.time()
        rows = [find_schema.expire_seeds(copy.deepcopy(row), now) for row in session.rows.values()]
        states = {}
        for name in ("webtorrent", *ARCHIVES):
            if policy.get(name) is not True:
                states[name] = "disabled"
            elif name in unavailable:
                cooling = name in resting or (registry is not None and not registry.ready(name))
                states[name] = "cooling" if cooling else "unavailable"
            elif name in ARCHIVES:
                states[name] = session.cursors[name].state
            else:
                states[name] = "more" if name in partial_sources else "exhausted"
        progress = busy or _position(session) != before  # busy: ask again, nothing was tried
        too_large = sum(cursor.too_large for cursor in session.cursors.values())
    rows.sort(key=lambda row: find_query.title_order(text, row.get("title")))
    result = links.MagnetSearchResults(rows, unavailable, partial_sources)
    result.indexer_coverage = indexer_coverage
    result.harvest = {"sources": states, "progress": progress, "too_large": too_large,
                      "more": any(s in ("more", "cooling", "unavailable") for s in states.values())}
    session.finished = not result.harvest["more"]
    return result
