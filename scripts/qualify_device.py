#!/usr/bin/env python3
"""Record observed real-device qualification results without controlling devices.

This helper guides a human through the standard scenario list and writes one
schema-compatible YAML record. It never discovers, contacts, or controls a
receiver. Only outcomes the tester confirms are recorded as passed or failed.
"""
from __future__ import annotations

import argparse
from datetime import date
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data" / "devices"
ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PROTOCOLS = ("cast", "dlna", "airplay", "roku")
SCENARIOS = (
    "direct_play", "transcode", "pause", "long_pause", "seek", "volume",
    "subtitles", "speed", "track_change", "end_of_media", "queue_advance",
)
STATUSES = ("passed", "failed", "not_tested")


def validate_metadata(*, ident: str, model: str, protocol: str, firmware: str,
                      version: str, os_name: str, tester: str, record_date: str) -> None:
    """Reject malformed or empty record identity before asking for results."""
    if not isinstance(ident, str) or not ID.fullmatch(ident):
        raise ValueError("id must contain lowercase letters, digits, and hyphens")
    if protocol not in PROTOCOLS:
        raise ValueError(f"protocol must be one of: {', '.join(PROTOCOLS)}")
    for name, value in (("model", model), ("SmoothCast version", version),
                        ("OS", os_name), ("tester", tester)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} is required")
    if not isinstance(firmware, str):
        raise ValueError("firmware must be text (use an empty value when unknown)")
    try:
        date.fromisoformat(record_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("date must use YYYY-MM-DD") from exc


def collect_scenarios(*, input_fn: Callable[[str], str] = input,
                      supplied: list[str] | None = None) -> dict[str, str]:
    """Collect one explicit result per scenario; unrun cases stay not_tested."""
    if supplied is not None:
        result: dict[str, str] = {}
        for entry in supplied:
            name, separator, status = entry.partition("=")
            if not separator or name not in SCENARIOS or status not in STATUSES:
                raise ValueError("scenario entries must be SCENARIO=passed|failed|not_tested")
            if name in result:
                raise ValueError(f"scenario was supplied more than once: {name}")
            result[name] = status
        return {name: result.get(name, "not_tested") for name in SCENARIOS}

    outcomes: dict[str, str] = {}
    print("Record only results you observed on this named receiver.")
    for name in SCENARIOS:
        while True:
            answer = input_fn(f"{name} [passed/failed/not_tested] (default not_tested): ").strip()
            status = answer or "not_tested"
            if status in STATUSES:
                outcomes[name] = status
                break
            print("Enter passed, failed, or not_tested.", file=sys.stderr)
    return outcomes


def make_record(*, ident: str, model: str, protocol: str, firmware: str,
                version: str, os_name: str, tester: str, record_date: str,
                notes: str, scenarios: dict[str, str]) -> dict:
    validate_metadata(ident=ident, model=model, protocol=protocol, firmware=firmware,
                      version=version, os_name=os_name, tester=tester,
                      record_date=record_date)
    if not isinstance(notes, str):
        raise ValueError("notes must be text")
    if not isinstance(scenarios, dict) or set(scenarios) != set(SCENARIOS):
        raise ValueError("scenario results must cover the complete standard scenario list")
    if any(status not in STATUSES for status in scenarios.values()):
        raise ValueError("scenario results must be passed, failed, or not_tested")
    if not any(status != "not_tested" for status in scenarios.values()):
        raise ValueError("at least one observed scenario is required; no results were recorded")
    return {
        "id": ident,
        "model": model.strip(),
        "protocol": protocol,
        "firmware": firmware.strip(),
        "smoothcast_version": version.strip(),
        "os": os_name.strip(),
        "date": record_date,
        "tester": tester.strip(),
        "scenarios": scenarios,
        "notes": notes.strip(),
    }


def write_record(record: dict, output_dir: Path, *, overwrite: bool = False) -> Path:
    """Atomically save a completed record without overwriting another by default."""
    destination = output_dir / f"{record['id']}.yaml"
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(record, sort_keys=False, allow_unicode=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{record['id']}.", suffix=".tmp", dir=output_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(temporary, destination)
        else:
            # A same-directory hard link publishes atomically and fails if a
            # competing writer already created the record; no check-then-write race.
            os.link(temporary, destination)
            os.unlink(temporary)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", required=True, help="stable filename id, e.g. lounge-chromecast")
    parser.add_argument("--model", required=True, help="receiver model as observed on the device")
    parser.add_argument("--protocol", required=True, choices=PROTOCOLS)
    parser.add_argument("--firmware", default="", help="firmware version, or empty if unknown")
    parser.add_argument("--version", required=True, help="running SmoothCast version/build")
    parser.add_argument("--os", required=True, help="computer OS and version")
    parser.add_argument("--tester", required=True, help="name or agreed tester identifier")
    parser.add_argument("--date", default=date.today().isoformat(), help="observation date YYYY-MM-DD")
    parser.add_argument("--notes", default="", help="brief non-sensitive observations")
    parser.add_argument("--scenario", action="append", metavar="NAME=RESULT",
                        help="supply an observed result; repeat as needed; unspecified scenarios stay not_tested")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--overwrite", action="store_true", help="replace an existing record with this id")
    args = parser.parse_args(argv)
    try:
        scenarios = collect_scenarios(supplied=args.scenario)
        record = make_record(ident=args.id, model=args.model, protocol=args.protocol,
                             firmware=args.firmware, version=args.version, os_name=args.os,
                             tester=args.tester, record_date=args.date, notes=args.notes,
                             scenarios=scenarios)
        path = write_record(record, args.output_dir, overwrite=args.overwrite)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Could not record device qualification: {exc}", file=sys.stderr)
        return 2
    print(f"Saved observed results to {path}")
    print("This record does not imply support beyond this device, firmware, OS, and build.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
