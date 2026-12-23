"""Reuse an already completed local playback probe without blocking casting."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
import os
from pathlib import Path
import threading

import media_index
import media_probe_facts

MAX_PENDING = 8
MAX_RECENT = 512


def file_identity(path):
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _submit(work):
    import task_runtime
    runtime = task_runtime.shared()
    future = runtime.submit("disk", runtime.scope(deadline=60.0), lambda scope: work())
    return future if future is not None else False


class LocalProbeHarvester:
    def __init__(self, *, index=None, submit=_submit, key_of=media_index.content_key):
        self.index = index or media_index.MediaIndexStore()
        self.submit, self.key_of = submit, key_of
        self._lock = threading.Lock()
        self._pending = set()
        self._recent = OrderedDict()

    def observe(self, path, identity, data):
        """Snapshot only bounded useful evidence before admission; no I/O here."""
        if identity is None:
            return
        with self._lock:
            if identity in self._pending or len(self._pending) >= MAX_PENDING:
                return
            recent = self._recent.get(identity)
            self._pending.add(identity)

        started = threading.Event()

        def work():
            started.set()
            saved = False
            known, finite = {}, False
            try:
                if file_identity(path) != identity:
                    return
                key = recent[0] if recent is not None else self.key_of(path)
                if key is None or file_identity(path) != identity:
                    return
                previous = self.index.get(key) if summary is not None else None
                if summary is not None and previous is None:
                    saved = self.index.put(key, summary)
                else:
                    # Enrich technical fields without replacing established
                    # timeline evidence from the unchanged file.
                    saved = not facts or self.index.put_facts(key, facts)
                if saved:
                    saved = False
                    # Read the actual accumulated, validated evidence after a
                    # successful save; never memoize an unsuccessful write.
                    known = self.index.get_facts(key)
                    finite = self.index.get(key) is not None
                    saved = True
            finally:
                with self._lock:
                    self._pending.discard(identity)
                    if saved:
                        self._recent[identity] = (key, finite, known)
                        self._recent.move_to_end(identity)
                        while len(self._recent) > MAX_RECENT:
                            self._recent.popitem(last=False)

        try:
            summary = media_index.parse_probe(data)
            facts = summary.facts if summary is not None else media_probe_facts.extract(data)
            with self._lock:
                if recent is not None:
                    _, finite, known = recent
                    if ((summary is None or finite)
                            and media_probe_facts.merge(known, facts) == known):
                        self._recent.move_to_end(identity)
                        self._pending.discard(identity)
                        return
            if summary is not None or facts:
                admitted = self.submit(work)
                if isinstance(admitted, Future):
                    def settled(_future):
                        # A queued task may expire before the runtime calls work.
                        # Its finally block never ran; release just that reservation.
                        if not started.is_set():
                            with self._lock:
                                self._pending.discard(identity)
                    admitted.add_done_callback(settled)
                if admitted is not False:
                    return
        except Exception:  # noqa: BLE001 - harvesting is never playback authority
            import error_log
            error_log.log_throttled("knowledge.harvest", "Background media probe harvest failed",
                                    code="knowledge.harvest_failed")
        with self._lock:
            self._pending.discard(identity)


_HARVESTER = LocalProbeHarvester()


def observe(path, identity, data):
    # Test suites use explicit injected harvesters, never global background IO.
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") != "1":
        _HARVESTER.observe(path, identity, data)
