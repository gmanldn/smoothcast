"""Private, bounded session reliability summaries.

The event recorder is in-memory and GTK-free. Persistence and diagnostic export
are explicit so callers can run disk work in an existing background worker.
"""
from __future__ import annotations

import paths
import store
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import sys
import threading
import time

SCHEMA_VERSION = 1
MAX_SUMMARIES = 100
MAX_AGE_DAYS = 30
MAX_FILE_BYTES = 128 * 1024
_STORE_LOCK = threading.Lock()
STATES = frozenset({"PLAYING", "BUFFERING", "PAUSED", "IDLE", "OFFLINE", "UNKNOWN"})
PROTOCOLS = frozenset({"cast", "dlna"})
MODES = frozenset({"direct", "transcode", "dlna", "unknown"})
STALL_S = 1.0  # a picture this far behind the clock, and staying there, has stopped and restarted
LOAD_FAILURES = frozenset({"not_sent", "refused", "unreachable", "superseded"})
MAX_LEAD_S = 3600.0
# Since #10650. A record from an older version has none of these.
COUNTERS = ("receiver_gap_count", "receiver_lost_count", "encoder_slow_count", "encoder_died_count")
LEVELS = ("encoder_slowest_rate", "buffer_lead_min_s", "buffer_lead_at_stall_s")
OUTCOMES = frozenset({"completed", "stopped", "replaced", "failed", "interrupted"})


