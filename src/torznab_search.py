"""Bounded Torznab query client for independently authorised catalogue hashes.

The caller owns the enrolled endpoint, credentials and qualified transport.
Index responses are untrusted observations, never licence or download authority.
"""
from dataclasses import dataclass, field
import re
import threading
import time
from types import SimpleNamespace
from xml.etree import ElementTree

NS = "{http://torznab.com/schemas/2015/feed}"
MAX_BYTES = 512 * 1024
MAX_ELEMENTS = 4096
PAGE_SIZE = 50    # what is asked for
MAX_ITEMS = 100   # what is accepted: real Prowlarr ignores the asked size and sends its own page
MAX_PAGES = 3
_HASH = re.compile(r"[0-9a-fA-F]{40}")
BACKOFF_SECONDS, MAX_BACKOFF_SECONDS = 30, 900
MAX_RETRY_AFTER_SECONDS = 3600
# Outrunning our own time share once may be a slow query. This many times in a
# row is a failure, if each share was long enough to judge the indexer by.
OVERRUN_LIMIT, MIN_OVERRUN_SECONDS = 2, 1.5
# Per enrolled endpoint: (failures in a row, monotonic time before which it is left
# alone, overruns since it last answered, (query, path, time) last counted).
# Memory only; a changed key or port is a new endpoint and starts clean.
_cooling: dict = {}
_cooling_lock = threading.Lock()


def _twin(mark, query, path, now):
    """Whether one Find submit's other search path already counted this query."""
    return bool(mark and query and mark[0] == " ".join(query.split()).casefold()
                and mark[1] != path and now - mark[2] < BACKOFF_SECONDS)


def _mark(query, path, now):
    return (" ".join(query.split()).casefold(), path, now) if query else None


def _note(endpoint, fault, now, query=None, path=None):
    """Record one answered (``fault`` None) or failed (the peer's Retry-After) request."""
    with _cooling_lock:
        if fault is None:
            _cooling.pop(endpoint, None)
            return
        _note_fault_locked(endpoint, fault, now, query, path)


def _note_fault_locked(endpoint, fault, now, query, path):
    failures, until, overruns, mark = _cooling.get(endpoint, (0, 0, 0, None))
    twin = _twin(mark, query, path, now)
    failures = max(1, failures) if twin else min(8, failures + 1)
    delay = max(min(MAX_BACKOFF_SECONDS, BACKOFF_SECONDS * 2**(failures - 1)),
                min(MAX_RETRY_AFTER_SECONDS, fault))
    # An overlapping lookup may fail without the original Retry-After.
    _cooling[endpoint] = failures, max(until, now + delay), overruns, None if twin else (
        _mark(query, path, now) or mark)


def _note_overrun(endpoint, now, query=None, path=None):
    """Record a request still unanswered when our own time share for it ran out."""
    with _cooling_lock:
        failures, until, overruns, mark = _cooling.get(endpoint, (0, 0, 0, None))
        if _twin(mark, query, path, now):
            _cooling[endpoint] = failures, until, overruns, None
            return
        overruns = min(OVERRUN_LIMIT, overruns + 1)
        _cooling[endpoint] = failures, until, overruns, _mark(query, path, now)
        if overruns >= OVERRUN_LIMIT:
            _note_fault_locked(endpoint, 0, now, None, None)


def _rested(endpoints, now):
    """The endpoints which may be asked now; forgets those no longer enrolled."""
    with _cooling_lock:
        for stale in set(_cooling) - set(endpoints):
            del _cooling[stale]
        return tuple(e for e in endpoints if now >= _cooling.get(e, (0, 0))[1])


@dataclass(frozen=True)
class SearchResult:
    hashes: tuple[str, ...]
    complete: bool
    fault: int | None = field(default=None, compare=False)  # Retry-After seconds of a failure
    # Seconds the indexer was given, when they ran out before it answered anything.
    overran: float | None = field(default=None, compare=False)


