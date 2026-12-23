"""Run an accepted remote acquisition on this node and report to the room host (#589).

``WorkerService`` fences offers; this executor is its ``start``/``stop`` target.
It re-validates the canonical source locally (identity shape, canonical URL,
hash equals the offered key), runs the *same* isolated provider the local room
uses, hashes the verified media and reports ``report``/``finished``/``failed``
to the host through ``send_to_host``. It never queues anything itself and never
transfers the file: the host pulls verified media later by content key.

GTK-free; no network beyond the injected provider. Egress policy is the
provider's, unchanged.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import shutil
import threading
import time

import guest_messages
import link_acquisition as links
import mesh_acquisition_assignment as core
import mesh_acquisition_rpc as wire
import mesh_acquisition_transfer as transfer
import task_runtime
import update_admission

REPORT_INTERVAL = 1.0
RESULT_TTL = 1800.0  # a verified copy nobody collected is dropped (ticket lasts 900 s)
REAP_EVERY = 30.0
FINAL_ATTEMPTS = 3
FINAL_RETRY_SECONDS = 1.0
REMOVE_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.2)  # a sender that was just revoked releases its file within a chunk


def _remove_tree(path: Path) -> None:
    """Delete *path*, retrying while a just-revoked sender still holds a file (Windows refuses to delete it)."""
    for delay in (*REMOVE_DELAYS, None):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists() or delay is None:
            return
        time.sleep(delay)


class RemoteExecutor:
    def __init__(self, root: Path, provider, send_to_host: Callable[[str, dict], object], *,
                 server=None, clock: Callable[[], float] = time.monotonic,
                 retry_wait: Callable[[float], None] = time.sleep) -> None:
        self.server = server  # mesh_acquisition_transfer.TransferServer or None
        self.root = Path(root) / "remote"
        self.provider, self._send, self._clock, self._wait = provider, send_to_host, clock, retry_wait
        self.worker: wire.WorkerService | None = None
        self._lock = threading.Lock()
        self._runtime = task_runtime.shared()
        self._cancel: dict[str, threading.Event] = {}
        self._scopes: dict[str, task_runtime.Scope] = {}
        self._threads: dict[str, threading.Thread] = {}
        self.live: dict[str, dict] = {}  # job -> {kind, stage, received, total, rate}
        self.finished_at: dict[str, float] = {}
        self._last_reap = 0.0
        self.results: dict[str, tuple[int, Path, str, int]] = {}  # job -> (gen, file, sha256, size)
        self.sweep_orphans()  # nothing runs yet: a previous run's directories own nothing
        update_admission.shared.register_probe(self.update_busy)

    def update_busy(self) -> bool:
        """Protect running workers and verified media awaiting remote collection."""
        with self._lock:
            return bool(self._threads or self._cancel or self.results)

    def sweep_orphans(self) -> int:
        """Delete working directories no live job or verified result owns (e.g. left by
        a crash, or by a room host that vanished). Safe at startup and from reap()."""
        removed = 0
        try:
            entries = list(self.root.iterdir())
        except OSError:
            return 0
        with self._lock:
            owned = set(self.live) | set(self.results) | set(self._threads)
        for entry in entries:
            if entry.name not in owned and entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed

    def reap(self) -> list[str]:
        """Drop uncollected verified copies older than RESULT_TTL and any orphans."""
        now = self._clock()
        with self._lock:
            if now - self._last_reap < REAP_EVERY:
                return []
            self._last_reap = now
            stale = [job for job, at in self.finished_at.items()
                     if now - at > RESULT_TTL and job in self.results]
        for job in stale:
            self.discard(job)
        self.sweep_orphans()
        return stale

    def rows(self) -> list[dict]:
        """Redacted telemetry rows for jobs this node is running for another room."""
        self.reap()  # piggyback on the periodic telemetry poll: no extra thread
        with self._lock:
            return [{"id": job, "kind": data["kind"], "stage": data["stage"],
                     "received": data["received"], "total": data["total"],
                     "rate": data["rate"], "remote": True}
                    for job, data in self.live.items()]

    def _set_live(self, job: str, kind: str, stage: str, received=None, total=None, rate=None) -> None:
        with self._lock:
            self.live[job] = {"kind": kind, "stage": stage, "received": received,
                              "total": total, "rate": rate}

    def bind(self, worker: wire.WorkerService) -> None:
        self.worker = worker

    # -- WorkerService callbacks ---------------------------------------------
    def start(self, job: str, gen: int, key: str, kind: str, src: str, sender: str | None) -> None:
        cancel = threading.Event()
        scope = self._runtime.scope()
        with self._lock:
            self._cancel[job] = cancel
            self._scopes[job] = scope
        start_gate = threading.Event()

        def run(task_scope: task_runtime.Scope) -> None:
            start_gate.wait()
            self._run(job, gen, key, kind, src, sender, cancel, task_scope)

        thread = self._runtime.spawn_daemon(
            f"mesh-acquisition-{job}", scope,
            run,
            thread_name="mesh-remote-acquisition")
        if thread is None:
            cancel.set()
            scope.cancel()
            with self._lock:
                self._cancel.pop(job, None)
                self._scopes.pop(job, None)
            if self.worker is not None:
                self.worker.guard.done(job, gen)
            raise RuntimeError("mesh acquisition runtime is closed")
        with self._lock:
            self._threads[job] = thread
        start_gate.set()

    def ticket(self, job: str, gen: int) -> dict | None:
        """One-job download ticket for the host, only for the current verified result."""
        with self._lock:
            result = self.results.get(job)
        if self.server is None or result is None or result[0] != gen:
            return None
        _, path, _digest, size = result
        reply = {"port": self.server.port, "token": self.server.register(job, path, size),
                 "size": size, "ext": path.suffix.lower()}
        name = transfer.display_name(path.stem)  # optional display title; old hosts ignore it
        if name:
            reply["name"] = name
        return reply

    def discard(self, job: str) -> None:
        """Revoke the ticket and delete the verified file (cancel or host-finished)."""
        if self.server is not None:
            self.server.revoke(job)
        self.stop(job)
        with self._lock:
            result = self.results.pop(job, None)
            self.finished_at.pop(job, None)
        if result is not None:
            _remove_tree(self.root / job)

    def stop(self, job: str) -> None:
        if self.server is not None:
            self.server.revoke(job)
        with self._lock:
            event = self._cancel.get(job)
            scope = self._scopes.get(job)
        if event is not None:
            event.set()
        if scope is not None:
            scope.cancel()

    def join(self, timeout: float = 5.0) -> None:
        for thread in list(self._threads.values()):
            thread.join(timeout)

    # -- internals -----------------------------------------------------------
    def _notify(self, sender: str | None, message: dict, *, final: bool = False) -> bool:
        if not sender:
            return False
        for attempt in range(FINAL_ATTEMPTS if final else 1):
            try:
                reply = self._send(sender, message)
                if isinstance(reply, dict) and reply.get("ok"):
                    return True
            except Exception:  # noqa: BLE001 - host unreachable: lease expiry covers it
                pass
            if final and attempt + 1 < FINAL_ATTEMPTS:
                self._wait(FINAL_RETRY_SECONDS)
        return False

    def _run(self, job, gen, key, kind, src, sender, cancel, scope) -> None:
        directory = self.root / job
        last = [0.0]

        def cancelled() -> bool:
            return cancel.is_set() or scope.cancelled

        def report(stage: str, received: int = 0, total: int = 0) -> None:
            shown = {"resolving": "resolving", "metadata": "resolving", "downloading": "downloading",
                     "verifying": "verifying"}.get(stage)
            if shown:
                self._set_live(job, kind, shown, received or None, total or None)
            clean = lambda v: v if type(v) is int and 0 <= v <= core.MAX_BYTES else 0  # noqa: E731
            self._notify(sender, wire.build("report", job=job, gen=gen, stage=stage,
                                            received=clean(received), total=clean(total)))

        def stage(value: str) -> None:
            if cancelled():
                raise links.LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
            if value in core.STAGES[1:6]:
                last[0] = self._clock()
                report(value)

        def progress(received, total) -> None:
            if type(received) is int and 0 <= received <= core.MAX_BYTES:
                ok_total = total if type(total) is int and received <= total <= core.MAX_BYTES and total else None
                self._set_live(job, kind, "downloading", received, ok_total)  # local view is not throttled
            now = self._clock()
            if now - last[0] >= REPORT_INTERVAL:
                last[0] = now
                report("downloading", received, total or 0)

        try:
            source = links.Source(kind, src)
            if core.source_key(kind, src) != key or links.parse_link(source.url) != source:
                raise links.LinkError(422, "That link is not in a supported form.")
            if not self.provider.capabilities().get(kind):
                raise links.LinkError(503, guest_messages.LINK_DOWNLOADS_UNAVAILABLE)
            report("resolving")
            self.root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            links._reserve_cache_capacity(self.root.parent)
            shutil.rmtree(directory, ignore_errors=True)  # an earlier generation's leftovers
            directory.mkdir(parents=True, mode=0o700)
            path = links._safe_media(directory, Path(self.provider.acquire(
                source, directory, stage, progress, cancelled)))
            report("verifying")
            digest = links._sha256(path, cancelled)
            if cancelled():
                raise links.LinkError(409, guest_messages.DOWNLOAD_CANCELLED)
            size = path.stat().st_size
            with self._lock:
                self.results[job] = (gen, path, digest, size)
                self.finished_at[job] = self._clock()
            self._notify(sender, wire.build("finished", job=job, gen=gen, content=digest), final=True)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.results.pop(job, None)
            shutil.rmtree(directory, ignore_errors=True)
            if not cancelled() and not (isinstance(exc, links.LinkError) and exc.status == 409):
                self._notify(sender, wire.build("failed", job=job, gen=gen), final=True)
        finally:
            if cancelled():
                shutil.rmtree(directory, ignore_errors=True)
                with self._lock:
                    self.results.pop(job, None)
            if self.worker is not None:
                self.worker.guard.done(job, gen)
            with self._lock:
                self._cancel.pop(job, None)
                self._scopes.pop(job, None)
                self._threads.pop(job, None)
                self.live.pop(job, None)