class SessionMetrics:
    """Collect monotonic event durations without reading GUI or receiver data."""

    def __init__(self, protocol: str, *, started: float | None = None,
                 wall_time: float | None = None) -> None:
        self.started = time.monotonic() if started is None else float(started)
        self.wall_time = time.time() if wall_time is None else float(wall_time)
        self.protocol = protocol if protocol in PROTOCOLS else "cast"
        self.mode = "unknown"
        self.encoder = "unknown"
        self._last_state: str | None = None
        self._last_state_at = self.started
        self._first_playing: float | None = None
        self._playing_s = 0.0
        self._buffering_s = 0.0
        self._rebuffer_count = 0
        self._seen_playing = False
        self._stalled = False  # inside one rebuffer: its later samples are not new ones
        self._sample: tuple[int | float, float] | None = None  # (status stamp, position) last compared
        self._lag: float | None = None  # wall clock minus position while it plays steadily
        self._late: float | None = None  # a larger lag that the next sample must confirm
        self.load_failure: str | None = None  # how far a LOAD that failed had got
        self.settled: str | None = None  # the outcome its owner knows, before the stream is retired
        self.encoder_died = False
        self._missing_since: float | None = None  # the receiver has not answered since then
        self._gaps = 0
        self._longest_gap: float | None = None  # of the gaps it came back from
        self._slow = False
        self._slow_count = 0
        self._slowest: float | None = None
        self._lead_min: float | None = None
        self._lead_at_stall: float | None = None
        self._seek_started: float | None = None
        self._seek_target: float | None = None  # in memory only; never serialized
        self._seek_latency_ms: list[float] = []

    def observe_state(self, state: str, *, now: float | None = None,
                      position: object = None, stamp: object = None) -> bool:
        """Account for the last observed state interval; unknown states are ignored.

        True when a rebuffer starts here. A TV can stop and restart the picture while
        still reporting PLAYING (#10650), so ``position`` at ``stamp`` is checked too."""
        if state not in STATES:
            return False
        now = time.monotonic() if now is None else float(now)
        if now < self._last_state_at:
            return False
        counted = self._rebuffer_count
        if self._last_state == "PLAYING":
            self._playing_s += now - self._last_state_at
        elif self._last_state == "BUFFERING":
            self._buffering_s += now - self._last_state_at
        if state == "PLAYING" and self._first_playing is None:
            self._first_playing = now
        if state == "BUFFERING" and self._seen_playing and self._last_state != "BUFFERING":
            self._rebuffer_count += not self._stalled
            self._stalled = True
        if state == "PLAYING":
            self._seen_playing = True
            self._stalled = self._stalled and self._last_state == "PLAYING"
            self._compare_position(now, position, stamp)
        else:
            self.forget_position()
        self._last_state = state
        self._last_state_at = now
        return self._rebuffer_count > counted

    def observe_contact(self, state: str, *, now: float) -> None:
        """Count the times the receiver stopped answering; UNKNOWN proves neither."""
        if state == "OFFLINE":
            if self._missing_since is None:
                self._missing_since = now
                self._gaps += 1
        elif state != "UNKNOWN" and self._missing_since is not None:
            self._longest_gap = max(self._longest_gap or 0.0, now - self._missing_since)
            self._missing_since = None

    def observe_encoder(self, slow_rate: float | None, lead: float | None, *, stalled: bool = False) -> None:
        """``slow_rate`` is None while the encoder keeps up, ``lead`` when it is not known.

        Called with a status sample. The first buffer is always short, so nothing counts
        before the picture plays."""
        if not self._seen_playing:
            return
        if slow_rate is None or not math.isfinite(slow_rate):
            self._slow = False
        else:
            self._slow_count += not self._slow
            self._slow = True
            self._slowest = slow_rate if self._slowest is None else min(slow_rate, self._slowest)
        if lead is None or not math.isfinite(lead):
            return
        lead = min(max(0.0, lead), MAX_LEAD_S)
        self._lead_min = lead if self._lead_min is None else min(lead, self._lead_min)
        if stalled:
            self._lead_at_stall = lead if self._lead_at_stall is None else min(lead, self._lead_at_stall)

    def forget_position(self) -> None:
        """A seek, pause or reported buffering: the next position starts a new comparison."""
        self._sample = self._lag = self._late = None

    def _compare_position(self, now: float, position: object, stamp: object) -> None:
        """Count time the picture stood still between PLAYING reports.

        One late sample is only a slow network or a busy computer; a picture that
        really stopped is still behind at the next one."""
        if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                or not 0 <= stamp < math.inf
                or isinstance(position, bool) or not isinstance(position, (int, float))
                or not math.isfinite(position)):
            return
        if self._sample is not None and stamp <= self._sample[0]:
            return  # repeated or older receiver reports are not new evidence
        if self._sample is not None and position < self._sample[1]:
            self.forget_position()  # someone moved back at the TV
        self._sample = (stamp, float(position))
        lag = now - position
        if self._lag is None or lag - self._lag < STALL_S:
            self._lag, self._late, self._stalled = lag, None, False
            return
        if self._late is not None:
            lost = min(self._late, lag) - self._lag
            moved = min(lost, self._playing_s)
            self._playing_s -= moved
            self._buffering_s += moved
            self._lag += lost
            self._rebuffer_count += not self._stalled
            self._stalled = True
        self._late = lag

    def begin_seek(self, *, now: float | None = None) -> None:
        self._seek_started = time.monotonic() if now is None else float(now)

    def confirm_seek(self, *, now: float | None = None) -> None:
        if self._seek_started is None:
            return
        now = time.monotonic() if now is None else float(now)
        if now >= self._seek_started:
            self._seek_latency_ms.append((now - self._seek_started) * 1000.0)
            self._seek_latency_ms = self._seek_latency_ms[-20:]
        self._seek_started = None

    def finish(self, outcome: str, *, now: float | None = None) -> dict:
        """Return a privacy-safe summary; absent measurements remain ``None``."""
        now = time.monotonic() if now is None else float(now)
        self.observe_state(self._last_state or "UNKNOWN", now=now)
        elapsed = max(0.0, now - self.started)
        denominator = self._playing_s + self._buffering_s

        def rounded(value, digits):
            return None if value is None else round(value, digits)
        return {
            "schema": SCHEMA_VERSION,
            "started_at": datetime.fromtimestamp(self.wall_time, timezone.utc).isoformat(),
            "duration_ms": round(elapsed * 1000.0),
            "protocol": self.protocol,
            "mode": self.mode if self.mode in MODES else "unknown",
            "encoder": self.encoder if self.encoder in {"software", "hardware", "unknown"} else "unknown",
            "outcome": outcome if outcome in OUTCOMES else "failed",
            "first_playing_ms": (round((self._first_playing - self.started) * 1000.0)
                                 if self._first_playing is not None else None),
            "playing_ms": round(self._playing_s * 1000.0),
            "buffering_ms": round(self._buffering_s * 1000.0),
            "stall_ratio": (round(self._buffering_s / denominator, 4) if denominator else None),
            "rebuffer_count": self._rebuffer_count,
            "seek_latency_ms": list(self._seek_latency_ms),
            "recovery_ms": None if self._longest_gap is None else round(self._longest_gap * 1000.0),
            "load_failure": self.load_failure,
            "receiver_gap_count": self._gaps,
            "receiver_lost_count": int(self._missing_since is not None and outcome == "interrupted"),
            "encoder_slow_count": self._slow_count,
            "encoder_slowest_rate": rounded(self._slowest, 2),
            "encoder_died_count": int(self.encoder_died),
            "buffer_lead_min_s": rounded(self._lead_min, 1),
            "buffer_lead_at_stall_s": rounded(self._lead_at_stall, 1),
            "cpu_peak_percent": None,
            "rss_peak_bytes": None,
            "disk_written_bytes": None,
            "orphan_processes": None,
        }