def _channel(raw: bytes):
    """The single bounded channel of a feed and its items; refuses anything odd."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError("Invalid Torznab response size")
    try:
        text = raw.decode("utf-8-sig")
        if "\x00" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ValueError("Unsupported Torznab XML declaration")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("Invalid Torznab response XML") from exc
    channels = root.findall("channel")
    if root.tag != "rss" or len(channels) != 1 or sum(1 for _ in root.iter()) > MAX_ELEMENTS:
        raise ValueError("Invalid Torznab feed")
    channel = channels[0]
    items = channel.findall("item")
    if len(items) > MAX_ITEMS:
        raise ValueError("Oversized Torznab page")
    return channel, items


def _attrs(item, name):
    return [attr.get("value", "") for attr in item.findall(NS + "attr")
            if attr.get("name", "").casefold() == name]


def _infohash(item) -> str | None:
    values = _attrs(item, "infohash")
    if not values or not all(_HASH.fullmatch(value) for value in values):
        return None
    unique = {value.lower() for value in values}
    return unique.pop() if len(unique) == 1 else None


def parse_page(raw: bytes, offset: int) -> tuple[tuple[str, ...], bool]:
    """Read only v1 hash observations; never follow returned links or trust seeds."""
    channel, items = _channel(raw)
    hashes = [digest for item in items if (digest := _infohash(item))]
    responses = channel.findall(NS + "response")
    if len(responses) > 1:
        raise ValueError("Ambiguous Torznab pagination")
    if not responses:
        return tuple(hashes), len(items) < PAGE_SIZE
    actual, total = (responses[0].get(key, "") for key in ("offset", "total"))
    if (not re.fullmatch(r"[0-9]{1,12}", actual) or not re.fullmatch(r"[0-9]{1,12}", total)
            or int(actual) != offset or (items and int(total) < offset + len(items))):
        raise ValueError("Invalid Torznab pagination")
    if not items and int(total) > offset:
        raise ValueError("Inconsistent empty Torznab page")
    complete = offset + len(items) >= int(total)
    if not complete and len(items) < PAGE_SIZE:
        raise ValueError("Short non-terminal Torznab page")
    return tuple(hashes), complete


def search(query, fetch, approved, cancelled, deadline, *, clock=time.monotonic):
    """Search via an injected enrolled transport; return approved hashes only.

    fetch(params, max_bytes, cancelled, deadline) is responsible for origin,
    authentication, byte/time limits and redaction. approved is an independent
    set of verified, authorised hashes, not a set derived from index replies.
    """
    if (not isinstance(query, str) or not 3 <= len(query.strip()) <= 200
            or not query.isprintable()):
        raise ValueError("Invalid Torznab query")
    def stopped():
        return cancelled() or clock() >= deadline

    started = clock()

    def overran():
        return deadline - started if not cancelled() and clock() >= deadline else None

    if stopped():
        return SearchResult((), False)
    import torznab_caps
    try:
        caps = torznab_caps.parse(fetch({"t": "caps"}, torznab_caps.MAX_BYTES, stopped, deadline))
    except (OSError, ValueError) as exc:
        # Running out of our own time share is not the indexer's failure.
        fault = None if stopped() else getattr(exc, "retry_after", 0)
        return SearchResult((), False, fault, overran())
    if not caps.supports("search", "q") or stopped():
        return SearchResult((), False)
    found = {}
    complete = False
    fault = late = None
    for page in range(MAX_PAGES):
        if stopped():
            break
        offset = page * PAGE_SIZE
        params = {"t": "search", "q": query.strip(), "limit": str(PAGE_SIZE), "offset": str(offset)}
        if caps.categories:  # narrows the pages to media; never authority
            params["cat"] = ",".join(map(str, caps.categories))
        try:
            hashes, page_complete = parse_page(fetch(params, MAX_BYTES, stopped, deadline), offset)
        except (OSError, ValueError) as exc:
            # Our own budget never counts; past page one only a refusal to serve does.
            if not stopped() and (page == 0 or getattr(exc, "status", 0) in (429, 503)):
                fault = getattr(exc, "retry_after", 0)
            if page == 0:
                late = overran()
            break
        if stopped():
            break
        complete = page_complete
        for digest in hashes:
            if digest in approved:
                found.setdefault(digest, None)
        if complete:
            break
    if cancelled():
        return SearchResult((), False)
    return SearchResult(tuple(found), complete and not stopped(), fault, late)


@dataclass(frozen=True)
class ReviewedResult:
    rows: tuple[dict, ...]
    attempted: bool
    complete: bool
    fault: int | None = field(default=None, compare=False)
    overran: float | None = field(default=None, compare=False)


def search_reviewed_catalogue(query, endpoint, catalogue, read_policy, cancelled, deadline,
                              *, clock=time.monotonic):
    """Corroborate canonical publisher records via an explicitly enrolled endpoint.

    The caller must own endpoint enrolment and scheduling. No new rights, source
    identity, seed evidence or persistence authority comes from the indexer.
    Completeness is relative to this bounded candidate set, never the internet.
    """
    import sqlite3
    from copy import deepcopy

    import magnet_provider_defs
    from torznab_transport import LocalEndpoint

    empty = ReviewedResult((), False, False)
    if (not isinstance(endpoint, LocalEndpoint) or not isinstance(query, str)
            or not 3 <= len(query.strip()) <= 200 or not query.isprintable()):
        return empty

    def stopped():
        return cancelled() or clock() >= deadline

    if stopped():
        return empty
    try:
        policy = deepcopy(read_policy())
        if not isinstance(policy, dict):
            return empty
        providers = tuple(key for key in magnet_provider_defs.defaults()
                          if policy.get(key) is True)
        limit = policy.get("result_limit")
        if not providers or type(limit) is not int or not 1 <= limit <= 50:
            return empty
        candidates = catalogue.search(query, providers=providers, limit=100)
        if not candidates or stopped() or read_policy() != policy:
            return empty
    except (OSError, sqlite3.Error, ValueError):
        return empty
    approved = {row["id"] for row in candidates if row.get("provider") in providers}
    if not approved:
        return empty
    fault = overran = None
    try:
        # Reserve time for the mandatory second canonical read. Otherwise a
        # later page timing out consumes the entire budget and discards even
        # earlier approved observations. Never extend the endpoint deadline.
        remaining = deadline - clock()
        if cancelled() or remaining <= 0:
            return empty
        network_deadline = deadline - min(0.5, remaining / 4)
        result = search(query, endpoint.fetch, approved, cancelled, network_deadline, clock=clock)
        fault, overran = result.fault, result.overran
        if stopped() or read_policy() != policy:
            return ReviewedResult((), True, False, fault, overran)
        # Read the same canonical authority again: an index reply must not
        # resurrect a removed/changed record or a now-disabled publisher.
        current = {row["id"]: row for row in
                   catalogue.search(query, providers=providers, limit=100)
                   if row.get("provider") in providers}
        if stopped() or read_policy() != policy:
            return ReviewedResult((), True, False, fault, overran)
    except (OSError, sqlite3.Error, ValueError):
        return ReviewedResult((), True, False, fault, overran)
    rows = tuple(current[digest] for digest in result.hashes if digest in current)
    complete = (result.complete and len(candidates) < 100 and len(current) < 100
                and approved == set(current) and len(rows) <= limit)
    return ReviewedResult(rows[:limit], True, complete, fault, overran)


def _at_once(endpoints, ask, seconds):
    """Ask every endpoint together; answers in enrolment order, None for one which never ran.

    Each ``ask`` bounds itself by the search deadline. The wait is bounded too, so
    a task dropped by a closing runtime cannot hold the caller.
    """
    from concurrent.futures import wait
    import task_runtime

    runtime = task_runtime.shared()
    scope = runtime.scope()
    futures = [runtime.submit("torznab", scope, lambda _scope, one=endpoint: ask(one))
               for endpoint in endpoints]
    wait([future for future in futures if future is not None], timeout=max(0.0, seconds) + 1)
    scope.cancel()
    return tuple(future.result() if future is not None and future.done() and not future.cancelled()
                 else None for future in futures)


def search_enrolled_catalogues(query, registry, endpoints, catalogue, read_policy, cancelled, deadline,
                               *, clock=time.monotonic):
    """Ask the enrolled endpoints in parallel; return only independently verified rows.

    The snapshot is private. Any enrolment change invalidates the whole answer,
    including key rotation; an empty or skipped check is not a live success.
    """
    def stopped():
        return cancelled() or clock() >= deadline

    def unchanged():
        try:
            return registry.active() == endpoints
        except (OSError, ValueError):
            return False

    if not endpoints or stopped() or not unchanged():
        return ReviewedResult((), False, False)
    rows = {}
    attempted = False
    ready = _rested(endpoints, clock())
    complete = len(ready) == len(endpoints)  # a cooling indexer was not asked
    reading = threading.Lock()   # one catalogue read at a time, so none finds it locked

    def read(*args, **kwargs):
        with reading:
            return catalogue.search(*args, **kwargs)

    def ask(endpoint):
        if stopped() or not unchanged():
            return None
        result = search_reviewed_catalogue(
            query, endpoint, SimpleNamespace(search=read), read_policy,
            lambda: cancelled() or not unchanged(), deadline, clock=clock)
        if result.attempted and not cancelled() and unchanged():
            if result.overran is None:
                _note(endpoint, result.fault, clock(), query, "verified")
            elif result.overran >= MIN_OVERRUN_SECONDS:
                _note_overrun(endpoint, clock(), query, "verified")
        return result

    for result in _at_once(ready, ask, deadline - clock()):
        if result is None:
            complete = False
            continue
        attempted |= result.attempted
        complete &= result.complete
        for row in result.rows:
            rows.setdefault(row["id"], row)
    if stopped() or not unchanged():
        return ReviewedResult((), attempted, False)
    return ReviewedResult(tuple(rows.values())[:50], attempted, complete and len(rows) <= 50)


# Unverified rows: the owner's opt-in only (Refs #9754). Nothing below is
# rights-checked, so it never enters catalogues, caches or download authority.
MAX_UNVERIFIED = 50
UNVERIFIED_REUSE_SECONDS = 60   # a repeated search is answered without asking again
_recent: dict = {}
_recent_lock = threading.Lock()
_recent_epoch = 0   # moves on each enrolment change, so a late search stores nothing
_unverified_busy = threading.Lock()   # one search on the wire at a time


def forget_unverified() -> None:
    """Drop remembered answers: their keys hold each endpoint's API key."""
    global _recent_epoch
    with _recent_lock:
        _recent_epoch += 1
        _recent.clear()


