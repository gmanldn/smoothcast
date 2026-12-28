"""Enrolled developer command snapshots, shared strict producer/export contract.

Local only. Called on the existing activity recorder worker, never on the
command path. No receiver identity, user labels, content, credentials or logs.
Trace IDs are random/process-keyed; timestamps are approximate UTC anchors,
not a basis for subtracting clocks across nodes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

import actions

MAX_TRACES = 16
MAX_STAGES = 24
MAX_BYTES = 32 * 1024
MAX_AGE = 120
TRACE_AGE = 3600
NAME = "command-timing.json"
STAGES = frozenset({
    "received", "fenced", "dispatched", "worker_queued", "receiver_call",
    "receiver_ack", "receiver_failed", "receiver_confirmed", "unconfirmed",
    "rejected", "completed", "replayed", "status_observed",
})
# Recorded for local support bundles only. They are not part of the wire
# contract, which an older long-running publisher and the private report also
# enforce, so they are projected out before export. Extending the wire is a
# coordinated producer/publisher/report change, never a side effect.
LOCAL_ONLY_STAGES = frozenset({"preflight_started", "subtitle_scanned", "media_probed",
                               "encoder_ready", "unobserved", "upload_cast_lane",
                               "upload_queue_requested", "upload_lane_busy",
                               "early_cast_declined"})
SOURCES = frozenset({"cli", "control_api", "desktop", "portal", "other"})
CLI_ACTIONS = frozenset({"cast", "pause", "resume", "stop", "status", "seek",
                         "diagnose", "clear_history"})
COMMAND_ACTIONS = actions.WEB_ACTIONS | CLI_ACTIONS
CORRELATION_NAMESPACE = b"smoothcast-developer-telemetry-v1\0"


def enrolled(db: Path) -> bool:
    marker = db.with_name("developer-telemetry.enabled")
    return not marker.is_symlink() and marker.is_file()


def install_correlation(db: Path) -> str | None:
    """Return a stable domain-separated pseudonym only for enrolled installs.

    The source install UUID is read locally and never returned or persisted in
    the telemetry ring. The derived value is stable across publishes so a
    private diagnostics reviewer can group snapshots from one enrolled install.
    """
    try:
        if not enrolled(db):
            return None
        import install_store

        install_id = install_store.metadata(db).get("install_id")
        if not isinstance(install_id, str) or not 1 <= len(install_id) <= 128:
            return None
        return hashlib.sha256(CORRELATION_NAMESPACE + install_id.encode("utf-8")).hexdigest()[:32]
    except (OSError, ValueError, UnicodeError, RuntimeError, TypeError, sqlite3.Error):
        return None


def _integer(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def valid(value, now: int) -> bool:
    if not isinstance(value, dict) or set(value) != {"observed_at", "build_sha", "traces"}:
        return False
    stamp, sha, traces = value["observed_at"], value["build_sha"], value["traces"]
    if (not _integer(stamp, 2**53-1) or not -10 <= now-stamp <= MAX_AGE
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not isinstance(traces, list) or len(traces) > MAX_TRACES):
        return False
    seen = set()
    for trace in traces:
        if (not isinstance(trace, dict)
                or set(trace) not in ({"id", "started_at", "stages"},
                                      {"id", "started_at", "source", "action", "stages"})):
            return False
        identity, start, stages = trace["id"], trace["started_at"], trace["stages"]
        if (not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{24}", identity)
                or identity in seen or not _integer(start, 2**53-1)
                or not -10 <= stamp-start <= TRACE_AGE
                or not isinstance(stages, list) or not 1 <= len(stages) <= MAX_STAGES):
            return False
        seen.add(identity)
        if ("source" in trace and
                (not isinstance(trace["source"], str) or trace["source"] not in SOURCES)):
            return False
        if ("action" in trace and
                (not isinstance(trace["action"], str)
                 or trace["action"] not in COMMAND_ACTIONS | {"other"})):
            return False
        for event in stages:
            if (not isinstance(event, dict) or set(event) not in (
                    {"stage", "elapsed_ms"}, {"stage", "elapsed_ms", "code"})
                    or not isinstance(event["stage"], str) or event["stage"] not in STAGES
                    or not _integer(event["elapsed_ms"], 3_600_000)
                    or ("code" in event and not _integer(event["code"], 999))):
                return False
    return True


def persist(db: Path) -> None:
    """Best-effort local write on the recorder worker, gated on every sample."""
    try:
        if not enrolled(db):
            return
        import command_trace
        import store
        import version

        now = int(time.time())
        sha = version.RUNNING_REVISION
        traces = []
        # Select after validation, not before: rejected entries must not hide
        # otherwise eligible records within the bounded local ring.
        for row in reversed(command_trace.developer_snapshot(command_trace.MAX_TRACES)):
            if not -10 <= now-row["started_at"] <= TRACE_AGE:
                continue
            trace = {"id": row["id"], "started_at": row["started_at"],
                     "source": row["source"] if row["source"] in SOURCES - {"other"} else "other",
                     "action": row["action"] if row["action"] in COMMAND_ACTIONS else "other",
                     "stages": [event for event in row["stages"]
                                if event.get("stage") not in LOCAL_ONLY_STAGES]}
            # One trace that cannot be exported is left out by itself. It used
            # to fail the whole snapshot, which stopped every later write and
            # so withheld control timing and error counts as well.
            if valid({"observed_at": now, "build_sha": sha, "traces": [trace]}, now):
                traces.append(trace)
                if len(traces) == MAX_TRACES:
                    break
        traces.reverse()
        value = {"observed_at": now, "build_sha": sha, "traces": traces}
        if valid(value, now):
            store.Store(db.with_name(NAME)).write(value)
    except Exception:  # noqa: BLE001 - diagnostics cannot interrupt the recorder
        pass


def read(db: Path, now: int) -> dict | None:
    """Read only an enrolled, fresh, strictly validated snapshot."""
    try:
        if not enrolled(db):
            return None
        path = db.with_name(NAME)
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        value = json.loads(raw)
        if not isinstance(value, dict) or type(value.get("_schema")) is not int or value["_schema"] != 1:
            return None
        value.pop("_schema")
        return value if valid(value, now) else None
    except (OSError, ValueError, RecursionError, TypeError):
        return None
