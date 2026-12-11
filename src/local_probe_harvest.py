"""Reuse an already completed local playback probe without blocking casting."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
import hashlib
import json
import os
from pathlib import Path
import threading

import media_index
import media_probe_facts

MAX_PENDING = 8
MAX_RECENT = 512
MAX_SIGNATURES = 8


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
            self._pending.add(identity)
            recent = self._recent.get(identity)

        started = threading.Event()

        def work():
            started.set()
            saved = False
            try:
                if file_identity(path) != identity:
                    return
                key = self.key_of(path)
                if key is None or file_identity(path) != identity:
                    return
                if summary is not None and (recent is None or not recent[0]):
                    previous = self.index.get(key)
                    saved = previous == summary or self.index.put(key, summary)
                elif summary is not None and self.index.get(key) is None:
                    saved = self.index.put(key, summary)
                else:
                    # A later technical observation supplements, never resets,
                    # the already measured timeline.
                    saved = self.index.put_facts(key, facts)
            finally:
                with self._lock:
                    self._pending.discard(identity)
                    if saved:
                        signatures = recent[1] if recent is not None else ()
                        signatures = tuple(sig for sig in signatures if sig != signature)
                        finite = summary is not None or (recent is not None and recent[0])
                        self._recent[identity] = (finite, (*signatures, signature)[-MAX_SIGNATURES:])
                        self._recent.move_to_end(identity)
                        while len(self._recent) > MAX_RECENT:
                            self._recent.popitem(last=False)

        try:
            summary = media_index.parse_probe(data)
            facts = summary.facts if summary is not None else media_probe_facts.extract(data)
            signature = hashlib.sha256(json.dumps(facts, sort_keys=True,
                                                separators=(",", ":")).encode("utf-8")).digest()
            with self._lock:
                if recent is not None and (summary is None or recent[0]) and signature in recent[1]:
                    # Only duplicate technical evidence is terminal. The same
                    # facts may later carry a newly measured finite timeline.
                    if identity in self._recent:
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
