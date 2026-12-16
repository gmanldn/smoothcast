"""Actual mailbox with deterministic remote observations at coordinator boundaries."""
import os
from pathlib import Path
import sys

import pytest

# The mailbox proves a private directory with POSIX descriptors; elsewhere it fails closed
# (test_mailbox_fails_closed_without_posix_descriptors) and these behaviours cannot run.
pytestmark = pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="POSIX directory descriptors")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_handoff as h
from promotion_boundary import Boundary, configured, ENV
from promotion_mailbox import Mailbox, MailboxError


class Remote:
    def __init__(self, directory):
        self.now = 1000
        self.base = "a" * 40
        self.box = Mailbox(directory, b"x" * 32, clock=self.clock)
        self.boundary = Boundary(self.box, clock=self.clock)
        self.calls = []
        self.lease = ("b" * 40, {"holder": "coordinator", "expires": 1120})
        self.available = True
        self.fail = False

    def clock(self):
        return self.now

    def request(self):
        request = h.make_request("d" * 40, self.base, clock=self.clock)
        self.box.submit(request)
        return request

    def read_base(self):
        self.calls.append("base")
        return self.base

    def read_lease(self):
        self.calls.append("lease")
        return self.lease

    def acquire(self, holder):
        self.calls.append("acquire")
        return self.available

    def transfer(self, holder, recipient, base):
        self.calls.append("transfer")
        self.lease = ("c" * 40, {"holder": recipient, "expires": 1120})
        if self.fail:
            raise RuntimeError("lost acknowledgement")
        return self.lease[0]

    def poll(self):
        return self.boundary.poll("coordinator", acquire=self.acquire, transfer=self.transfer,
                                  read_lease=self.read_lease, read_base=self.read_base)


@pytest.fixture
def remote(tmp_path):
    directory = tmp_path / "mailbox"
    directory.mkdir(mode=0o700)
    return Remote(directory)


def test_disabled_and_empty_mailbox_has_no_remote_calls(remote):
    assert configured(environ={}) is None
    assert not remote.poll()
    assert remote.calls == []


def test_configured_secret_is_private(remote):
    key = remote.box.directory / "secret"
    key.write_bytes(b"x" * 32)
    key.chmod(0o600)
    assert configured(environ={ENV: str(remote.box.directory)}, clock=remote.clock)
    key.chmod(0o644)
    with pytest.raises(MailboxError):
        configured(environ={ENV: str(remote.box.directory)}, clock=remote.clock)
    key.unlink()
    key.symlink_to("/dev/null")
    with pytest.raises(OSError):
        configured(environ={ENV: str(remote.box.directory)}, clock=remote.clock)


def test_grant_stands_by_and_resumes_on_verified_release(remote):
    request = remote.request()
    assert remote.poll()
    assert remote.calls.count("transfer") == 1
    assert remote.box.read_ack(request, read_lease=remote.read_lease, read_base=remote.read_base)
    assert remote.poll()
    remote.lease = (None, None)  # unavailable is not proof of release
    assert remote.poll()
    remote.lease = ("e" * 40, {"holder": h.recipient(request), "expires": 1100})
    assert remote.poll()  # a changed ref with a live lease is still owned
    remote.lease = ("f" * 40, {"holder": h.recipient(request), "expires": 0})
    assert not remote.poll()
    assert remote.calls.count("transfer") == 1


@pytest.mark.parametrize("problem", ["expired", "moved", "wrong-key", "multiple", "inhibited"])
def test_unusable_request_never_acquires_or_transfers(remote, problem):
    request = remote.request()
    if problem == "expired":
        remote.now = 1076
    elif problem == "moved":
        remote.base = "e" * 40
    elif problem == "wrong-key":
        remote.boundary.mailbox = Mailbox(remote.box.directory, b"y" * 32, clock=remote.clock)
    elif problem == "multiple":
        remote.request()
    else:
        remote.boundary.inhibit()
    assert not remote.poll()
    assert "acquire" not in remote.calls and "transfer" not in remote.calls
    assert not (remote.box.directory / f"{request['request_id']}.claim.json").exists()


def test_other_holder_refusal_preserves_request(remote):
    request = remote.request()
    remote.available = False
    assert not remote.poll()
    assert remote.calls == ["base", "acquire"]
    assert not (remote.box.directory / f"{request['request_id']}.claim.json").exists()


def test_uncertain_transfer_stands_by_without_retry(remote):
    remote.request()
    remote.fail = True
    assert remote.poll()
    assert remote.poll()
    assert remote.calls.count("transfer") == 1
    remote.now = 1126
    assert not remote.poll()
    assert remote.calls.count("transfer") == 1


def test_scan_budget_defers_without_mutation(remote):
    remote.request()
    for n in range(512):
        (remote.box.directory / str(n)).touch()
    assert not remote.poll()
    assert remote.calls == []


def test_malformed_depth_does_not_starve_valid_promotion_request(remote, monkeypatch):
    import json

    bad = b'{"mac":"invalid","payload":[]}'
    path = remote.box.directory / ("0" * 32 + ".request.json")
    path.write_bytes(bad)
    path.chmod(0o600)
    request = {**h.make_request("d" * 40, remote.base, clock=remote.clock),
               "request_id": "1" * 32}
    remote.box.submit(request)
    real_loads = json.loads

    def loads(raw, *args, **kwargs):
        if raw == bad:
            raise RecursionError("decoder nesting budget")
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)
    assert remote.poll()
    assert remote.calls.count("transfer") == 1
    assert remote.box.read_ack(request, read_lease=remote.read_lease,
                               read_base=remote.read_base)
    assert not (remote.box.directory / ("0" * 32 + ".claim.json")).exists()
