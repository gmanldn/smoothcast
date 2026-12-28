"""Bounded, append-efficient application-wide error log.

Normal entries append exactly once. Oversized logs compact atomically to a
bounded recent tail; loading a huge old log never reads its entire history.
Safe to call from any thread and does not import or launch GTK.
"""
from __future__ import annotations

from collections import deque
import paths
import datetime as _dt
import os
import pathlib
import re
import sys
import tempfile
import threading
import traceback
from types import TracebackType
from typing import Optional, cast

import command_trace
import store
import log_jsonl

ExceptionDetails = tuple[type[BaseException], BaseException, TracebackType | None]

MAX_LINES = 10000
# Hysteresis: compact at 4 MiB, retaining at most 2 MiB so a sustained
# failure burst amortises the occasional full rewrite rather than writing
# 10,000 lines for every new error.
MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_RETAIN_BYTES = 2 * 1024 * 1024
MAX_ENTRY_BYTES = 16 * 1024
FILENAME = "errors.log"
# Opt-in machine-readable mode: SMOOTHCAST_LOG_FORMAT=jsonl writes one JSON object per entry.
FORMAT_ENV = "SMOOTHCAST_LOG_FORMAT"


def _default_path() -> pathlib.Path:
    """The user's error log, except under ``python -m unittest``.

    Only pytest loads tests/conftest.py, which swaps HOME. A unittest run would
    otherwise file its injected failures in the real log and telemetry (#8844).
    """
    if sys.argv and sys.argv[0].endswith("-m unittest"):
        return pathlib.Path(tempfile.mkdtemp(prefix="smoothcast-unittest-")) / FILENAME
    return paths.config_dir() / FILENAME


