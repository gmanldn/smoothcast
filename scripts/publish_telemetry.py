#!/usr/bin/env python3
"""Explicit developer telemetry export to the private runner; never called by the app."""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import developer_command_telemetry  # noqa: E402
import error_log
import error_tail  # noqa: E402
import errors  # noqa: E402
import install_store  # noqa: E402
import shutdown_plan
import store  # noqa: E402
import version  # noqa: E402

REPO = "gmanldn/smoothcast-runner"
BRANCH = "diagnostics"
PATH = "telemetry/ring.json"
MIN_INTERVAL = 900
ENROLLED_MIN_INTERVAL = 60
CAPACITY = 96
MAX_BYTES = 256 * 1024
CONTROL_TIMING_MAX_AGE = 120
API_COMMAND = ["gh", "api"]
API_TIMEOUT = 30
MAX_API_OUTPUT = 4 * MAX_BYTES
CONTROL_TIMING_LANES = ("urgent_wait", "normal_lateness", "urgent_run",
                        "normal_run", "reader_run")
CONTROL_TIMING_BUCKETS = [10, 50, 100, 250]
# Match the enrolled producer; cumulative counters must survive long uptimes.
CONTROL_TIMING_MAX_COUNTER = 2**53 - 1
EVENTS = frozenset({"application_start", "application_stop", "activation_success",
                    "cast_start", "cast_success", "cast_failed", "upload_start",
                    "upload_complete", "upload_failed", "mesh_join", "mesh_leave"})


def _control_timing(db, *, observed_at=None):
    """Return enrolled, fresh control timing with its producer provenance."""
    target = db if db is not None else install_store.database_path()
    marker = Path(target).with_name("developer-telemetry.enabled")
    if marker.is_symlink() or not marker.is_file():
        return None
    value = store.Store(Path(target).with_name("control-timing.json")).read()
    now = int(time.time()) if observed_at is None else observed_at
    stamp, build, generation = value.get("observed_at"), value.get("build_sha"), value.get("generation")
    if (type(stamp) is not int or stamp > now + 10 or now - stamp > CONTROL_TIMING_MAX_AGE
            or not isinstance(build, str) or not re.fullmatch(r"(?:[0-9a-f]{40})?", build)
            or not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{16}", generation)
            or value.get("bucket_upper_ms") != CONTROL_TIMING_BUCKETS):
        return None
    pending, histograms = value.get("pending"), value.get("histograms")
    if not isinstance(pending, dict) or set(pending) != {"urgent", "normal"}:
        return None
    if not isinstance(histograms, dict) or set(histograms) != set(CONTROL_TIMING_LANES):
        return None
    def bounded(number, maximum=262144):
        return type(number) is int and 0 <= number <= maximum
    if not all(bounded(pending[key]) for key in ("urgent", "normal")):
        return None
    clean = {}
    for lane in CONTROL_TIMING_LANES:
        item = histograms[lane]
        if (not isinstance(item, dict) or set(item) != {"counts", "max_ms"}
                or not isinstance(item["counts"], list) or len(item["counts"]) != 5
                or not all(bounded(count, CONTROL_TIMING_MAX_COUNTER) for count in item["counts"])
                or not bounded(item["max_ms"], CONTROL_TIMING_MAX_COUNTER)):
            return None
        clean[lane] = {"counts": item["counts"], "max_ms": item["max_ms"]}
    result = {"observed_at": stamp, "build_sha": build, "generation": generation,
              "bucket_upper_ms": CONTROL_TIMING_BUCKETS,
              "pending": {key: pending[key] for key in ("urgent", "normal")},
              "histograms": clean}
    if "slow_callbacks" in value:
        from mesh_udp import valid_slow_callbacks
        slow = value["slow_callbacks"]
        if not valid_slow_callbacks(slow):
            return None
        result["slow_callbacks"] = slow
    if "timer_admission" in value:
        from mesh_udp import valid_timer_admission
        admission = value["timer_admission"]
        if not valid_timer_admission(admission):
            return None
        result["timer_admission"] = dict(admission)
    if "sqlite_timing" in value:
        from sqlite_observe import valid
        if not valid(value["sqlite_timing"]):
            return None
        result["sqlite_timing"] = value["sqlite_timing"]
    return result