def _safe_summary(value: object) -> dict | None:
    if not isinstance(value, Mapping) or value.get("schema") != SCHEMA_VERSION:
        return None
    protocol, mode, outcome = value.get("protocol"), value.get("mode"), value.get("outcome")
    if not all(isinstance(item, str) for item in (protocol, mode, outcome)):
        return None
    if protocol not in PROTOCOLS or mode not in MODES or outcome not in OUTCOMES:
        return None
    # Deliberately select fields. Paths, titles, receiver names/IPs, and future
    # unknown keys never cross the local metrics or diagnostic boundary.
    fields = (
        "schema", "started_at", "duration_ms", "protocol", "mode", "encoder",
        "outcome", "first_playing_ms", "playing_ms", "buffering_ms", "stall_ratio",
        "rebuffer_count", "seek_latency_ms", "recovery_ms", "cpu_peak_percent",
        "rss_peak_bytes", "disk_written_bytes", "orphan_processes",
    )
    safe = {key: value.get(key) for key in fields}
    added = {key: value[key] for key in ("load_failure", *COUNTERS, *LEVELS) if key in value}
    safe.update(added)
    try:
        started = datetime.fromisoformat(str(safe["started_at"]).replace("Z", "+00:00"))
        if started.tzinfo is None:
            return None
        if not isinstance(safe["encoder"], str) or safe["encoder"] not in {"software", "hardware", "unknown"}:
            safe["encoder"] = "unknown"
        failure = added.get("load_failure")
        if failure is not None and (not isinstance(failure, str) or failure not in LOAD_FAILURES):
            return None
        for key in ("duration_ms", "playing_ms", "buffering_ms", "rebuffer_count",
                    *(key for key in COUNTERS if key in added)):
            number = safe[key]
            if isinstance(number, bool) or not isinstance(number, int) or number < 0:
                return None
        for key in ("first_playing_ms", "recovery_ms", "rss_peak_bytes", "disk_written_bytes",
                    "orphan_processes"):
            number = safe[key]
            if number is not None and (
                    isinstance(number, bool) or not isinstance(number, int) or number < 0):
                return None
        ratio = safe["stall_ratio"]
        if ratio is not None and (
                isinstance(ratio, bool) or not isinstance(ratio, (int, float))
                or not 0.0 <= ratio <= 1.0):
            return None
        for level in (safe["cpu_peak_percent"], *(added.get(key) for key in LEVELS)):
            if level is not None and (isinstance(level, bool) or not isinstance(level, (int, float))
                                      or not math.isfinite(level) or level < 0):
                return None
        samples = safe["seek_latency_ms"]
        if not isinstance(samples, list) or len(samples) > 20 or any(
                isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item < 0
                for item in samples):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return safe


