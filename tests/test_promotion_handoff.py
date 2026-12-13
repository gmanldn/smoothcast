"""CI 2: request binding, expiry, lost ownership and no retry after handoff."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_handoff as h


BASE = "a" * 40
CANDIDATE = "b" * 40
LEASE = "c" * 40


class Remote:
    def __init__(self):
        self.now = 1000
        self.base = BASE
        self.lease = (None, None)
        self.transfers = []

    def clock(self):
        return self.now

    def read_base(self):
        return self.base

    def read_lease(self):
        return self.lease

    def transfer(self, holder, recipient, base):
        self.transfers.append((holder, recipient, base))
        self.lease = (LEASE, {"holder": recipient, "expires": self.now + 120})
        return LEASE

    def request(self):
        return h.make_request(CANDIDATE, BASE, clock=self.clock)

    def grant(self, request):
        return h.grant(request, "coordinator:1", transfer=self.transfer,
                       read_lease=self.read_lease, read_base=self.read_base, clock=self.clock)

    def verify(self, request, ack):
        return h.verify(request, ack, read_lease=self.read_lease,
                        read_base=self.read_base, clock=self.clock)


def test_request_is_unique_and_read_only():
    remote = Remote()
    a, b = remote.request(), remote.request()
    assert a != b and h.recipient(a) != h.recipient(b)
    assert remote.transfers == []
    assert json.loads(json.dumps(a)) == a


def test_exact_grant_round_trips_and_verification_never_transfers():
    remote = Remote()
    request = remote.request()
    ack = json.loads(json.dumps(remote.grant(request)))
    assert remote.verify(request, ack) == LEASE
    assert remote.transfers == [("coordinator:1", h.recipient(request), BASE)]


@pytest.mark.parametrize("field,value", [
    ("candidate", "d" * 40), ("base", "d" * 40), ("request_id", "0" * 32),
    ("deadline", 1110), ("schema", True),
])
def test_ack_cannot_authorise_another_request(field, value):
    remote = Remote()
    request = remote.request()
    ack = remote.grant(request)
    with pytest.raises(h.HandoffError):
        remote.verify({**request, field: value}, ack)
    assert len(remote.transfers) == 1


@pytest.mark.parametrize("field,value", [
    ("candidate", "HEAD"), ("base", "a" * 39), ("request_id", "invalid"),
    ("issued", 1010), ("deadline", 1121), ("schema", True),
])
def test_invalid_requests_never_transfer(field, value):
    remote = Remote()
    request = {**remote.request(), field: value}
    with pytest.raises(h.HandoffError):
        remote.grant(request)
    assert remote.transfers == []


def test_stale_request_or_moved_base_never_transfers():
    remote = Remote()
    request = remote.request()
    remote.base = "d" * 40
    with pytest.raises(h.HandoffError, match="develop moved"):
        remote.grant(request)
    remote.base = BASE
    remote.now = 1076
    with pytest.raises(h.HandoffError, match="budget"):
        remote.grant(request)
    assert remote.transfers == []


@pytest.mark.parametrize("change", ["expired", "new_lease", "new_holder", "moved_base", "missing"])
def test_old_ack_cannot_be_used_after_ownership_or_base_changes(change):
    remote = Remote()
    request = remote.request()
    ack = remote.grant(request)
    if change == "expired":
        remote.now = 1076
    elif change == "new_lease":
        remote.lease = ("d" * 40, remote.lease[1])
    elif change == "new_holder":
        remote.lease = (LEASE, {"holder": "other", "expires": 1120})
    elif change == "moved_base":
        remote.base = "d" * 40
    else:
        remote.lease = (None, None)
    with pytest.raises(h.HandoffError):
        remote.verify(request, ack)
    assert len(remote.transfers) == 1


def test_lost_lease_during_base_read_fails_closed():
    remote = Remote()
    request = remote.request()
    ack = remote.grant(request)

    def read_base():
        remote.lease = (None, None)
        return BASE

    remote.read_base = read_base
    with pytest.raises(h.HandoffError, match="changed during"):
        remote.verify(request, ack)


def test_slow_reads_consume_mutation_budget():
    remote = Remote()
    request = remote.request()
    ack = remote.grant(request)

    def read_base():
        remote.now += 76
        return BASE

    remote.read_base = read_base
    with pytest.raises(h.HandoffError, match="budget"):
        remote.verify(request, ack)


def test_lost_transfer_ack_never_retries_or_returns_authority():
    remote = Remote()
    request = remote.request()
    real = remote.transfer

    def transfer(*args):
        real(*args)
        raise RuntimeError("lost acknowledgement")

    remote.transfer = transfer
    with pytest.raises(RuntimeError, match="lost acknowledgement"):
        remote.grant(request)
    assert len(remote.transfers) == 1
    assert remote.lease[1]["holder"] == h.recipient(request)
