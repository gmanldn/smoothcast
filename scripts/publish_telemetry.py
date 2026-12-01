#!/usr/bin/env python3
"""Explicit developer telemetry export to the private runner; never called by the app."""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import developer_command_telemetry  # noqa: E402
import error_tail  # noqa: E402
import errors  # noqa: E402
import install_store  # noqa: E402
import store  # noqa: E402
import version  # noqa: E402

REPO = "gmanldn/smoothcast-runner"
BRANCH = "diagnostics"
PATH = "telemetry/ring.json"
MIN_INTERVAL = 900
CAPACITY = 96
MAX_BYTES = 256 * 1024
CONTROL_TIMING_MAX_AGE = 120
CONTROL_TIMING_LANES = ("urgent_wait", "normal_lateness", "urgent_run",
                        "normal_run", "reader_run")
CONTROL_TIMING_BUCKETS = [10, 50, 100, 250]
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
    def bounded(number):
        return type(number) is int and 0 <= number <= 262144
    if not all(bounded(pending[key]) for key in ("urgent", "normal")):
        return None
    clean = {}
    for lane in CONTROL_TIMING_LANES:
        item = histograms[lane]
        if (not isinstance(item, dict) or set(item) != {"counts", "max_ms"}
                or not isinstance(item["counts"], list) or len(item["counts"]) != 5
                or not all(bounded(count) for count in item["counts"])
                or not bounded(item["max_ms"])):
            return None
        clean[lane] = {"counts": item["counts"], "max_ms": item["max_ms"]}
    return {"observed_at": stamp, "build_sha": build, "generation": generation,
            "bucket_upper_ms": CONTROL_TIMING_BUCKETS,
            "pending": {key: pending[key] for key in ("urgent", "normal")},
            "histograms": clean}


def snapshot(db=None, log=None):
    # Export counts only, never local activity detail strings or identifiers.
    counts = install_store.activity_summary(path=db)["by_type"]
    records = error_tail.read_records(log)
    codes = {}
    for record in records:
        for code in set(error_tail._codes_in(record)):
            codes[code] = codes.get(code, 0) + 1
    # Attribute telemetry to the code this process loaded at startup. The
    # checkout may have been replaced while this scheduled process was alive.
    sha = version.RUNNING_REVISION
    now = int(time.time())
    target = Path(db) if db is not None else install_store.database_path()
    result = {"observed_at": now,
            "build_sha": sha if re.fullmatch(r"[0-9a-f]{40}", sha) else "",
            "activity": {k: min(2000, v) for k, v in counts.items() if k in EVENTS},
            "control_timing": _control_timing(db, observed_at=now),
            "command_timing": developer_command_telemetry.read(target, now),
            "errors": codes}
    correlation = developer_command_telemetry.install_correlation(target)
    if correlation is not None:
        result["install_correlation"] = correlation
    return result


def valid_snapshot(value):
    required = {"observed_at", "build_sha", "activity", "errors"}
    if (not isinstance(value, dict) or not required <= set(value)
            or not set(value) <= required | {"control_timing", "command_timing",
                                           "install_correlation"}):
        return False
    if type(value["observed_at"]) is not int or not 0 <= value["observed_at"] < 2**53:
        return False
    if not isinstance(value["build_sha"], str) or not re.fullmatch(r"(?:[0-9a-f]{40})?", value["build_sha"]):
        return False
    if ("install_correlation" in value
            and (not isinstance(value["install_correlation"], str)
                 or not re.fullmatch(r"[0-9a-f]{32}", value["install_correlation"]))):
        return False
    for key, allowed in (("activity", EVENTS), ("errors", errors.CATALOGUE)):
        counts = value[key]
        if not isinstance(counts, dict) or any(
            k not in allowed or type(v) is not int or not 0 <= v <= 262144
            for k, v in counts.items()
        ):
            return False
    if "control_timing" in value and value["control_timing"] is not None:
        control = value["control_timing"]
        if not isinstance(control, dict) or set(control) != {
                "observed_at", "build_sha", "generation", "bucket_upper_ms", "pending", "histograms"}:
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
        def bounded(number):
            return type(number) is int and 0 <= number <= 262144
        if not all(bounded(pending[key]) for key in pending):
            return False
        if not isinstance(histograms, dict) or set(histograms) != set(CONTROL_TIMING_LANES):
            return False
        for lane in CONTROL_TIMING_LANES:
            item = histograms[lane]
            if (not isinstance(item, dict) or set(item) != {"counts", "max_ms"}
                    or not isinstance(item["counts"], list) or len(item["counts"]) != 5
                    or not all(bounded(count) for count in item["counts"])
                    or not bounded(item["max_ms"])):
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
            or not all(valid_snapshot(x) for x in ring["snapshots"])
            or not valid_snapshot(entry)):
        raise ValueError("invalid telemetry ring")
    old = ring["snapshots"]
    if old and ({k: v for k, v in old[-1].items() if k != "observed_at"}
                == {k: v for k, v in entry.items() if k != "observed_at"}):
        return ring
    updated = {"schema": 1, "snapshots": (old + [entry])[-CAPACITY:]}
    while len(encode(updated)) > MAX_BYTES and len(updated["snapshots"]) > 1:
        updated["snapshots"].pop(0)
    if len(encode(updated)) > MAX_BYTES:
        raise ValueError("oversized telemetry snapshot")
    return updated


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def api(*args, input_data=None):
    result = subprocess.run(["gh", "api", *args], input=input_data,
                            capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("private telemetry transport failed")
    return result.stdout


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


def reserve_attempt(state_path, *, now=None):
    """Atomically reserve one publication attempt before collection or network.

    Failed/unchanged attempts also consume the cooldown. A backwards clock
    resets the reservation instead of permanently disabling collection.
    No network or activity DB access occurs under the state lock.
    """
    stamp = int(time.time() if now is None else now)
    allowed = False

    def reserve(state):
        nonlocal allowed
        previous = state.get("attempted_at")
        if type(previous) is int and 0 <= stamp - previous < MIN_INTERVAL:
            return
        state["attempted_at"] = stamp
        allowed = True

    if not store.Store(state_path).update(reserve):
        raise RuntimeError("telemetry attempt state unavailable")
    return allowed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--publish", action="store_true")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--state", type=Path, help="override private attempt state path")
    args = parser.parse_args()
    try:
        if args.publish:
            db = args.db if args.db is not None else install_store.database_path()
            state = args.state if args.state is not None else db.with_name("telemetry-attempt.json")
            if not reserve_attempt(state):
                print("rate_limited")
                return 0
        entry = snapshot(args.db, args.log)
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