def recent(path: str | Path | None = None, *, now: float | None = None) -> list[dict]:
    """Load bounded, allow-listed recent summaries; invalid files return empty.

    Reads go through ``store.Store``: a missing, corrupt or foreign-schema file
    reads as ``{}`` (never raises), and a corrupt one is quarantined.
    """
    target = Path(path) if path is not None else default_path()
    try:
        if target.stat().st_size > MAX_FILE_BYTES:
            return []
    except OSError:
        return []
    document = store.Store(target, SCHEMA_VERSION).read()
    rows = document.get("sessions")
    if not isinstance(rows, list):
        return []
    now = time.time() if now is None else float(now)
    cutoff = now - MAX_AGE_DAYS * 86400
    result = []
    for row in rows[-MAX_SUMMARIES:]:
        safe = _safe_summary(row)
        if safe is None:
            continue
        created = datetime.fromisoformat(safe["started_at"].replace("Z", "+00:00"))
        if created.timestamp() >= cutoff:
            result.append(safe)
    return result


def dashboard_summary(path: str | Path | None = None, *, now: float | None = None) -> dict:
    """Return an aggregate-only format for the local release dashboard hook."""
    rows = recent(path, now=now)
    first_playing = [row["first_playing_ms"] for row in rows
                     if row["first_playing_ms"] is not None]
    stalls = [row["stall_ratio"] for row in rows if row["stall_ratio"] is not None]
    bad = sum(row["outcome"] in ("failed", "interrupted") for row in rows)
    return {
        "schema": SCHEMA_VERSION,
        "sample_count": len(rows),
        "success_rate": round((len(rows) - bad) / len(rows), 4) if rows else None,
        "outcomes": {key: sum(row["outcome"] == key for row in rows) for key in sorted(OUTCOMES)},
        "protocols": {key: sum(row["protocol"] == key for row in rows)
                      for key in sorted(PROTOCOLS)},
        "modes": {key: sum(row["mode"] == key for row in rows)
                  for key in sorted(MODES)},
        "median_first_playing_ms": (round(statistics.median(first_playing), 3)
                                    if first_playing else None),
        "median_stall_ratio": round(statistics.median(stalls), 4) if stalls else None,
    }


def append(summary: Mapping, path: str | Path | None = None, *, now: float | None = None) -> Path:
    """Atomically store one allow-listed summary with age/count/byte bounds."""
    with _STORE_LOCK:
        return _append_locked(summary, path, now=now)


def _append_locked(summary: Mapping, path: str | Path | None, *, now: float | None) -> Path:
    safe = _safe_summary(summary)
    if safe is None:
        raise ValueError("Invalid reliability summary")
    target = Path(path) if path is not None else default_path()
    rows = recent(target, now=now)
    rows.append(safe)
    document = {"schema": SCHEMA_VERSION, "sessions": rows[-MAX_SUMMARIES:]}
    encoded = json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Reliability summary store exceeds its size limit")
    # Atomic, fsynced, owner-only write with _schema framing (#701).
    if not store.Store(target, SCHEMA_VERSION).write(document):
        raise OSError(f"could not write reliability store {target}")
    return target


def submit(metrics: SessionMetrics | None, outcome: str, run) -> None:
    """Finalize in memory and queue the bounded atomic write off the UI thread."""
    if metrics is None:
        return
    summary = metrics.finish(outcome)
    run(lambda: append(summary), done=lambda _result: None,
        failed=lambda _message: None, domain="media")


def start_attempt(owner, protocol: str) -> None:
    owner._cast_attempt_metrics = SessionMetrics(protocol)


def fail_attempt(owner, run) -> None:
    submit(getattr(owner, "_cast_attempt_metrics", None), "failed", run)
    owner._cast_attempt_metrics = None


