"""Bounded promotion request/ack protocol for the existing coordinator lease.

Transport and owner authentication are deliberately external. Only the current
coordinator may grant an already authorised request at an idle mutation boundary.
An acknowledgement is not release certification or permission to bypass a PR.
"""
from __future__ import annotations

import re
import secrets
import time

MAX_WINDOW = 120
MIN_BUDGET = 45
CLOCK_SKEW = 5
_SHA = re.compile(r"[0-9a-f]{40}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_REQUEST_KEYS = {"schema", "request_id", "candidate", "base", "issued", "deadline"}
_ACK_KEYS = {"request", "lease_sha", "lease_expires"}


class HandoffError(RuntimeError):
    """No usable handoff; stop before mutation and reobserve."""


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _check_request(request, now):
    if (type(request) is not dict or set(request) != _REQUEST_KEYS
            or type(request["schema"]) is not int or request["schema"] != 1
            or not isinstance(request["request_id"], str)
            or not _NONCE.fullmatch(request["request_id"])
            or not _sha(request["candidate"]) or not _sha(request["base"])
            or type(request["issued"]) is not int or type(request["deadline"]) is not int
            or not 0 < request["deadline"] - request["issued"] <= MAX_WINDOW
            or request["issued"] > now + CLOCK_SKEW):
        raise HandoffError("invalid promotion request")
    if request["deadline"] - now < MIN_BUDGET:
        raise HandoffError("promotion request has insufficient remaining budget")


def make_request(candidate, base, *, clock=time.time):
    """Create a fresh, serialisable request, without reserving or mutating refs."""
    issued = int(clock())
    request = {"schema": 1, "request_id": secrets.token_hex(16),
               "candidate": candidate, "base": base,
               "issued": issued, "deadline": issued + MAX_WINDOW}
    _check_request(request, clock())
    return request


def recipient(request):
    """Each request has its own lease-holder identity; never reuse another nonce."""
    return "promotion:" + request["request_id"]


def verify(request, ack, *, read_lease, read_base, clock=time.time):
    """Read-only, exact-grant fence: never acquire or renew an expired lease.

    Call immediately before a bounded remote mutation. The mutation itself must
    still enforce the expected base and head at the server, not just in this read.
    """
    _check_request(request, clock())
    if (type(ack) is not dict or set(ack) != _ACK_KEYS or ack["request"] != request
            or not _sha(ack["lease_sha"]) or type(ack["lease_expires"]) is not int):
        raise HandoffError("acknowledgement does not match request")
    _check_request(ack["request"], clock())
    expected = (ack["lease_sha"], {"holder": recipient(request), "expires": ack["lease_expires"]})
    if read_lease() != expected:
        raise HandoffError("exact transferred lease no longer held")
    if read_base() != request["base"]:
        raise HandoffError("develop moved after handoff")
    if read_lease() != expected:
        raise HandoffError("transferred lease changed during verification")
    if min(request["deadline"], ack["lease_expires"]) - clock() < MIN_BUDGET:
        raise HandoffError("handoff has insufficient remaining mutation budget")
    return ack["lease_sha"]


def grant(request, holder, *, transfer, read_lease, read_base, clock=time.time):
    """Grant a trusted owner request once using integration_queue.lease_transfer.

    The caller must establish authorisation and an idle boundary before invoking
    this function. A transfer error or failed acknowledgement is not retried or
    rolled back here; the original coordinator must stop and reobserve ownership.
    """
    _check_request(request, clock())
    request = dict(request)
    if read_base() != request["base"]:
        raise HandoffError("develop moved before handoff")
    _check_request(request, clock())
    sha = transfer(holder, recipient(request), request["base"])
    observed, data = read_lease()
    if (not _sha(sha) or observed != sha or type(data) is not dict
            or data.get("holder") != recipient(request) or type(data.get("expires")) is not int):
        raise HandoffError("transferred lease could not be acknowledged; stop and reobserve")
    ack = {"request": request, "lease_sha": sha, "lease_expires": data["expires"]}
    verify(request, ack, read_lease=read_lease, read_base=read_base, clock=clock)
    return ack
