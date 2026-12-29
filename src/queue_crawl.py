"""Low-priority background crawl of Up Next items (#423, #2071).

When an item is queued: probe it once (duration/start/end/chapters, stored by
content key) and pre-generate its scrub stills (``still_index``), so the Live
pane scrub preview and the next item's start are instant. Policy:

* bounded concurrency (default one job), decode at low CPU priority;
* ``sync(queue)`` is idempotent and is the only mutation hook: new paths are
  queued, paths that left the queue are cancelled (their files are kept until
  cap eviction, so re-adding is instant);
* nothing starts or continues while ``busy()`` (a cast is starting) or while
  ``load_ok()`` is false (host load / available RAM); a gated job returns to
  waiting and is retried by a timer;
* restart-safe by construction: results live on disk, so a fresh crawler
  skips every probe and still that already exists.

No GTK; threads come only from the injected ``submit`` admission.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import threading
from typing import Any, Callable, Iterable

import media_index
import media_probe_runner
import still_index

MAX_QUEUE = 200
RETRY_SECONDS = 15.0
MAX_LOAD_PER_CPU = 1.5
MIN_AVAILABLE_MB = 600


def host_load_ok(*, loadavg=None, cpus: int | None = None,
                 meminfo: Callable[[], str] | None = None) -> bool:
    """False when the 1-minute load per CPU or available RAM says the host is busy."""
    try:
        sample = loadavg if loadavg is not None else getattr(os, "getloadavg", None)
        if sample is not None and sample()[0] / max(1, cpus or os.cpu_count() or 1) > MAX_LOAD_PER_CPU:
            return False
    except (OSError, AttributeError):
        pass
    try:
        text = meminfo() if meminfo else open("/proc/meminfo", encoding="ascii").read()
        for line in text.splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 >= MIN_AVAILABLE_MB
    except (OSError, ValueError, IndexError):
        pass
    return True


def thread_submit(work: Callable) -> bool:
    """Tracked dedicated worker, never the cast-start or shared task lanes."""
    import task_runtime

    runtime = task_runtime.shared()
    return runtime.spawn_daemon("queue-crawl", runtime.scope(), lambda _scope: work(),
                                thread_name="queue-crawl", run_after_cancel=True) is not None


@dataclass
class Job:
    path: str
    state: str = "queued"       # queued | probing | indexing | waiting | ready | failed
    key: str | None = None
    summary: media_index.MediaSummary | None = None
    have: int = 0
    total: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    running: bool = False
    prepared: bool = False


class QueueCrawler:
    def __init__(self, submit: Callable[[Callable], object], *,
                 store: media_index.MediaIndexStore | None = None,
                 stills: still_index.StillStore | None = None,
                 key_of: Callable[[str], str | None] = media_index.content_key,
                 probe: Callable[..., media_index.MediaSummary | None] = media_index.run_probe,
                 decoder: Callable = still_index.default_decoder,
                 busy: Callable[[], bool] = lambda: False,
                 load_ok: Callable[[], bool] = host_load_ok,
                 later: Callable[[float, Callable], object] | None = None,
                 max_concurrent: int = 1,
                 on_change: Callable[[], object] | None = None,
                 prepare: Callable | None = None) -> None:
        self._submit = submit
        self._on_change = on_change
        self._prepare = prepare
        self.store = store or media_index.MediaIndexStore()
        self.stills = stills or still_index.StillStore()
        self._key_of, self._probe, self._decoder = key_of, probe, decoder
        self._busy, self._load_ok = busy, load_ok
        self._later = later or self._timer
        self._max = max(1, min(2, max_concurrent))
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._retry: object | None = None
        self._closed = False
        # Removed jobs still occupy a slot until their worker actually exits.
        self._running = 0

    @staticmethod
    def _timer(delay: float, fn: Callable):
        timer = threading.Timer(delay, fn)
        timer.daemon = True
        timer.start()
        return timer

    def _allowed(self) -> bool:
        try:
            return not self._busy() and bool(self._load_ok())
        except Exception:  # noqa: BLE001 - a broken gate means "not now", never a crash
            return False

    # -- queue hook ---------------------------------------------------------
    def sync(self, queue: Iterable[str], now_playing: str | None = None) -> None:
        """Reconcile with the queue: add new items, cancel removed ones."""
        wanted = list(dict.fromkeys(str(p) for p in queue))[:MAX_QUEUE]
        if now_playing in wanted:           # next items first, the playing one last
            i = wanted.index(now_playing)
            wanted = wanted[i + 1:] + wanted[:i] + [now_playing]
        with self._lock:
            if self._closed:
                return
            for path in [p for p in self._jobs if p not in wanted]:
                job = self._jobs.pop(path)
                job.cancel.set()
            for path in wanted:
                self._jobs.setdefault(path, Job(path))
            self._order = wanted
        self._pump()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for job in self._jobs.values():
                job.cancel.set()
            retry, self._retry = self._retry, None
        cancel = getattr(retry, "cancel", None)
        if callable(cancel):
            cancel()

    # -- scheduling ---------------------------------------------------------
    def _pump(self) -> None:
        while True:
            with self._lock:
                if self._closed:
                    return
                pending = [self._jobs[p] for p in self._order
                           if p in self._jobs and not self._jobs[p].running
                           and self._jobs[p].state in ("queued", "waiting")]
                if self._running >= self._max or not pending:
                    return
                if not self._allowed():
                    self._schedule_retry()
                    return
                job = pending[0]
                job.running = True
                self._running += 1
            try:
                if self._submit(lambda job=job: self._run(job)) is False:
                    raise RuntimeError("crawl worker admission refused")
            except Exception:  # noqa: BLE001 - admission refused: try again later
                with self._lock:
                    if job.running:
                        job.running = False
                        self._running -= 1
                    self._schedule_retry()
                return

    def _schedule_retry(self) -> None:
        if self._retry is None and not self._closed:
            self._retry = self._later(RETRY_SECONDS, self._retry_fired)

    def _retry_fired(self) -> None:
        with self._lock:
            self._retry = None
        self._pump()

    # -- one job ------------------------------------------------------------
    def _run(self, job: Job) -> None:
        try:
            self._work(job)
        except Exception:  # noqa: BLE001 - the crawl must never affect casting
            job.state = "failed"
        finally:
            with self._lock:
                job.running = False
                self._running -= 1
            self._changed()
            self._pump()

    def _changed(self) -> None:
        """Tell the host a status field moved (job finished, paused or failed)."""
        if self._on_change is not None and not self._closed:
            try:
                self._on_change()
            except Exception:  # noqa: BLE001 - observers must never break the crawl
                import error_log
                error_log.log_throttled("queue-crawl-observer",
                                        error_log.site_tag("queue_crawl_observer") + "Up Next crawl observer failed",
                                        code="runtime.background_job_failed")

    def _work(self, job: Job) -> None:
        cancelled = job.cancel.is_set
        if cancelled():
            return
        job.state = "probing"
        job.key = job.key or self._key_of(job.path)
        if job.key is None:
            job.state = "failed"
            return
        summary = self.store.get(job.key)
        if summary is None:
            if not self._allowed():
                job.state = "waiting"
                return
            extra: dict[str, Any] = {"index": self.store, "key": job.key} if self._probe is media_index.run_probe else {}
            try:
                summary = media_probe_runner.in_background(
                    self._probe, job.path, stop=job.cancel, cancel=job.cancel, **extra)
            except media_probe_runner.ProbeBusy:
                job.state = "waiting"
                return
            if cancelled():
                return
            if summary is None:
                job.state = "failed"
                return
            self.store.put(job.key, summary)
        job.summary = summary
        if self._prepare is not None and not job.prepared:
            self._changed()  # publish the duration before optional artwork work
            if cancelled():
                return
            if not self._allowed():
                job.state = "waiting"
                return
            try:
                self._prepare(job.path, summary, cancelled)
            except media_probe_runner.ProbeBusy:
                job.state = "waiting"
                return
            except Exception:  # noqa: BLE001 - optional enrichment must not stop the crawl
                import error_log
                error_log.log_throttled("queue-prepare",
                                        error_log.site_tag("queue_crawl_prepare") + "Queued media enrichment failed",
                                        code="runtime.background_job_failed")
            if cancelled():
                return
            job.prepared = True
        if summary.video_stream is None:        # audio only: no stills to index
            job.state = "ready"
            return
        job.state = "indexing"
        self._changed()                      # duration/start/end are known now
        step_times = still_index.plan(summary.duration)[1]
        job.total = len(step_times)
        result = still_index.build(
            self.stills, job.key, job.path, summary.duration, summary.video_stream,
            decoder=self._decoder, cancelled=cancelled,
            pause=lambda: not self._allowed())
        job.have = self.stills.progress(job.key, summary.duration)[0]
        if result == "done":
            job.state = "ready"
        elif result == "paused":
            job.state = "waiting"
        elif result == "failed":
            job.state = "failed"
        with self._lock:
            keys = [j.key for j in self._jobs.values() if j.key]
        self.stills.evict(protect=keys)

    # -- readers (cast path and Live pane) -----------------------------------
    def status(self, path: str) -> dict | None:
        """Small JSON-safe status; no keys or paths leave this module."""
        with self._lock:
            job = self._jobs.get(str(path))
        if job is None:
            return None
        out = {"state": "ready" if job.state == "ready" else
               "indexing" if job.state in ("probing", "indexing") else job.state}
        if job.summary is not None:
            out.update(duration=job.summary.duration, start=job.summary.start,
                       end=job.summary.end)
            if job.state != "ready" and job.key:
                job.have = self.stills.progress(job.key, job.summary.duration)[0]
            out["stills"] = {"have": job.have, "total": job.total}
        return out

    def summary(self, path: str) -> media_index.MediaSummary | None:
        with self._lock:
            job = self._jobs.get(str(path))
        return job.summary if job else None

    def still_near(self, path: str, position: float):
        """(actual position, JPEG bytes) from the index, or None."""
        with self._lock:
            job = self._jobs.get(str(path))
        if job is None or not job.key:
            return None
        return self.stills.lookup(job.key, position)

    def known_key(self, path: str) -> str | None:
        """Opaque content key once the crawl has computed it (never sent to browsers)."""
        with self._lock:
            job = self._jobs.get(str(path))
        return job.key if job else None
