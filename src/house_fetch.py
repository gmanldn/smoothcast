"""Fetch a house file from another computer into a verified local cache (#414, #424).

A queued item is always a local path, so media on another node is first copied
over the LAN (``GET /mesh/file/<content_key>``): resumable with ``Range``,
verified against its content key, size-checked against free disk, and kept in
a budget-limited cache. GTK-free.
"""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
import errno
import os
import stat
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Callable

import fingerprint
import egress
import house_verify
from house_verify import FetchError, Interrupted
import pending_copies
import store

CHUNK = 1024 * 1024
TIMEOUT = 10.0
MIN_FREE_BYTES = 1024 * 1024 * 1024
FREE_CHECK_BYTES = 64 * CHUNK    # how often a copy in progress looks at free disk again
CLAIM_SECONDS = 600.0            # a path handed out lately may be about to join Up Next
_claims: dict[str, float] = {}
_claims_lock = threading.Lock()  # held across "is it claimed?" and the delete
_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
_SAFE_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,5}")


def cache_path(dest_dir: Path, key: str, suffix: str) -> Path:
    if not re.fullmatch(r"qh:[0-9a-f]{32}", key):
        raise FetchError("That item's identity is not valid.")
    suffix = suffix if _SAFE_SUFFIX.fullmatch(suffix or "") else ".bin"
    return Path(dest_dir) / f"{key[3:]}{suffix.lower()}"


def _claim(path: Path) -> bool:
    """Keep ``path`` from eviction while its caller queues or plays it; False if it has gone."""
    now = time.monotonic()
    with _claims_lock:
        for name in [name for name, at in _claims.items() if now - at >= CLAIM_SECONDS]:
            del _claims[name]
        if not path.is_file():
            return False
        _claims[os.path.realpath(path)] = now
        return True


def _unlink_unclaimed(path: Path) -> bool:
    with _claims_lock:
        at = _claims.get(os.path.realpath(path))
        if at is not None and time.monotonic() - at < CLAIM_SECONDS:
            return False
        path.unlink(missing_ok=True)
        return True


def cached(dest_dir: Path, key: str, suffix: str) -> Path | None:
    """The verified cached copy, or None. A copy whose contents differ is removed.

    One that cannot be read is kept, because the fault may pass: that raises FetchError (#10334).
    """
    path = cache_path(dest_dir, key, suffix)
    if not path.is_file():
        return None
    try:
        verified = fingerprint.quick_hash(path) == key
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FetchError("The saved copy of that film could not be read.") from exc
    if verified:
        if not _claim(path):
            return None
        # LRU maintenance is advisory: a failed timestamp update does not
        # invalidate verified bytes or justify another peer transfer.
        try:
            os.utime(path)
        except FileNotFoundError:
            return None
        except OSError:
            pass
        return path
    path.unlink(missing_ok=True)
    return None


def _response_total(reply, have: int) -> int:
    """Accept only a fully framed response for the requested suffix."""
    length = reply.getheader("Content-Length") or ""
    if not length.isascii() or not length.isdecimal() or len(length) > 19:
        raise FetchError("The other computer returned an invalid copy length.")
    count = int(length)
    content_range = reply.getheader("Content-Range")
    if reply.status == 200:
        if have or content_range is not None:
            raise FetchError("The other computer returned an invalid full copy.")
        return count
    match = _RANGE.fullmatch(content_range or "")
    if not match or any(len(value) > 19 for value in match.groups()):
        raise FetchError("The other computer returned an invalid resume range.")
    first, last, total = map(int, match.groups())
    if not have or first != have or last != total - 1 or last < first or count != last - first + 1:
        raise FetchError("The other computer returned an invalid resume range.")
    return total


def _complete_partial(part: Path, key: str) -> bool:
    """Recognise a fully received, unpublished copy using normal cache identity."""
    try:
        return stat.S_ISREG(part.lstat().st_mode) and fingerprint.quick_hash(part) == key
    except OSError:
        return False


def _publish_verified(part: Path, final: Path, cancelled: Callable[[], bool]) -> Path:
    if cancelled():
        raise FetchError("Cancelled.")
    try:
        store.promote_file(part, final, keep_source=True)
        house_verify.marker(part).unlink(missing_ok=True)
    except OSError as exc:
        raise FetchError("The copied file could not be saved.") from exc
    _claim(final)
    return final