SHUTDOWN_CODE = "runtime.shutdown_slow"
# Shutdown detail keys: a step name, or how the whole exit ended.
SHUTDOWN_OVER_BUDGET = "over_budget"            # total over budget, a step named above
SHUTDOWN_OVER_BUDGET_ONLY = "over_budget_only"  # total over budget, no step overran, stage unknown
SHUTDOWN_LONGEST = "longest_"                    # ... and this step took longest (prefix + step name)
DETAIL_OTHER = "other"
_SHUTDOWN_STEP = re.compile(r"Shutdown step '([a-z0-9_]{1,32})' (?:took|failed)")
_SHUTDOWN_TOTAL = re.compile(r"Shutdown took \d+ ms \(budget \d+ ms\); slow steps: (none)?"
                             r"(?:; longest: ([a-z0-9_]{1,32}))?")
DETAIL_KEYS = {
    SHUTDOWN_CODE: shutdown_plan.STEPS | {SHUTDOWN_LONGEST + step for step in shutdown_plan.STEPS}
    | {SHUTDOWN_OVER_BUDGET, SHUTDOWN_OVER_BUDGET_ONLY, DETAIL_OTHER},
    error_log.BACKGROUND_CODE: error_log.BACKGROUND_SITES | {error_log.SITE_UNLABELLED},
}


def _error_detail(records):
    """Closed-set breakdown of the two codes many places emit; labels only, never log text."""
    steps = {}
    for record in records:
        if SHUTDOWN_CODE not in error_tail._codes_in(record):
            continue
        step, total = _SHUTDOWN_STEP.search(record), _SHUTDOWN_TOTAL.search(record)
        if step is not None:
            key = step.group(1) if step.group(1) in shutdown_plan.STEPS else DETAIL_OTHER
        elif total is not None and not total.group(1):
            key = SHUTDOWN_OVER_BUDGET
        elif total is not None:  # no step over its own limit: name the longest when the build logs it
            key = (SHUTDOWN_LONGEST + total.group(2) if total.group(2) in shutdown_plan.STEPS
                   else SHUTDOWN_OVER_BUDGET_ONLY)
        else:
            key = DETAIL_OTHER
        steps[key] = steps.get(key, 0) + 1
    detail = {SHUTDOWN_CODE: steps, error_log.BACKGROUND_CODE: error_log.group_by_site(records)}
    return {code: dict(sorted(counts.items())) for code, counts in detail.items() if counts}


def _valid_error_detail(detail):
    return (isinstance(detail, dict) and bool(detail) and all(
        code in DETAIL_KEYS and isinstance(counts, dict) and counts and all(
            key in DETAIL_KEYS[code] and type(count) is int and 0 < count <= 262144
            for key, count in counts.items())
        for code, counts in detail.items()))


def _activity_start(db, now):
    """Epoch second from which the retained activity counts were collected."""
    floor = now - install_store.ACTIVITY_MAX_AGE_S
    target = Path(db) if db is not None else install_store.database_path()
    if not target.exists():
        return floor
    try:
        rows = install_store.recent_activity(path=target, limit=install_store.ACTIVITY_LIMIT)
    except sqlite3.Error:
        return floor
    return max(floor, int(rows[-1]["occurred_at"])) if rows else floor


def _logged_before(record, start):
    """Whether a log record is older than ``start``; an undated record is kept."""
    stamp = error_tail._TIMESTAMP.search(record.partition("\n")[0])
    try:
        # Log stamps are naive local time.
        return stamp is not None and datetime.fromisoformat(stamp.group(0)).timestamp() < start
    except (ValueError, OverflowError, OSError):
        return False


