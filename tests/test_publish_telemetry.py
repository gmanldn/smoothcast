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

    def request(*args, input_data=None):
        calls.append((args, input_data))
        if len(calls) == 3:
            raise RuntimeError("conflict")
        return json.dumps(responses.pop(0)).encode()

    with pytest.raises(RuntimeError, match="conflict"):
        telemetry.publish(entry(1), request)
    args, body = calls[-1]
    assert args[-2:] == ("--input", "-")
    payload = json.loads(body)
    assert payload["sha"] == "b" * 40
    assert payload["branch"] == "diagnostics"
    assert json.loads(base64.b64decode(payload["content"]))["snapshots"] == [entry(1)]
    assert len(calls) == 3


def test_invalid_entry_never_contacts_network():
    def request(*args, **kwargs):
        pytest.fail("network must not be contacted")

    with pytest.raises(ValueError):
        telemetry.publish(dict(entry(1), private_path="/secret"), request)


@pytest.mark.parametrize("size,content", [
    (True, "e30="), (100, "e30="), (2, "e3!0="),
])
def test_invalid_remote_blob_never_written(size, content):
    calls = []

    def request(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            return json.dumps({"private": True, "full_name": telemetry.REPO}).encode()
        if len(calls) == 2:
            return json.dumps({"sha": "b" * 40, "encoding": "base64",
                               "size": size, "content": content}).encode()
        pytest.fail("invalid remote blob must not be overwritten")

    with pytest.raises((RuntimeError, ValueError)):
        telemetry.publish(entry(1), request)
    assert len(calls) == 2


def test_api_sends_large_request_via_stdin(monkeypatch):
    from types import SimpleNamespace

    def run(args, **kwargs):
        assert args == ["gh", "api", "--input", "-"]
        assert kwargs["input"] == b"x" * 200_000
        return SimpleNamespace(returncode=0, stdout=b"ok")

    monkeypatch.setattr(telemetry.subprocess, "run", run)
    assert telemetry.api("--input", "-", input_data=b"x" * 200_000) == b"ok"
