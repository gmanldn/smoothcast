"""Bounded asynchronous source verification before rendition cache admission.

Internal service for the authenticated local preview route. Callers must
resolve complete media from the current owner on every request/lease. Never
accept a client-provided digest or return a filesystem path to the browser.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import os
from pathlib import Path
import threading

import error_log
import mesh_rendition_reuse
import task_runtime

import portal_local_probe
import portal_local_rendition as worker
import portal_local_tracks
from portal_local_rendition_cache import RenditionCache


class Leased(tuple):
    """``(path, output generation)`` plus how that exact output was produced (#5153)."""

    def __new__(cls, hit, mode):
        self = super().__new__(cls, hit)
        self.mode = mode
        return self


class RenditionAdmission:
    """One full-file verification at a time, with bounded generation receipts."""

    def __init__(self, directory, *, max_identities=64, verify=worker.verified_digest,
                 cache_factory=RenditionCache, probe=portal_local_probe.probe):
        if type(max_identities) is not int or not 1 <= max_identities <= 256:
            raise ValueError("invalid verification capacity")
        self._cache = cache_factory(directory)
        self._verify = verify
        self._probe = probe
        self._capacity = max_identities
        self._lock = threading.Lock()
        self._receipts = OrderedDict()
        self._facts = OrderedDict()
        self._refusals = OrderedDict()
        self._pending = None
        self._offering = False
        self._closed = False
        self._cancel = threading.Event()

    @staticmethod
    def _identity(source, generation, kind):
        source = Path(source)
        if (not source.is_absolute() or not isinstance(generation, str)
                or len(generation) != 64 or any(c not in "0123456789abcdef" for c in generation)
                or kind not in {"audio", "video"}):
            raise ValueError("invalid source identity")
        return source, generation, kind

    def request(self, source, generation, kind, *, retry=False, route=None, audio=None):
        """Nonblocking admission; route is a trusted generation-bound plan.

        Full-source verification and bounded track evidence are shared across
        profiles, but output leases, track choices and failures are per profile.
        Never accept a client-built route or an unverified track index: *audio*
        is resolved here against this generation's own probe evidence.
        """
        key = self._identity(source, generation, kind)
        if audio is not None and route is not None:
            raise ValueError("one local rendition takes a track or a route, never both")
        worker.rendition_key("0" * 64, kind, route=route)  # validate before scheduling work
        if not RenditionCache._current(key[0], generation):
            return "stale"
        with self._lock:
            if self._closed:
                return "closed"
            if audio is not None:
                if key not in self._facts:
                    # Evidence is not ready: schedule the shared worker and let
                    # the caller poll rather than guess a soundtrack.
                    return self._schedule(key, verify=True)
                facts = self._facts[key]
                self._facts.move_to_end(key)
                route, reason = portal_local_tracks.audio_choice(facts, kind, audio)
                if route is None:
                    self._bounded(self._refusals, key, reason)
                    return "unsupported"
                self._refusals.pop(key, None)
            if key in self._receipts:
                digest = self._receipts[key]
                self._receipts.move_to_end(key)
                if digest is not None:
                    options = {"route": route} if route is not None else {}
                    return self._cache.request(key[0], generation, digest, kind, retry=retry, **options)
                if not retry:
                    return "failed"
            if self._pending is not None:
                return "verifying" if self._pending == key else "busy"
            return self._schedule(key, verify=True)

    def describe(self, source, generation, kind):
        """``("ready", rows)`` once this generation's track evidence is known.

        Evidence is a bounded probe of the exact file generation, so listing
        soundtracks never hashes a whole film, never encodes, never blocks and
        never invents a track list.
        """
        key = self._identity(source, generation, kind)
        if not RenditionCache._current(key[0], generation):
            return "stale", None
        with self._lock:
            if self._closed:
                return "closed", None
            if key in self._facts:
                facts = self._facts[key]
                self._facts.move_to_end(key)
                return "ready", portal_local_tracks.audio_menu(facts, kind)
            return self._schedule(key, verify=False), None

    def refusal(self, source, generation, kind):
        """Honest reason for the last refused track choice, or ``""`` (#5030)."""
        key = self._identity(source, generation, kind)
        with self._lock:
            reason = self._refusals.get(key, "")
        return reason if isinstance(reason, str) else ""

    def _bounded(self, table, key, value):
        """Insert into a bounded, oldest-first receipt table. Caller holds the lock."""
        table[key] = value
        while len(table) > self._capacity:
            table.popitem(last=False)

    def _schedule(self, key, *, verify):
        """Own the shared verify and/or probe worker. Caller holds the lock."""
        if self._pending is not None:
            return "verifying" if self._pending == key else "busy"
        if verify:
            # A fresh digest supersedes any older receipt, but the evidence for
            # this same generation stays valid and is refreshed by the probe.
            self._receipts.pop(key, None)
        self._refusals.pop(key, None)
        self._pending = key
        try:
            runtime = task_runtime.shared()
            scope = runtime.scope(deadline=120.0)
            thread = runtime.spawn_daemon("local-verify", scope,
                                          lambda job_scope: self._work(key, job_scope, verify),
                                          run_after_cancel=True)
            if thread is None:
                raise RuntimeError("runtime unavailable")
        except RuntimeError:
            self._pending = None
            return "busy"
        return "verifying"

    def _work(self, key, scope, verify):
        source, generation, kind = key
        digest = None
        facts = None
        def cancelled():
            return self._cancel.is_set() or scope.cancelled

        try:
            if cancelled():
                return
            if verify:
                candidate = self._verify(source, generation, cancelled=cancelled)
                worker.rendition_key(candidate, kind)  # strict full digest syntax
                if not cancelled() and RenditionCache._current(source, generation):
                    digest = candidate
            if (not verify or digest is not None) and not cancelled():
                # Bounded probe evidence for this exact generation; a failed or
                # empty probe means "no selectable tracks", never a guess.
                facts = self._probe(source, generation, cancelled=cancelled)
        except Exception:  # noqa: BLE001 - worker failure releases admission
            if not cancelled():
                error_log.log_throttled("local-verify",
                                        error_log.site_tag("local_verify") + "Local media verification failed",
                                        code="runtime.background_job_failed")
        finally:
            with self._lock:
                self._pending = None
                if not self._closed:
                    if verify:
                        self._bounded(self._receipts, key, digest if not cancelled() else None)
                    if facts is not None and not cancelled():
                        self._bounded(self._facts, key, facts if isinstance(facts, dict) else {})

    @contextmanager
    def lease(self, source, generation, kind, *, route=None, audio=None):
        """Ready-only serving lease; never hash, encode or trust a caller digest."""
        key = self._identity(source, generation, kind)
        if audio is not None and route is not None:
            raise ValueError("one local rendition takes a track or a route, never both")
        worker.rendition_key("0" * 64, kind, route=route)
        with self._lock:
            digest = None if self._closed else self._receipts.get(key)
            if digest is not None:
                self._receipts.move_to_end(key)
                if audio is not None:
                    # The same generation-bound evidence decides the route, so a
                    # read can only ever serve the rendition the client was told.
                    facts = self._facts.get(key)
                    route, _reason = (portal_local_tracks.audio_choice(facts, kind, audio)
                                      if facts is not None else (None, ""))
                    if route is not None:
                        self._facts.move_to_end(key)
        if digest is None:
            yield None
            return
        options = {"route": route} if route is not None else {}
        with self._cache.lease(key[0], generation, digest, kind, **options) as hit:
            # Same route as the held output, so the mode can never describe another one.
            yield hit if hit is None else Leased(hit, worker.profile_mode(route))

    def offer(self, source, generation, key):
        """Reuse identity of the default rendition *key* for an authorised peer (#5065).

        Answers only from a full-source receipt and an output digest this node already
        holds: the calling request thread never verifies a source, prepares an output,
        hashes or accepts a digest from the caller. An output not hashed yet is hashed
        once on a runtime worker, so that question answers ``None`` and a later one hits.
        """
        try:
            wanted = os.path.realpath(self._identity(source, generation, "video")[0])
        except (ValueError, OSError):
            return None
        with self._lock:
            held = [] if self._closed else [
                (path, kind, digest) for (path, held_generation, kind), digest
                in self._receipts.items() if held_generation == generation and digest is not None]
        for path, kind, digest in held:  # receipts keep the route's own spelling of the path
            if worker.rendition_key(digest, kind) != key or os.path.realpath(path) != wanted:
                continue
            found = mesh_rendition_reuse.offer(self._cache, path, generation, digest, kind,
                                               compute=False)
            if found is None:
                self._hash_for_offer(path, generation, digest, kind)
            return found
        return None

    def _hash_for_offer(self, path, generation, digest, kind):
        """Record one output digest off the request path; one at a time, never queued."""
        with self._lock:
            if self._closed or self._offering:
                return
            self._offering = True

        def work(scope):
            try:
                mesh_rendition_reuse.offer(
                    self._cache, path, generation, digest, kind,
                    cancelled=lambda: self._cancel.is_set() or scope.cancelled)
            finally:
                with self._lock:
                    self._offering = False

        try:
            runtime = task_runtime.shared()
            started = runtime.spawn_daemon("rendition-offer", runtime.scope(deadline=120.0), work)
        except RuntimeError:
            started = None
        if started is None:
            with self._lock:
                self._offering = False

    def forget(self, sources):
        """Remove the outputs that serve only these source files; False while any is owed (#10559)."""
        return self._cache.forget(sources)

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            self._receipts.clear()
            self._facts.clear()
            self._refusals.clear()
        self._cache.close()