def snapshot(db=None, log=None):
    # Export counts only, never local activity detail strings or identifiers.
    counts = install_store.activity_summary(path=db)["by_type"]
    records = error_tail.read_records(log)
    codes = {}
    now = int(time.time())
    # The log tail can reach back far past the activity table: count errors only
    # over the period the activity counts cover, so the two compare (#8844).
    start = _activity_start(db, now)
    records = [record for record in records if not _logged_before(record, start)]
    for record in records:
        for code in set(error_tail._codes_in(record)):
            codes[code] = codes.get(code, 0) + 1
    # Attribute telemetry to the code this process loaded at startup. The
    # checkout may have been replaced while this scheduled process was alive.
    sha = version.RUNNING_REVISION
    target = Path(db) if db is not None else install_store.database_path()
    result = {"observed_at": now,
            "build_sha": sha if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) else "",
            "activity": {k: min(2000, v) for k, v in counts.items() if k in EVENTS},
            "control_timing": _control_timing(db, observed_at=now),
            "command_timing": developer_command_telemetry.read(target, now),
            "errors": codes}
    correlation = developer_command_telemetry.install_correlation(target)
    if correlation is not None:
        result["install_correlation"] = correlation
    detail = _error_detail(records)
    if detail:
        result["error_detail"] = detail
    return result


# Wire identifiers once emitted remain valid for retained historical rows.
# Explicit names only: do not loosen the allowlist for new or arbitrary data.
RETIRED_ERROR_CODES = frozenset({"app.web_ui_unavailable",
                                 "media.catalogue_read", "media.catalogue_write"})


def valid_snapshot(value, *, historical=False):
    required = {"observed_at", "build_sha", "activity", "errors"}
    if (not isinstance(value, dict) or not required <= set(value)
            or not set(value) <= required | {"control_timing", "command_timing",
                                           "install_correlation", "error_detail"}):
        return False
    if "error_detail" in value and not _valid_error_detail(value["error_detail"]):
        return False
    if type(value["observed_at"]) is not int or not 0 <= value["observed_at"] < 2**53:
        return False
    if not isinstance(value["build_sha"], str) or not re.fullmatch(r"(?:[0-9a-f]{40})?", value["build_sha"]):
        return False
    if ("install_correlation" in value
            and (not isinstance(value["install_correlation"], str)
                 or not re.fullmatch(r"[0-9a-f]{32}", value["install_correlation"]))):
        return False
    allowed_errors = set(errors.CATALOGUE) | (RETIRED_ERROR_CODES if historical else set())
    for key, allowed in (("activity", EVENTS), ("errors", allowed_errors)):
        counts = value[key]
        if not isinstance(counts, dict) or any(
            k not in allowed or type(v) is not int or not 0 <= v <= 262144
            for k, v in counts.items()
        ):
            return False
    if "control_timing" in value and value["control_timing"] is not None:
        control = value["control_timing"]
        fields = {"observed_at", "build_sha", "generation", "bucket_upper_ms", "pending", "histograms"}
        if (not isinstance(control, dict)
                or not fields <= set(control) <= fields | {"slow_callbacks", "timer_admission", "sqlite_timing"}):
            return False
        if "slow_callbacks" in control:
            from mesh_udp import valid_slow_callbacks
            if not valid_slow_callbacks(control["slow_callbacks"]):
                return False
        if "timer_admission" in control:
            from mesh_udp import valid_timer_admission
            if not valid_timer_admission(control["timer_admission"]):
                return False
        if "sqlite_timing" in control:
            from sqlite_observe import valid
            if not valid(control["sqlite_timing"]):
                return False
        stamp, build, generation = control["observed_at"], control["build_sha"], control["generation"]
        if (type(stamp) is not int or stamp > value["observed_at"] + 10
                or value["observed_at"] - stamp > CONTROL_TIMING_MAX_AGE
                or not isinstance(build, str) or not re.fullmatch(r"(?:[0-9a-f]{40})?", build)
                or not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{16}", generation)
                or control["bucket_upper_ms"] != CONTROL_TIMING_BUCKETS):
            return False
        pending, histograms = control["pending"], control["histograms"]
        if not isinstance(pending, dict) or set(pending) != {"urgent", "normal"}:
            return False
        def bounded(number, maximum=262144):
            return type(number) is int and 0 <= number <= maximum
        if not all(bounded(pending[key]) for key in pending):
            return False
        if not isinstance(histograms, dict) or set(histograms) != set(CONTROL_TIMING_LANES):
            return False
        for lane in CONTROL_TIMING_LANES:
            item = histograms[lane]
            if (not isinstance(item, dict) or set(item) != {"counts", "max_ms"}
                    or not isinstance(item["counts"], list) or len(item["counts"]) != 5
                    or not all(bounded(count, CONTROL_TIMING_MAX_COUNTER) for count in item["counts"])
                    or not bounded(item["max_ms"], CONTROL_TIMING_MAX_COUNTER)):
                return False
    command = value.get("command_timing")
    if command is not None and not developer_command_telemetry.valid(command, value["observed_at"]):
        return False
    return True