def _media_only(item) -> bool:
    """Fail closed: a film, audio, TV, book or other category, never console, PC or adult."""
    values = _attrs(item, "category") + [node.text or "" for node in item.findall("category")]
    numbers = [int(v) for v in (value.strip() for value in values) if re.fullmatch(r"[0-9]{1,6}", v)]
    major = {n // 1000 for n in numbers if n < 100000}   # 100000 and up are an app's own labels
    return bool(major & {2, 3, 5, 7, 8}) and not major & {1, 4, 6}


def _number(value: str, digits: int) -> int | None:
    return int(value) if re.fullmatch(f"[0-9]{{1,{digits}}}", value) else None


def parse_unverified(raw: bytes) -> tuple[dict, ...]:
    """Hash, title, size and reported seeders only. Links, GUIDs and comments are
    never copied: an indexer's own download links usually carry its API key."""
    rows = []
    for item in _channel(raw)[1]:
        digest = _infohash(item)
        title = " ".join((item.findtext("title") or "").split())
        title = "".join(ch for ch in title if ch.isprintable())[:200].strip()
        if not digest or not title or not _media_only(item):
            continue
        sizes = _attrs(item, "size") or [item.findtext("size") or ""]
        rows.append({"id": digest, "title": title, "size": _number(sizes[0].strip(), 15),
                     "seeders": _number((_attrs(item, "seeders") or [""])[0].strip(), 7),
                     "unverified": True})
    return tuple(rows)


def search_unverified(query, endpoints, cancelled, deadline, *, clock=time.monotonic):
    """One page from each enrolled endpoint; returns ``(rows, complete)``.

    The caller owns the owner's opt-in and host-only admission. Shares the
    verified search's cooldowns, and asks for one page only. While one search
    runs another is answered ``((), False)`` unless it is already remembered.
    """
    text = query.strip()
    key = (text.casefold(), tuple(endpoints))
    with _recent_lock:
        for stale in [old for old in _recent if old[1] != key[1]]:
            del _recent[stale]
        held, epoch = _recent.get(key), _recent_epoch
    if held and clock() - held[0] < UNVERIFIED_REUSE_SECONDS:
        return held[1], True
    if not _unverified_busy.acquire(blocking=False):
        return (), False
    try:
        result, complete = _ask_unverified(text, endpoints, cancelled, deadline, clock)
    finally:
        _unverified_busy.release()
    if complete and not cancelled():
        with _recent_lock:
            if epoch == _recent_epoch:
                if len(_recent) >= 16:
                    _recent.clear()
                _recent[key] = clock(), result
    return result, complete


def _ask_unverified(text, endpoints, cancelled, deadline, clock):
    import torznab_caps

    ready = _rested(endpoints, clock())
    complete = len(ready) == len(endpoints)

    def stopped():
        return cancelled() or clock() >= deadline

    def ask(endpoint):
        """The endpoint's rows, or None when it gave no usable answer."""
        now = clock()
        if stopped():
            return None
        try:
            caps = torznab_caps.parse(endpoint.fetch({"t": "caps"}, torznab_caps.MAX_BYTES, stopped, deadline))
            # No advertised media category means the query cannot be narrowed: not asked.
            if not caps.supports("search", "q") or not caps.categories:
                return None
            found = parse_unverified(endpoint.fetch(
                {"t": "search", "q": text, "limit": str(PAGE_SIZE), "offset": "0",
                 "cat": ",".join(map(str, caps.categories))}, MAX_BYTES, stopped, deadline))
        except (OSError, ValueError) as exc:
            if not stopped():
                _note(endpoint, getattr(exc, "retry_after", 0), clock(), text, "unverified")
            elif not cancelled() and deadline - now >= MIN_OVERRUN_SECONDS:
                _note_overrun(endpoint, clock(), text, "unverified")
            return None
        _note(endpoint, None, clock())
        return found

    rows: dict = {}
    for found in _at_once(ready, ask, deadline - clock()):
        if found is None:
            complete = False
            continue
        for row in found:
            rows.setdefault(row["id"], row)
    return tuple(rows.values())[:MAX_UNVERIFIED], complete