def fetch(url: str, key: str, dest_dir: Path, *, suffix: str = ".bin",
          progress: Callable[[int, int], None] | None = None,
          cancelled: Callable[[], bool] = lambda: False,
          connect=HTTPConnection, min_free: int = MIN_FREE_BYTES,
          admit_read: Callable[[int, Callable[[], bool]], int] | None = None) -> Path:
    """Copy ``key`` from the peer at ``url`` into ``dest_dir``; return the verified path.

    Optional worker-side admission reserves up to the requested bytes from a
    shared budget before each socket read. It must return a positive grant
    no larger than requested, or zero on cancellation. A caller must never
    invoke this blocking copy on the urgent mesh or GUI thread.
    """
    if cancelled():
        raise FetchError("Cancelled.")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    existing = cached(dest_dir, key, suffix)
    if existing is not None:
        if cancelled():
            raise FetchError("Cancelled.")
        return existing
    final = cache_path(dest_dir, key, suffix)
    part = final.with_name(final.name + ".part")
    # A shutdown after the last byte (or failed atomic rename) leaves a
    # complete partial. Recover it without an EOF Range request or re-copy.
    if _complete_partial(part, key):
        house_verify.verify(url, key, part, connect)
        return _publish_verified(part, final, cancelled)
    try:
        target = egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True,
                                allow_public=False)
    except egress.EgressDenied as exc:
        raise FetchError("That computer is not on your home network.") from exc
    host = target.host
    have = part.stat().st_size if part.exists() else 0
    for attempt in range(4):
        if cancelled():
            raise FetchError("Cancelled.")
        conn = None
        try:
            conn = connect(host, target.port, timeout=TIMEOUT)
            headers = {"Host": f"[{host}]:{target.port}" if ":" in host else f"{host}:{target.port}", "X-SmoothCast-Hop": "1"}
            if have:
                headers["Range"] = f"bytes={have}-"
            conn.request("GET", f"/mesh/file/{key}", headers=headers)
            reply = conn.getresponse()
            if reply.status == 416 and have:       # stale/oversized partial: start over
                house_verify.discard(part)
                have = 0
                continue
            if reply.status in (429, 503):
                raise Interrupted("The other computer is busy; the copy will carry on shortly.")
            if reply.status not in (200, 206):
                raise FetchError("The other computer no longer has that file.")
            if reply.status == 200 and have:        # server ignored Range: restart cleanly
                house_verify.discard(part)
                have = 0
            total = _response_total(reply, have)
            if shutil.disk_usage(dest_dir).free < total - have + min_free:
                raise FetchError("There isn't enough free disk space to copy that file.")
            house_verify.note(part, reply)
            check_at = have + FREE_CHECK_BYTES
            with open(part, "ab") as out:
                while have < total:
                    if cancelled():
                        raise FetchError("Cancelled.")
                    requested = min(CHUNK, total - have)
                    grant = requested
                    if admit_read is not None:
                        grant = admit_read(requested, cancelled)
                        if cancelled():
                            raise FetchError("Cancelled.")
                        if type(grant) is not int or not 0 < grant <= requested:
                            raise FetchError("Invalid background transfer budget.")
                    chunk = reply.read(grant)
                    if not chunk:
                        break
                    if len(chunk) > total - have:
                        raise FetchError("The other computer returned too many bytes.")
                    out.write(chunk)
                    have += len(chunk)
                    if have >= check_at:  # other copies and an over-full cache share this disk
                        check_at = have + FREE_CHECK_BYTES
                        if shutil.disk_usage(dest_dir).free < min_free:
                            raise OSError(errno.ENOSPC, "free disk space fell below the reserve")
                    if progress:
                        progress(have, total)
            if have != total:
                raise OSError("connection dropped")
            break
        except (OSError, ValueError, HTTPException) as exc:
            if getattr(exc, "errno", None) in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                house_verify.discard(part)  # retrying cannot help, and the partial holds the space
                raise FetchError("There isn't enough free disk space to copy that file.") from exc
            if attempt == 3:
                raise Interrupted("The copy was interrupted; try again when the other "
                                 "computer is reachable.") from exc
            have = part.stat().st_size if part.exists() else 0
            time.sleep(0)
        finally:
            if conn is not None:
                conn.close()
    if cancelled():
        raise FetchError("Cancelled.")
    try:
        if fingerprint.quick_hash(part) != key:
            house_verify.discard(part)
            raise FetchError("The file changed on the other computer; search again.")
    except OSError as exc:
        raise FetchError("The copied file could not be read.") from exc
    house_verify.verify(url, key, part, connect)
    return _publish_verified(part, final, cancelled)


def evict(dest_dir: Path, budget_bytes: int,
          keep: set[str] | Callable[[], set[str] | None] | None = None,
          over: Callable[[bool], None] | None = None) -> list[str]:
    """Delete least-recently-used cached files until under budget; never those in ``keep``.

    A callable ``keep`` is asked again before each delete, and None from it (what is in use
    is unknown) stops the clean-up: over budget is better than a missing film (#10334).
    ``over`` is told whether the cache is still over budget afterwards.
    """
    held_now = keep if callable(keep) else lambda: keep or set()
    entries = []
    try:
        listing = list(Path(dest_dir).glob("*"))
    except OSError:
        return []
    for path in listing:
        if path.name.endswith((".part", ".part" + house_verify.MARK)) or pending_copies.owns_file(path.name):
            continue
        try:
            info = path.lstat()      # a link is never a cache file: do not count or follow its target
        except OSError:
            continue                 # vanished mid-scan
        if stat.S_ISREG(info.st_mode):
            entries.append((info.st_mtime, info.st_size, path))
    total = sum(size for _mtime, size, _path in entries)
    removed = []
    for _mtime, size, path in sorted(entries, key=lambda row: row[0]):
        if total <= budget_bytes:
            break
        held = held_now()
        if held is None:
            break
        if os.path.realpath(path) in {os.path.realpath(p) for p in held}:
            continue
        try:
            if not _unlink_unclaimed(path):
                continue
        except OSError:
            continue                 # read-only or busy: a failed trim never fails the fetch
        total -= size
        removed.append(path.name)
    if over is not None:
        over(total > budget_bytes)
    return removed