def advance(ring, entry):
    if (not isinstance(ring, dict) or set(ring) != {"schema", "snapshots"}
            or type(ring["schema"]) is not int or ring["schema"] != 1
            or not isinstance(ring["snapshots"], list)
            or len(ring["snapshots"]) > CAPACITY
            or not all(valid_snapshot(x, historical=True) for x in ring["snapshots"])
            or not valid_snapshot(entry)):
        raise ValueError("invalid telemetry ring")
    old = ring["snapshots"]
    if old and ({k: v for k, v in old[-1].items() if k != "observed_at"}
                == {k: v for k, v in entry.items() if k != "observed_at"}):
        return ring
    updated = {"schema": 1, "snapshots": (old + [entry])[-CAPACITY:]}
    size = len(encode(updated))
    snapshots = updated["snapshots"]
    first = 0
    while size > MAX_BYTES and first < len(snapshots) - 1:
        # Canonical encoding has one newline per standalone row; removing
        # a row from a non-singleton array removes one comma instead.
        size -= len(encode(snapshots[first]))
        first += 1
    if size > MAX_BYTES:
        raise ValueError("oversized telemetry snapshot")
    updated["snapshots"] = snapshots[first:]
    return updated


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def _kill(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, 9)
        else:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def api(*args, input_data=None, timeout=API_TIMEOUT):
    """Run the transport with output bounded while it is produced; failures stay generic."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as out, \
            tempfile.TemporaryFile() as err:
        stdin.write(input_data or b"")
        stdin.seek(0)
        extra = {"start_new_session": True} if os.name == "posix" else {}
        try:
            proc = subprocess.Popen([*API_COMMAND, *args], stdin=stdin, stdout=out,
                                    stderr=err, **extra)
        except OSError:
            raise RuntimeError("private telemetry transport failed") from None
        try:
            while proc.poll() is None:
                if (time.monotonic() >= deadline
                        or os.fstat(out.fileno()).st_size > MAX_API_OUTPUT
                        or os.fstat(err.fileno()).st_size > MAX_API_OUTPUT):
                    raise RuntimeError("private telemetry transport failed")
                time.sleep(0.02)
            if (proc.returncode or os.fstat(out.fileno()).st_size > MAX_API_OUTPUT
                    or os.fstat(err.fileno()).st_size > MAX_API_OUTPUT):
                raise RuntimeError("private telemetry transport failed")
            out.seek(0)
            return out.read()
        finally:
            if proc.poll() is None:  # never signal a reaped pid; it may be reused
                _kill(proc)


def publish(entry, request=api):
    if not valid_snapshot(entry):
        raise ValueError("invalid telemetry snapshot")
    info = json.loads(request(f"repos/{REPO}"))
    if info.get("private") is not True or info.get("full_name", "").casefold() != REPO:
        raise RuntimeError("private runner identity not verified")
    endpoint = f"repos/{REPO}/contents/{PATH}"
    current = json.loads(request(f"{endpoint}?ref={BRANCH}"))
    sha = current.get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("invalid remote blob identity")
    size = current.get("size")
    encoded = current.get("content")
    if (current.get("encoding") != "base64" or type(size) is not int
            or not 0 <= size <= MAX_BYTES or not isinstance(encoded, str)
            or len(encoded) > 2 * MAX_BYTES):
        raise RuntimeError("invalid remote ring size or encoding")
    raw = base64.b64decode(encoded.replace("\n", ""), validate=True)
    if len(raw) != size:
        raise RuntimeError("remote ring size mismatch")
    ring = json.loads(raw)
    updated = advance(ring, entry)
    if updated == ring:
        return "unchanged"
    payload = encode({"branch": BRANCH, "message": "telemetry: bounded developer snapshot",
                      "sha": sha, "content": base64.b64encode(encode(updated)).decode("ascii")})
    # Use stdin: a large ring exceeds Windows and POSIX per-argument limits.
    # Exact old blob SHA: a concurrent writer must fail, never overwrite.
    request("-X", "PUT", endpoint, "--input", "-", input_data=payload)
    return "published"


def reserve_attempt(state_path, *, now=None, interval=MIN_INTERVAL):
    """Atomically reserve one publication attempt before collection or network.

    Failed/unchanged attempts also consume the cooldown. A backwards clock
    resets the reservation instead of permanently disabling collection.
    No network or activity DB access occurs under the state lock.
    """
    if type(interval) is not int or not ENROLLED_MIN_INTERVAL <= interval <= MIN_INTERVAL:
        raise ValueError("invalid publication interval")
    stamp = int(time.time() if now is None else now)
    allowed = False

    def reserve(state):
        nonlocal allowed
        previous = state.get("attempted_at")
        if type(previous) is int and 0 <= stamp - previous < interval:
            return
        state["attempted_at"] = stamp
        allowed = True

    if not store.Store(state_path).update(reserve):
        raise RuntimeError("telemetry attempt state unavailable")
    return allowed


STANDARD_ROOT_NAMES = ("smoothcast", "SmoothCast")  # canonical first, retired legacy second


def resolve_install_root(explicit=None, *, home=None):
    """Resolve the installed tree each cycle; legacy unit roots migrate, custom roots do not."""
    base = Path(home) if home is not None else Path.home()
    opt = base / ".local" / "opt"
    candidates = [opt / name for name in STANDARD_ROOT_NAMES]
    if explicit is not None:
        explicit = Path(explicit)
        if (explicit / "sc.py").is_file():
            return explicit
        if explicit not in candidates:
            raise ValueError("explicit installation root is not a SmoothCast tree")
    for root in candidates:
        if (root / "sc.py").is_file():
            return root
    raise ValueError("no standard SmoothCast installation found")


UNIT_TEMPLATE = """[Unit]
Description=SmoothCast enrolled runner telemetry
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
Type=simple
ExecStart="{python}" "{script}" --publish --standard-root --interval 60
Restart=on-failure
RestartSec=60
WatchdogSec=900

