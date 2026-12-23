"""Fast pre-upload existence check (#1244, #366, #414).

Before a browser moves any bytes it sends the file's ``content_key``
(``qh:<hex32>``, see ``fingerprint``) and exact size. This module answers from
**indexes only** - no hashing, disk scan or network on the request path - which
tier already holds that content:

``upload``  the caller's own earlier finished upload (reuse handle: its id)
``library`` a shared folder on this computer
``cache``   the verified house cache on this computer (copied from a peer)
``mesh``    another house computer's replicated library (last known)

and otherwise ``status: "upload"`` so the normal upload runs. A ``seen``
answer means the caller uploaded it before but the bytes are gone; it never
carries a skip handle.

Safety: a claimed key is only a claim. Hits never reveal paths, peers or other
owners' names; the ``upload`` tier is owner-bound (a forged key for someone
else's upload is a miss); library/cache/mesh tiers need ``media:read`` and
name only the content key, which a client must still redeem through the
authorised ``queue_add_key``/``play_key`` actions, where the bytes are verified
(``house_fetch`` hashes before promotion). Uploaded keys are computed by the
server from its own bytes and re-checked against size/mtime, never taken from
the client. Any failure or exhausted time budget answers "upload".
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import threading
import time
from typing import Callable

import fingerprint

BUDGET_S = 0.25            # beyond this the check gives up and the upload proceeds
MAX_KNOWN = 2048


class ProbeError(ValueError):
    """A malformed probe request (HTTP 400)."""


class UploadProbe:
    def __init__(self, *, uploads=None, resolve_local: Callable[[str], Path | None] | None = None,
                 peers_with: Callable[[str], list] | None = None,
                 cache_dir: Callable[[], Path | None] | None = None,
                 keys=None, clock: Callable[[], float] = time.monotonic) -> None:
        self.uploads, self.resolve_local, self.peers_with = uploads, resolve_local, peers_with
        self.cache_dir = cache_dir
        self.keys = keys if keys is not None else fingerprint.KEYS
        self.clock = clock
        self._sources = None
        self._known: dict[str, str] = {}       # upload id -> key last verified from its bytes
        self._lock = threading.Lock()

    # -- warming ---------------------------------------------------------
    def warm(self, path: str | os.PathLike[str]) -> None:
        """Start background hashing of a finished upload so the next probe can hit."""
        try:
            self.keys.get(path)
        except Exception:  # noqa: BLE001 - warming is best effort
            import error_log
            error_log.log_throttled("upload.warm", "Upload fingerprint warm-up failed",
                                    code="upload.warm_failed")

    # -- tiers (index lookups only) --------------------------------------
    def _own_upload(self, owner: str, key: str, size: int) -> dict | None:
        if self.uploads is None:
            return None
        seen = False
        for upload_id, path in self.uploads.reusable(owner, size):
            have = None
            if path is not None:
                try:
                    info = os.lstat(path)
                except OSError:
                    info = None
                if info is not None and stat.S_ISREG(info.st_mode) and info.st_size == size:
                    have = self.keys.get(path)          # non-blocking; None until hashed
                    if have is not None:
                        with self._lock:
                            self._known[upload_id] = have
                            while len(self._known) > MAX_KNOWN:
                                self._known.pop(next(iter(self._known)))
                    if have == key:
                        return {"status": "have", "tier": "upload", "upload_id": upload_id}
                    continue                             # present, different or not yet hashed
            with self._lock:
                seen = seen or self._known.get(upload_id) == key
        return {"status": "seen", "tier": "receipt"} if seen else None

    def _library(self, key: str, size: int) -> dict | None:
        if self.resolve_local is None:
            return None
        path = self.resolve_local(key)
        try:
            return ({"status": "have", "tier": "library", "key": key}
                    if path is not None and os.stat(path).st_size == size else None)
        except OSError:
            return None

    def _cache(self, key: str, size: int) -> dict | None:
        directory = self.cache_dir() if self.cache_dir is not None else None
        if directory is None:
            return None
        try:
            for path in Path(directory).glob(key[3:] + ".*"):
                if path.name.endswith(".part"):
                    continue
                info = os.lstat(path)
                if stat.S_ISREG(info.st_mode) and info.st_size == size:
                    return {"status": "have", "tier": "cache", "key": key}
        except OSError:
            return None
        return None

    def _mesh(self, key: str, size: int) -> dict | None:
        if self.peers_with is None:
            return None
        return ({"status": "have", "tier": "mesh", "key": key, "last_known": True}
                if self.peers_with(key) else None)

    # -- entry point -----------------------------------------------------
    def probe(self, owner: str, key: object, size: object, *, can_read_library: bool) -> dict:
        key = fingerprint.valid_key(key)
        if key is None or type(size) is not int or not 0 < size < 2 ** 53:
            raise ProbeError("A valid content key and size are required")
        started = self.clock()
        stages = [lambda: self._own_upload(owner, key, size)]
        if can_read_library:
            stages += [lambda: self._library(key, size), lambda: self._cache(key, size),
                       lambda: self._mesh(key, size)]
        seen = None
        for stage in stages:
            if self.clock() - started > BUDGET_S:
                break
            try:
                answer = stage()
            except Exception:  # noqa: BLE001 - an index fault must fall back to a normal upload
                continue
            if answer is None:
                continue
            if answer["status"] == "seen":
                seen = answer                            # keep looking for a live copy
                continue
            return answer
        return seen or {"status": "upload"}


def for_server(server) -> UploadProbe:
    """The probe wired to a portal server's current library/mesh/upload services."""
    mesh = getattr(server, "mesh_files", None)
    library = getattr(server, "library_browser", None)
    probe = server.__dict__.get("_upload_probe")
    sources = (getattr(server, "uploads", None), mesh, library)
    if probe is None or probe._sources != sources:
        probe = UploadProbe(
            uploads=sources[0],
            resolve_local=getattr(mesh, "resolve_local", None),
            peers_with=getattr(mesh, "peers_with", None),
            cache_dir=(lambda: library.cache_dir) if library is not None else None)
        probe._sources = sources
        server.__dict__["_upload_probe"] = probe
    return probe
