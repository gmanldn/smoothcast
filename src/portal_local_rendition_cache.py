"""Bounded rendition cache and serving leases, reused across restart (#5032/#5064).

Only trusted callers with freshly authorized queue sources and verified full
content digests may request or lease a rendition. No client paths, HTTP routes,
receiver actions or peer transport: an output offered by an authorised peer may
be adopted here only after this cache independently re-verifies its exact size
and full-content SHA-256 (#5065). All preparation is off-thread.

Verified outputs and their content-keyed identities are recorded in a private,
atomically written manifest so a compatible prepared rendition is reused after
a restart without re-encoding. Every adopted output is revalidated (regular
private file, exact length and generation) before it is trusted; a crash leaves
at most an unreferenced job directory, reclaimed on the next start.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time

import error_log
import task_runtime

import cache_privacy
import portal_local_rendition as worker
import portal_media
import store


_MANIFEST_NAME = "renditions.json"
_MANIFEST_VERSION = 1
_MANIFEST_MAX_BYTES = 64 * 1024
_JOB_PREFIX = "local-rendition-"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass
class _Entry:
    path: Path
    generation: str
    size: int
    leases: int = 0
    sha256: str | None = None      # exact output digest, computed on demand (#5065)
    corrupt: bool = False          # bytes no longer match remembered evidence (#5156)
    source: str = ""               # the one source file it serves; "" when shared or unknown (#10559)


def _source_id(path) -> str:
    """One source file's identity; the manifest never holds its path."""
    return hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()


def _verified_sha256(path: Path, *, size: int | None = None, generation: str | None = None,
                     cancelled=lambda: False) -> str | None:
    """Full SHA-256 of one private regular file, fenced against in-place change.

    ``None`` when the file cannot be opened as a regular non-symlink file, does
    not match the expected size/generation, or changes while it is read. The
    digest is the only reuse evidence, so it is never inferred from a path,
    timestamp or sampled hash.
    """
    try:
        handle, _actual = portal_media.open_regular(path)
    except portal_media.MediaError:
        return None
    digest = hashlib.sha256()
    try:
        with handle:
            info = os.fstat(handle.fileno())
            current = portal_media.file_generation(info)
            if (info.st_size <= 0 or (size is not None and info.st_size != size)
                    or (generation is not None and current != generation)):
                return None
            remaining = info.st_size
            while remaining:
                if cancelled():
                    return None
                chunk = handle.read(min(1024**2, remaining))
                if not chunk:
                    return None
                digest.update(chunk)
                remaining -= len(chunk)
            if cancelled() or portal_media.file_generation(os.fstat(handle.fileno())) != current:
                return None
    except OSError:
        return None
    return digest.hexdigest()


def _discard_unpublished(directory: Path) -> None:
    """Retry transient sharing failures on the worker, never under the cache lock."""
    for delay in (.025, .05, .1, .2, .4, .8, None):
        try:
            shutil.rmtree(directory)
            return
        except OSError as exc:
            if isinstance(exc, FileNotFoundError) and not directory.exists():
                return
            if delay is not None:       # Windows scanners and handles clear within a second or so
                time.sleep(delay)
                continue
            break
    # The existing startup reclaim can retry an unreferenced directory later.
    error_log.log_throttled("local-rendition-cleanup",
                            error_log.site_tag("rendition_cleanup") + "Unpublished local rendition cleanup failed",
                            code="runtime.background_job_failed")