class ErrorLog:
    def __init__(self, path: Optional[pathlib.Path | str] = None) -> None:
        if path is None:
            path = _default_path()
        self._path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._lines: deque[str] = deque()
        self._retained_bytes = 0
        self._disk_size = 0
        self._loaded = False
        self._ensure_parent()

    def _ensure_parent(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    @staticmethod
    def _bytes(line: str) -> int:
        return len(line.encode("utf-8")) + 1

    def _retain(self, entry: str) -> None:
        self._lines.append(entry)
        self._retained_bytes += self._bytes(entry)
        while self._lines and (
            len(self._lines) > MAX_LINES or self._retained_bytes > MAX_RETAIN_BYTES
        ):
            dropped = self._lines.popleft()
            self._retained_bytes -= self._bytes(dropped)

    def _load(self) -> None:
        # Existing log files may be gigabytes (historically no file-byte cap).
        # Seek from the end and read at most MAX_LOG_BYTES; discard any partial
        # leading line. This bounds startup I/O and memory independent of size.
        self._lines.clear()
        self._retained_bytes = 0
        self._disk_size = 0
        try:
            with self._path.open("rb") as fh:
                self._disk_size = fh.seek(0, 2)
                offset = max(0, self._disk_size - MAX_LOG_BYTES)
                fh.seek(offset)
                tail = fh.read(MAX_LOG_BYTES)
            if offset:
                first_newline = tail.find(b"\n")
                tail = tail[first_newline + 1:] if first_newline >= 0 else b""
            for line in tail.decode("utf-8", "replace").splitlines():
                if line.strip():
                    self._retain(line)
        except OSError:
            self._lines.clear()
            self._retained_bytes = self._disk_size = 0
        self._loaded = True

    def _persist(self) -> None:
        """Atomically compact the recent tail (also used for clear)."""
        payload = "".join(line + "\n" for line in self._lines).encode("utf-8")
        store.replace_bytes(self._path, payload, durable=False)
        self._disk_size = self._retained_bytes

    def _append(self, entry: str) -> None:
        """One append per error; only compact after exceeding the byte limit."""
        with self._path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(entry + "\n")
        self._disk_size += self._bytes(entry)
        if self._disk_size > MAX_LOG_BYTES:
            self._persist()

    def add(self, message: str, *, exc_info: bool | ExceptionDetails = False,
            code: str | None = None) -> None:
        if code:
            message = f"[code:{code}] {message}"
        stamp = _dt.datetime.now().isoformat(timespec="seconds")
        trace_id = command_trace.current_id()
        if trace_id is not None:
            message = f"[command:{trace_id}] {message}"
        if exc_info:
            # Uncaught exception hooks run outside an except block: sys.exc_info()
            # is empty there. The explicit tuple is the authoritative traceback.
            details = exc_info if isinstance(exc_info, tuple) else sys.exc_info()
            if details[0] is None:  # no active exception: not "NoneType: None"
                exc_info = False
            else:
                message = f"{message}\n{''.join(traceback.format_exception(*details))}"
        # Non-UTF-8 filenames arrive as lone surrogates; never let logging raise.
        message = message.encode("utf-8", "backslashreplace").decode("utf-8")
        if os.environ.get(FORMAT_ENV, "").strip().lower() == "jsonl":
            entry = log_jsonl.entry(stamp, message, trace_id, bool(exc_info), MAX_ENTRY_BYTES)
        else:
            entry = f"{stamp}  {message}"
        encoded = entry.encode("utf-8")
        if len(encoded) > MAX_ENTRY_BYTES:
            marker = b"\n[... oversized entry truncated ...]\n"
            head = MAX_ENTRY_BYTES * 3 // 4
            tail = MAX_ENTRY_BYTES - head - len(marker)
            # Keep both the initial failure context and final traceback cause.
            entry = (encoded[:head].decode("utf-8", "ignore")
                     + marker.decode("ascii")
                     + encoded[-tail:].decode("utf-8", "ignore"))
        with self._lock:
            if not self._loaded:
                self._load()
            self._retain(entry)
            try:
                self._append(entry)
            except OSError:
                pass  # full or read-only disk: keep the in-memory entry; never break the failing caller

    def read(self) -> list[str]:
        with self._lock:
            if not self._loaded:
                self._load()
            return list(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self._retained_bytes = 0
            self._loaded = True
            self._persist()


LOG = ErrorLog()


def log(message: str, *, exc_info: bool | ExceptionDetails = False,
        code: str | None = None) -> None:
    LOG.add(message, exc_info=exc_info, code=code)


_THROTTLE: dict[str, float] = {}


def log_throttled(key: str, message: str, *, code: str, interval: float = 60.0) -> None:
    """Log a swallowed failure from a hot loop at most once per ``interval`` s per key.

    Call from inside the ``except`` block (``exc_info`` reads the active
    exception). Never raises: a failing logger must not break the caller.
    """
    try:
        import time
        now = time.monotonic()
        last = _THROTTLE.get(key)
        if last is not None and now - last < interval:
            return
        _THROTTLE[key] = now
        log(message, exc_info=True, code=code)
    except Exception:  # noqa: BLE001 - logging must never raise into the caller
        return  # the logger itself failed; there is nowhere left to report it


_CODE_RE = re.compile(r"\[code:([A-Za-z0-9_.-]{1,64})\]")
UNCODED = "uncoded"

# #5558: ``runtime.background_job_failed`` is emitted by many unrelated jobs. Each emit
# site tags its entry with one label from this closed set so a rising count can be
# attributed. The tag rides in the message, so the per-code aggregate is unchanged.
SITE_OTHER = "other"
SITE_UNLABELLED = "unlabelled"
BACKGROUND_SITES = frozenset({
    SITE_OTHER, "ui_async", "scrub_preview", "house_pin_republish", "library_start",
    "library_stop", "library_repoint_abandoned", "library_repoint", "queue_crawl_sync",
    "external_watch", "link_delivery", "link_download", "local_verify", "rendition_cleanup",
    "rendition_prepare", "update_admission", "host_subscriber", "queue_crawl_observer",
    "queue_crawl_prepare", "prefetch_step", "mesh_backup", "level_meter",
})
_SITE_RE = re.compile(r"\[site:([a-z0-9_]{1,32})\]")
BACKGROUND_CODE = "runtime.background_job_failed"


def site_tag(site: object) -> str:
    """Message prefix naming the failing job; anything outside the closed set is ``other``."""
    label = site if isinstance(site, str) and site in BACKGROUND_SITES else SITE_OTHER
    return f"[site:{label}] "


def group_by_site(entries: list[str]) -> dict[str, int]:
    """Count background-job failures per job label (most frequent first).

    Only entries coded ``runtime.background_job_failed`` count. A missing tag is
    ``unlabelled`` and a tag outside the closed set is ``other``.
    """
    counts: dict[str, int] = {}
    for entry in entries:
        code = _CODE_RE.search(entry)
        if code is None or code.group(1) != BACKGROUND_CODE:
            continue
        match = _SITE_RE.search(entry)
        key = SITE_UNLABELLED if match is None else (
            match.group(1) if match.group(1) in BACKGROUND_SITES else SITE_OTHER)
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def group_by_code(entries: list[str]) -> dict[str, int]:
    """Count log entries per stable error code (most frequent first).

    Entries logged without ``code=`` fall under ``UNCODED`` so the gap stays
    visible instead of being grouped by traceback text.
    """
    counts: dict[str, int] = {}
    for entry in entries:
        match = _CODE_RE.search(entry)
        key = match.group(1) if match else UNCODED
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def install_excepthook() -> None:
    """Redirect uncaught exceptions (main + background threads) into the log."""
    previous_hook = sys.excepthook

    def hook(exc_type, exc_value, exc_tb):
        if exc_type is KeyboardInterrupt:
            previous_hook(exc_type, exc_value, exc_tb)
            return
        try:
            log("uncaught exception", exc_info=(exc_type, exc_value, exc_tb))
        except Exception:  # noqa: BLE001 - logging is best-effort; the original traceback still reaches stderr
            # Logging is best-effort; preserve the original traceback at stderr
            # even with a full disk, bad permissions or a broken log backend.
            pass
        finally:
            previous_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = hook

    previous_thread_hook = threading.excepthook

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is KeyboardInterrupt:
            previous_thread_hook(args)
            return
        try:
            log("uncaught thread exception",
                exc_info=(args.exc_type, cast(BaseException, args.exc_value), args.exc_traceback))
        except Exception:  # noqa: BLE001 - logging is best-effort; the previous hook still runs
            pass
        finally:
            previous_thread_hook(args)

    threading.excepthook = thread_hook