def accept_attempt(owner, session, run) -> None:
    finish_active(owner, "replaced", run)
    metrics = getattr(owner, "_cast_attempt_metrics", None)
    if metrics is not None:
        metrics.mode = session.mode
        metrics.encoder = (
            "software" if getattr(session, "used_software_fallback", False)
            else "hardware" if session.mode == "transcode" else "unknown"
        )
        owner._active_metrics = metrics
    owner._cast_attempt_metrics = None


def finish_active(owner, outcome: str, run) -> None:
    submit(getattr(owner, "_active_metrics", None), outcome, run)
    owner._active_metrics = None


def observe(owner, state: str) -> None:
    metrics = getattr(owner, "_active_metrics", None)
    if metrics is not None:
        metrics.observe_state(state)
        if state in SEEK_CLEARING_STATES:
            _clear_seek(metrics)


SEEK_TOLERANCE_S = 3.0
SEEK_TIMEOUT_S = 15.0
SEEK_CLEARING_STATES = frozenset({"PAUSED", "IDLE"})


def _clear_seek(metrics: SessionMetrics) -> None:
    metrics._seek_started = None
    metrics._seek_target = None


def begin_seek(owner, target: float, *, now: float | None = None) -> None:
    """Start timing an in-place seek; a later call overwrites an unconfirmed one."""
    metrics = getattr(owner, "_active_metrics", None)
    if metrics is None or isinstance(target, bool) or not isinstance(target, (int, float)):
        return
    if not math.isfinite(target):
        return
    metrics.begin_seek(now=now)
    metrics._seek_target = float(target)


def cancel_seek(owner) -> None:
    metrics = getattr(owner, "_active_metrics", None)
    if metrics is not None:
        _clear_seek(metrics)


def confirm_seek(owner, state: str, info, *, now: float | None = None) -> None:
    """Record latency at the first PLAYING status near the seek target."""
    metrics = getattr(owner, "_active_metrics", None)
    if metrics is None or metrics._seek_started is None or metrics._seek_target is None:
        return
    now = time.monotonic() if now is None else float(now)
    elapsed = now - metrics._seek_started
    if elapsed < 0:
        return
    if elapsed > SEEK_TIMEOUT_S:
        _clear_seek(metrics)
        return
    if state != "PLAYING" or info is None or getattr(owner, "external", False):
        return
    position = info.get("current_time") if isinstance(info, Mapping) else None
    if (isinstance(position, bool) or not isinstance(position, (int, float))
            or not math.isfinite(position)):
        return
    if abs(position - (metrics._seek_target + elapsed)) > SEEK_TOLERANCE_S:
        return
    metrics.confirm_seek(now=now)
    metrics._seek_target = None


def _legacy_path() -> Path | None:
    """Pre-#701 macOS location (``~/Library/Application Support``); else None."""
    if sys_platform() != "darwin":
        return None
    return paths.home() / "Library" / "Application Support" / paths.APP_DIR / "reliability.json"


def migrate_legacy(target: Path, legacy: Path | None = None) -> bool:
    """Copy an old-location store to *target* once; never overwrite, keep the source.

    Idempotent: does nothing when *target* exists or *legacy* is absent or
    unreadable. Returns True only when a copy was made.
    """
    legacy = _legacy_path() if legacy is None else legacy
    if legacy is None or legacy == target or target.exists():
        return False
    try:
        payload = legacy.read_bytes()
        if len(payload) > MAX_FILE_BYTES:
            return False
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        store.replace_bytes(target, payload)
    except OSError:
        return False
    return True


_MIGRATED = False


def default_path() -> Path:
    """Return the per-user, local-only reliability store path (paths layer)."""
    global _MIGRATED
    target = paths.config_dir() / "reliability.json"
    if not _MIGRATED:
        _MIGRATED = True
        migrate_legacy(target)
    return target


def sys_platform() -> str:
    return sys.platform