class RenditionCache:
    """One preparation at a time; reserve its entire worst-case disk budget."""

    def __init__(self, directory, *, budget=4 * 1024**3, job_bytes=worker.MAX_BYTES,
                 max_entries=8, prepare=worker.prepare, disk_usage=shutil.disk_usage):
        if (type(budget) is not int or type(job_bytes) is not int
                or not 2 * 1024**2 <= job_bytes <= worker.MAX_BYTES
                or budget < job_bytes or type(max_entries) is not int or max_entries < 1):
            raise ValueError("invalid rendition cache limits")
        directory = Path(directory)
        if not directory.is_absolute() or directory.is_symlink():
            raise ValueError("private absolute cache directory required")
        cache_privacy.ensure_private_directory(directory)
        self._root = directory
        self._manifest = directory / _MANIFEST_NAME
        self._budget, self._job_bytes, self._max_entries = budget, job_bytes, max_entries
        self._prepare = prepare
        self._disk_usage = disk_usage
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._failed = OrderedDict()
        self._pending = None
        self._pending_source = ""
        self._cancel = threading.Event()
        self._closed = False
        self._restore_manifest()

    @staticmethod
    def _current(source, generation):
        try:
            return worker._generation(Path(source)) == generation
        except (OSError, portal_media.MediaError):
            return False

    def _read_manifest(self):
        """Bounded private receipt; a missing, malformed or oversized one is empty."""
        try:
            if self._manifest.is_symlink() or not self._manifest.is_file():
                return {}
            with self._manifest.open("rb") as stream:
                raw = stream.read(_MANIFEST_MAX_BYTES + 1)
        except OSError:
            return {}
        if len(raw) > _MANIFEST_MAX_BYTES:
            return {}
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):   # deep nesting fits the size cap
            return {}
        if not isinstance(record, dict) or record.get("version") != _MANIFEST_VERSION:
            return {}
        entries = record.get("entries")
        return entries if isinstance(entries, dict) else {}

    def _restore(self, key, record):
        """Revalidate one recorded output before trusting it as a cache hit."""
        if not isinstance(key, str) or not _HEX64.fullmatch(key) or not isinstance(record, dict):
            return None
        name, generation, size = record.get("dir"), record.get("generation"), record.get("size")
        if (not isinstance(name, str) or not name.startswith(_JOB_PREFIX)
                or "/" in name or name in {".", ".."}
                or not isinstance(generation, str) or not _HEX64.fullmatch(generation)
                or type(size) is not int or not 0 < size <= self._job_bytes):
            return None
        recorded_sha = record.get("sha256")
        if not (recorded_sha is None or (isinstance(recorded_sha, str) and _HEX64.fullmatch(recorded_sha))):
            recorded_sha = None      # malformed evidence is discarded, never trusted
        path = self._root / name / "media.mp4"
        try:
            if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                    or path.parent.parent != self._root or path.stat().st_size != size):
                return None
            if worker._generation(path) != generation:
                return None
        except (OSError, portal_media.MediaError):
            return None
        origin = record.get("source")
        return _Entry(path, generation, size, sha256=recorded_sha,
                      source=origin if isinstance(origin, str) and _HEX64.fullmatch(origin) else "")

    def _reclaim(self, referenced):
        """Remove job directories a crash left unreferenced by the manifest."""
        try:
            children = list(self._root.iterdir())
        except OSError:
            return False
        reclaimed = False
        for child in children:
            if child.name == _MANIFEST_NAME or child.name in referenced:
                continue
            if not child.name.startswith(_JOB_PREFIX):
                continue
            if child.is_symlink() or not child.is_dir():
                try:
                    child.unlink()
                except OSError:
                    continue
            else:
                shutil.rmtree(child, ignore_errors=True)
            reclaimed = True
        return reclaimed

    def _restore_manifest(self):
        """Adopt verified outputs in LRU order, then bound what a restart retains."""
        recorded = self._read_manifest()
        adopted: OrderedDict = OrderedDict(
            (key, entry) for key, record in recorded.items()
            if (entry := self._restore(key, record)) is not None)
        # One physical job directory must belong to exactly one cache key.
        owners = Counter(entry.path.parent.name.casefold() for entry in adopted.values())
        adopted = OrderedDict((key, entry) for key, entry in adopted.items()
                              if owners[entry.path.parent.name.casefold()] == 1)
        referenced = {entry.path.parent.name for entry in adopted.values()}
        reclaimed = self._reclaim(referenced)
        self._entries = adopted
        if not recorded and not adopted and not reclaimed:
            return
        self._trim()
        self._write_manifest()

    def _write_manifest(self):
        """Persist verified identities atomically; a failure only forfeits reuse."""
        if not self._entries and not self._manifest.is_file():
            return
        payload = {"version": _MANIFEST_VERSION, "entries": {
            key: {"dir": entry.path.parent.name, "generation": entry.generation,
                  "size": entry.size, **({"sha256": entry.sha256} if entry.sha256 else {}),
                  **({"source": entry.source} if entry.source else {})}
            for key, entry in self._entries.items()}}
        try:
            cache_privacy.write_private_json_atomic(self._manifest, payload)
        except (OSError, ValueError, RuntimeError):
            pass

    def _trim(self):
        """Drop least-recently-used unleased entries beyond the declared bounds.

        Only the retained window is bounded here; ``_room`` still reserves the
        next job's worst-case budget before any new preparation is admitted.
        """
        while self._entries and (
                len(self._entries) > self._max_entries
                or sum(e.size for e in self._entries.values()) > self._budget):
            if not self._evict(next(iter(self._entries))):
                break

    def _evict(self, key):
        entry = self._entries[key]
        if entry.leases:
            return False
        try:
            shutil.rmtree(entry.path.parent)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        del self._entries[key]
        return True

    def _delete(self, key):
        if self._evict(key):
            self._write_manifest()
            return True
        return False

    def forget(self, sources) -> bool:
        """Remove the outputs that serve only these source files (#10559).

        False while one is being read or prepared, or could not be removed: ask again later.
        """
        origins = {_source_id(path) for path in sources}
        with self._lock:
            if self._closed or (self._pending is not None and self._pending_source in origins):
                return False
            gone = [self._evict(key) for key, entry in list(self._entries.items())
                    if entry.source in origins]
            if any(gone):
                self._write_manifest()
            return all(gone)

    def _room(self):
        changed = False
        for key in list(self._entries):
            if (len(self._entries) < self._max_entries
                    and sum(e.size for e in self._entries.values()) + self._job_bytes <= self._budget):
                break
            changed = self._evict(key) or changed
        if changed:
            self._write_manifest()
        return (len(self._entries) < self._max_entries
                and sum(e.size for e in self._entries.values()) + self._job_bytes <= self._budget)

    def _storage_available(self):
        """A storage failure may retry only once capacity is positively back (#5144)."""
        try:
            return self._disk_usage(self._root).free >= self._job_bytes + worker.MIN_FREE
        except OSError:
            return False

    def request(self, source, generation, digest, kind, *, retry=False, route=None):
        """Nonblocking admission for a verified source and server-selected profile.

        Remux routes must be derived from trusted, generation-bound probe facts,
        not constructed from client-supplied stream indexes.
        """
        key = worker.rendition_key(digest, kind, route=route)
        if not self._current(source, generation):
            return "stale"
        origin = _source_id(source)
        with self._lock:
            if self._closed:
                return "closed"
            hit = self._entries.get(key)
            if hit is not None:
                if not hit.corrupt and self._current(hit.path, hit.generation):
                    if hit.source not in ("", origin):
                        hit.source = ""  # a second file with the same content uses it too
                        self._write_manifest()
                    self._entries.move_to_end(key)
                    return "ready"
                if not self._delete(key):
                    return "busy"
            if self._pending is not None:
                if self._pending != key:
                    return "busy"
                if self._pending_source != origin:
                    self._pending_source = ""
                return "pending"
            reason = self._failed.get(key)
            if reason == "storage":
                if not self._storage_available():
                    return "storage"
            elif reason is not None and not retry:
                return "failed"
            if not self._room():
                return "busy"
            self._pending, self._pending_source = key, origin
            try:
                runtime = task_runtime.shared()
                scope = runtime.scope(deadline=worker.MAX_SECONDS)
                thread = runtime.spawn_daemon("local-rendition", scope,
                                              lambda job_scope: self._work(key, Path(source), generation, kind, job_scope, route),
                                              run_after_cancel=True)
                if thread is None:
                    raise RuntimeError("runtime unavailable")
            except RuntimeError:
                self._pending = None
                return "busy"
            # Keep failure evidence until a new worker is actually admitted.
            self._failed.pop(key, None)
            return "pending"

    def _work(self, key, source, generation, kind, scope, route=None):
        path = None
        entry = None
        failure = "media"
        def cancelled():
            return self._cancel.is_set() or scope.cancelled

        try:
            if cancelled():
                return
            options = {"route": route} if route is not None else {}
            path = self._prepare(source, self._root, kind, generation,
                                 cancelled=cancelled, max_bytes=self._job_bytes, **options)
            # Only publish completed output in the worker's private job dir.
            if (path.parent.parent != self._root or path.parent.is_symlink()
                    or path.is_symlink() or path.name != "media.mp4"):
                raise ValueError("invalid rendition output")
            size = path.stat().st_size
            if not cancelled() and 0 < size <= self._job_bytes and self._current(source, generation):
                entry = _Entry(path, worker._generation(path), size)
        except Exception as exc:  # noqa: BLE001 - worker failure releases admission
            failure = "storage" if worker.storage_exhaustion(exc) else "media"
            if not cancelled():
                error_log.log_throttled("local-rendition",
                                        error_log.site_tag("rendition_prepare") + "Local rendition preparation failed",
                                        code="runtime.background_job_failed")
        finally:
            published = False
            try:
                with self._lock:
                    if entry is not None and not self._closed and not cancelled():
                        entry.source = self._pending_source
                        self._entries[key] = entry
                        published = True
                        try:
                            self._write_manifest()
                        finally:
                            # A ready entry and its released reservation are one
                            # atomic transition. Never clear a later job's latch.
                            self._pending = None
                if not published and path is not None and path.parent.parent == self._root:
                    _discard_unpublished(path.parent)
            finally:
                if not published:
                    with self._lock:
                        if not self._closed:
                            self._failed[key] = failure
                            while len(self._failed) > self._max_entries:
                                self._failed.popitem(last=False)
                        self._pending = None
                        self._finish_close()

    def verified_rendition(self, source, generation, digest, kind, *, route=None,
                           cancelled=lambda: False, compute=True, reverify=False):
        """Reuse identity of one currently verified rendition, or ``None`` (#5065).

        The exact full-content SHA-256 of the prepared output is computed once,
        on demand, and remembered, so an authorised peer can be offered the
        output's integrity evidence without a second read. The caller never
        receives a filesystem path, and a stale source, changed output or
        cancelled read is never offered.
        """
        key = worker.rendition_key(digest, kind, route=route)
        with self._lock:
            if self._closed or not self._current(source, generation):
                return None
            entry = self._entries.get(key)
            if (entry is None or entry.corrupt
                    or not self._current(entry.path, entry.generation)):
                return None
            self._entries.move_to_end(key)
            known = entry.sha256
        if known is not None and reverify and compute:
            # Rot changes no stat field, so only a re-read can tell. A mismatch discards the
            # entry (never the source); the next request rebuilds it (#5156).
            actual = _verified_sha256(entry.path, size=entry.size,
                                      generation=entry.generation, cancelled=cancelled)
            if actual is None:
                return None
            if actual != known:
                with self._lock:
                    if self._entries.get(key) is entry:
                        entry.corrupt = True
                        self._delete(key)    # waits (stays corrupt) while a reader holds a lease
                return None
        if known is None and not compute:
            return None  # a request thread never hashes: the caller computes it elsewhere
        if known is None:
            known = _verified_sha256(entry.path, size=entry.size,
                                     generation=entry.generation, cancelled=cancelled)
            if known is None:
                return None
            with self._lock:
                if self._closed or self._entries.get(key) is not entry:
                    return None
                if entry.sha256 is None:
                    entry.sha256 = known
                    self._write_manifest()
                else:
                    known = entry.sha256
        return {"key": key, "digest": digest, "kind": kind, "size": entry.size,
                "sha256": known, "generation": entry.generation}

    def adopt_verified(self, source, generation, digest, kind, path, size, sha256, *,
                       route=None, cancelled=lambda: False) -> bool:
        """Publish one independently verified output as a reusable rendition.

        The received file is verified here first: exact declared size, full
        SHA-256 of its own bytes and a still-current source generation. Only
        then is it moved into a private job directory and recorded, so a
        stale, partial, conflicting or oversized file never becomes a cache
        hit. On ``True`` the cache owns the file; on ``False`` nothing was
        recorded and the caller still owns *path* and prepares locally.
        """
        key = worker.rendition_key(digest, kind, route=route)
        path = Path(path)
        if (not path.is_absolute() or not _HEX64.fullmatch(sha256 or "")
                or type(size) is not int or not 0 < size <= self._job_bytes):
            return False
        with self._lock:
            if (self._closed or self._pending is not None
                    or not self._current(source, generation) or not self._room()):
                return False
        if _verified_sha256(path, size=size, cancelled=cancelled) != sha256:
            return False
        directory = self._root / f"{_JOB_PREFIX}{secrets.token_hex(8)}"
        target = directory / "media.mp4"
        try:
            cache_privacy.ensure_private_directory(directory)
            store.move_file(path, target)  # same filesystem: atomic publication
        except OSError:
            try:
                shutil.copyfile(path, target)   # staged elsewhere: bounded copy
            except OSError:
                shutil.rmtree(directory, ignore_errors=True)
                return False
            try:
                path.unlink()
            except OSError:
                pass
        try:
            entry = _Entry(target, worker._generation(target), size, sha256=sha256, source=_source_id(source))
        except (OSError, portal_media.MediaError):
            shutil.rmtree(directory, ignore_errors=True)
            return False
        with self._lock:
            if self._closed or self._pending is not None:
                published = False
            else:
                self._entries[key] = entry
                self._entries.move_to_end(key)
                self._write_manifest()
                published = True
        if not published:
            shutil.rmtree(directory, ignore_errors=True)
        return published

    @contextmanager
    def lease(self, source, generation, digest, kind, *, route=None):
        """Hold a prepared path against eviction for one authorized range read.

        Caller must still check current room access on every read and use the
        returned output generation with the hardened ranged-file sender.
        """
        key = worker.rendition_key(digest, kind, route=route)
        entry = None
        if self._current(source, generation):
            with self._lock:
                candidate = self._entries.get(key)
                if (not self._closed and candidate is not None and not candidate.corrupt
                        and self._current(candidate.path, candidate.generation)):
                    entry = candidate
                    entry.leases += 1
                    self._entries.move_to_end(key)
        try:
            yield (entry.path, entry.generation) if entry is not None else None
        finally:
            if entry is not None:
                with self._lock:
                    entry.leases -= 1
                    self._finish_close()

    def _finish_close(self):
        """Release the latch at shutdown; verified outputs persist for reuse."""
        if not self._closed:
            return
        self._write_manifest()

    def close(self):
        """Cancel conversion; keep verified outputs for restart, active reads finish."""
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._finish_close()
