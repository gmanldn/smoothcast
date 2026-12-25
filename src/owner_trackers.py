"""Measuring the owner's own trackers off the request path.

One run at a time, on the shared network lane. The measurements themselves live
in ``tracker_book`` and the harmless scrape in ``tracker_probe``.
"""
from __future__ import annotations

import threading

import task_runtime
import tracker_book
import tracker_probe

def download_list(owner, harvested=()) -> list[str]:
    """The trackers one download is given, in order of use.

    Every owner tracker is included, however many: in the measured order ``harvested``
    gives them (``tracker_book.Book.ordered``), then any it left out in saved order.
    Others in ``harvested`` follow, only while the total stays within
    ``tracker_book.MAX_ACTIVE``. Nothing that fails ``canonical`` is ever passed on.
    """
    owner = list(owner)
    ranked = [url for url in dict.fromkeys(harvested) if tracker_book.canonical(url) == url]
    trackers = [url for url in ranked if url in owner]
    trackers += [url for url in owner if url not in trackers]
    for url in ranked:
        if len(trackers) >= tracker_book.MAX_ACTIVE:
            break
        if url not in trackers:
            trackers.append(url)
    return trackers


_LOCK = threading.Lock()
_started_at = 0.0
RESUME_WITHIN = 15 * 60     # a test cut off by its deadline is continued by the next press


def started_at() -> float:
    """When the owner's current or last test began; rows probed since then were reached by it."""
    return _started_at


def running() -> bool:
    return _LOCK.locked()


def test_in_background(fetch, owner, book: tracker_book.Book | None = None, *, force: bool = True,
                       active=lambda: True) -> bool:
    """Measure the owner's own trackers off the request path. One run at a time; True when started."""
    book = book or tracker_book.Book()
    urls = tracker_book.owner_list(owner)
    if not urls or not active():
        return False
    global _started_at
    now = book.clock()
    if force and not (now - _started_at < RESUME_WITHIN
                      and book.owner_due_for_probe(urls, 1, before=_started_at)):
        _started_at = now       # the last test reached everything, or is old: measure all again
    since = _started_at
    if not _LOCK.acquire(blocking=False):
        return False

    def run(scope) -> None:
        tracker_probe.probe_owner(fetch, book, urls, force=force, before=since if force and since < now else float("inf"),
                                  cancelled=lambda: scope.cancelled or not active())

    try:
        runtime = task_runtime.shared()
        future = runtime.submit("network", runtime.scope(deadline=150.0), run)
    except BaseException:  # noqa: BLE001 - release the admission lock, then re-raise
        _LOCK.release()
        raise
    if future is None:
        _LOCK.release()
        return False
    future.add_done_callback(lambda _: _LOCK.release())
    return True