[Install]
WantedBy=default.target
"""


def render_unit(python, script):
    """User unit that re-resolves the install root every run; no secrets or home paths."""
    if any(c in f"{python}{script}" for c in '"\\\n\r%$'):
        raise ValueError("unsafe unit path")
    return UNIT_TEMPLATE.format(python=python, script=script)


def selected_database(db=None, install_root=None):
    if install_root is not None:
        root = Path(install_root).resolve()
        if not (root / "sc.py").is_file():
            raise ValueError("explicit installation root is not a SmoothCast tree")
        return install_store.database_path(root)
    return Path(db) if db is not None else install_store.database_path()


def existing_database(db):
    return not db.is_symlink() and db.is_file()


def enroll(db):
    """Explicit developer action only, on an existing installation database."""
    if not existing_database(db):
        raise ValueError("installation database unavailable")
    marker = db.with_name("developer-telemetry.enabled")
    if developer_command_telemetry.enrolled(db):
        return
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)


def timing_status(db, name, reader, now):
    if not developer_command_telemetry.enrolled(db):
        return "not_enrolled"
    path = db.with_name(name)
    if path.is_symlink():
        return "invalid"
    try:
        if not path.is_file():
            return "missing"
        with path.open("rb") as handle:
            raw = handle.read(32769)
        if len(raw) > 32768:
            return "invalid"
        value = json.loads(raw)
        stamp = value.get("observed_at") if isinstance(value, dict) else None
        if type(stamp) is not int:
            return "invalid"
        if stamp > now + 10:
            return "future"
        if now - stamp > CONTROL_TIMING_MAX_AGE:
            return "stale"
        sample = reader()
        return "fresh" if sample and re.fullmatch(r"[0-9a-f]{40}", sample.get("build_sha") or "") else "invalid"
    except (OSError, ValueError, TypeError, RecursionError):
        return "invalid"


def doctor(db):
    """Local, bounded classification; no paths, credentials or raw values."""
    now = int(time.time())
    return {
        "database": "present" if existing_database(db) else "missing",
        "enrolled": developer_command_telemetry.enrolled(db),
        "control": timing_status(db, "control-timing.json",
                                 lambda: _control_timing(db, observed_at=now), now),
        "command": timing_status(db, developer_command_telemetry.NAME,
                                 lambda: developer_command_telemetry.read(db, now), now),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--doctor", action="store_true", help="local timing delivery status")
    mode.add_argument("--enroll", action="store_true", help="explicitly enable local timing collection")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--db", type=Path)
    target.add_argument("--install-root", type=Path, help="stable installed root, not publisher checkout")
    target.add_argument("--standard-root", action="store_true",
                        help="resolve ~/.local/opt/smoothcast (legacy SmoothCast fallback) each run")
    parser.add_argument("--interval", type=int, default=MIN_INTERVAL,
                        help="publish interval in seconds; 60..900, shorter only for enrolled explicit target")
    parser.add_argument("--log", type=Path)
    parser.add_argument("--state", type=Path, help="override private attempt state path")
    args = parser.parse_args()
    try:
        if args.standard_root:
            args.install_root = resolve_install_root()
        elif args.install_root is not None:
            args.install_root = resolve_install_root(args.install_root)
        explicit = args.db is not None or args.install_root is not None
        db = selected_database(args.db, args.install_root)
        if args.enroll:
            if not explicit:
                raise ValueError("explicit installation required")
            enroll(db)
            print("enrolled")
            return 0
        if args.doctor:
            print(encode(doctor(db)).decode("ascii"), end="")
            return 0
        fast = args.interval != MIN_INTERVAL
        if fast and (not args.publish or not explicit or args.state is not None
                     or not ENROLLED_MIN_INTERVAL <= args.interval < MIN_INTERVAL
                     or not existing_database(db) or not developer_command_telemetry.enrolled(db)):
            raise ValueError("fast publish requires enrolled explicit installation and shared cooldown")
        if args.publish:
            state = args.state if args.state is not None else db.with_name("telemetry-attempt.json")
            if not reserve_attempt(state, interval=args.interval):
                print("rate_limited")
                return 0
        entry = snapshot(db, args.log)
        if fast:
            if not developer_command_telemetry.enrolled(db):
                raise ValueError("enrollment revoked")
            if (not entry.get("control_timing") or not entry.get("command_timing")
                    or not entry.get("install_correlation")):
                print("waiting_for_runtime_samples")
                return 2
        if args.preview:
            print(encode(entry).decode("ascii"), end="")
        else:
            print(publish(entry))
    except Exception:  # noqa: BLE001 - never expose raw logs, credentials or transport stderr
        print("Telemetry unavailable; check local database and private runner access.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
