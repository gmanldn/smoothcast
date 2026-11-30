"""Private telemetry ring: offline projection and fake transport only."""
import base64
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "publish_telemetry", Path(__file__).resolve().parents[1] / "scripts/publish_telemetry.py")
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)


def entry(n):
    return {"observed_at": n, "build_sha": "a" * 40,
            "activity": {"application_start": n}, "errors": {}}


def test_ring_wrap_and_dedupe():
    ring = {"schema": 1, "snapshots": []}
    for n in range(120):
        ring = telemetry.advance(ring, entry(n))
    assert len(ring["snapshots"]) == 96
    assert ring["snapshots"][0] == entry(24)
    assert telemetry.advance(ring, dict(entry(119), observed_at=200)) == ring
    assert len(telemetry.encode(ring)) <= telemetry.MAX_BYTES


def test_reject_unapproved_fields():
    ring = {"schema": 1, "snapshots": []}
    with pytest.raises(ValueError):
        telemetry.advance(ring, dict(entry(1), hostname="private-host"))
    with pytest.raises(ValueError):
        telemetry.advance(ring, dict(entry(1), activity={"secret": 1}))


def test_transport_checks_privacy_before_read():
    calls = []

    def request(*args):
        calls.append(args)
        return b'{"private":false,"full_name":"gmanldn/smoothcast-runner"}'

    with pytest.raises(RuntimeError):
        telemetry.publish(entry(1), request)
    assert len(calls) == 1


def test_cas_write_and_conflict():
    calls = []
    raw = b'{"schema":1,"snapshots":[]}'
    responses = [
        {"private": True, "full_name": telemetry.REPO},
        {"sha": "b" * 40, "encoding": "base64", "size": len(raw),
         "content": base64.b64encode(raw).decode()},
    ]

    def request(*args):
        calls.append(args)
        if len(calls) == 3:
            raise RuntimeError("conflict")
        return json.dumps(responses.pop(0)).encode()

    with pytest.raises(RuntimeError, match="conflict"):
        telemetry.publish(entry(1), request)
    assert "sha=" + "b" * 40 in calls[-1]
    assert "branch=diagnostics" in calls[-1]
    assert len(calls) == 3
