"""Private prepared generated artwork; queue and Live use the same worker cache.

Only positive generated art is persisted. Sidecars remain path-specific and
are checked before any cached result; settings and source replacement cannot
reuse the wrong image. All methods are for existing background workers.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import threading

import cache_privacy
import portal_cover
import queue_metadata
import store

MAX_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 256


class PreparedCoverCache:
    def __init__(self, root=None, *, max_bytes=MAX_BYTES, max_entries=MAX_ENTRIES,
                 generate=portal_cover.generate_art):
        if root is None:
            import paths
            root = paths.cache_dir() / "prepared-covers"
        self.root = Path(root)
        self.max_bytes = max(0, min(MAX_BYTES, int(max_bytes)))
        self.max_entries = max(0, min(MAX_ENTRIES, int(max_entries)))
        self._generate = generate
        self._lock = threading.Lock()

    def _target(self, fingerprint, audio):
        # No file paths, titles or receiver identities in persistent names.
        key = hashlib.sha256(repr((1 if audio else 2, fingerprint, bool(audio))).encode("ascii")).hexdigest()
        return self.root / (key + ".art")

    def cached_generated(self, cover):
        """Read prepared bytes only; never decode on a peer request."""
        if self.root.is_symlink() or (cover.audio and not cover.embedded):
            return None
        fingerprint = queue_metadata.file_fingerprint(cover.path)
        if fingerprint is None:
            return None
        hit = portal_cover._read(self._target(fingerprint, cover.audio))
        return hit if queue_metadata.file_fingerprint(cover.path) == fingerprint else None

    def resolve(self, cover, *, cancelled=lambda: False, peer_art=None, catalogue_art=None):
        """Return valid art for the exact current file, never wait for another job."""
        if cancelled():
            return None
        fingerprint = queue_metadata.file_fingerprint(cover.path)
        if fingerprint is None:
            return None

        def current():
            return not cancelled() and queue_metadata.file_fingerprint(cover.path) == fingerprint

        sidecar = portal_cover.find_sidecar(cover)
        if sidecar is not None:
            return sidecar if current() else None
        if cover.audio and not cover.embedded:
            return None
        if not current():
            return None
        # A cached or peer-generated opening frame is not catalogue artwork.
        # The separately keyed catalogue cache is consulted before either.
        if catalogue_art is not None and not cover.audio:
            qualified = catalogue_art(cover, lambda: not current())
            if not current():
                return None
            if qualified is not None:
                return qualified
        target = self._target(fingerprint, cover.audio)
        hit = None if self.root.is_symlink() else portal_cover._read(target)
        if hit is not None:
            return hit if current() else None
        if peer_art is not None and current():
            try:
                remote = peer_art(cover)
            except Exception:  # noqa: BLE001 - optional peer lookup must not prevent local generation
                remote = None
            if remote is not None and current():
                return remote  # never persist peer bytes beyond current sharing authority
        if not current():
            return None
        art = self._generate(cover)
        if art is None or not current():
            return None
        if (not isinstance(art.data, bytes) or not 0 < len(art.data) <= portal_cover.MAX_ART_BYTES
                or portal_cover._sniff(art.data) != art.mime):
            return None
        self._save(target, art.data)
        return art if current() else None

    def _save(self, target, data):
        if not self.max_entries or len(data) > self.max_bytes:
            return
        with self._lock:
            try:
                if self.root.is_symlink():
                    return
                cache_privacy.ensure_private_directory(self.root)
                store.replace_bytes(target, data, durable=False)
                self._evict()
            except OSError:
                pass  # a reconstructible cache must not interrupt playback

    def _evict(self):
        entries = []
        for item in self.root.glob("*.art"):
            if item.is_symlink() or not item.is_file():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            entries.append((stat.st_mtime_ns, item, stat.st_size))
        total, count = sum(row[2] for row in entries), len(entries)
        for _, item, size in sorted(entries):
            if total <= self.max_bytes and count <= self.max_entries:
                break
            try:
                item.unlink()
            except OSError:
                continue
            total -= size
            count -= 1
