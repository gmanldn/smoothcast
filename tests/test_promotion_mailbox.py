"""Private local mailbox: authenticated one-shot grants and no replay."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys

import pytest

# The mailbox proves a private directory with POSIX descriptors; elsewhere it fails closed
# (test_mailbox_fails_closed_without_posix_descriptors) and these behaviours cannot run.
pytestmark = pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="POSIX directory descriptors")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_handoff as h
from promotion_mailbox import Mailbox, MailboxError


@pytest.fixture
def setup(tmp_path):
    directory = tmp_path / "mailbox"
    directory.mkdir(mode=0o700)
    now = [1000]
    box = Mailbox(directory, b"x" * 32, clock=lambda: now[0])
    request = h.make_request("a" * 40, "b" * 40, clock=lambda: now[0])
    return box, request, now


def test_grant_round_trip_and_replay(setup):
    box, request, _ = setup
    box.submit(request)
    lease = [None, None]
    calls = []

    def transfer(holder, recipient, base):
        calls.append((holder, recipient, base))
        lease[:] = ["c" * 40, {"holder": recipient, "expires": 1120}]
        return lease[0]

    kwargs = dict(transfer=transfer, read_lease=lambda: tuple(lease), read_base=lambda: request["base"])
    ack = box.serve(request["request_id"], "owner", **kwargs)
    assert box.read_ack(request, read_lease=kwargs["read_lease"], read_base=kwargs["read_base"]) == ack
    with pytest.raises(MailboxError, match="already exists"):
        box.serve(request["request_id"], "owner", **kwargs)
    assert len(calls) == 1
    lease[:] = [None, None]
    with pytest.raises(h.HandoffError):
        box.read_ack(request, read_lease=kwargs["read_lease"], read_base=kwargs["read_base"])


def test_concurrent_claim_exactly_one_wins(setup):
    box, request, _ = setup
    box.submit(request)

    def claim(_):
        try:
            return box.claim(request["request_id"])
        except MailboxError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(claim, range(16))).count(request) == 1


@pytest.mark.parametrize("tamper", ["wrong-key", "bytes", "rename", "mode", "oversize", "symlink", "fifo"])
def test_unsafe_inputs_never_claim(setup, tamper):
    box, request, _ = setup
    box.submit(request)
    request_id = request["request_id"]
    path = box.directory / f"{request_id}.request.json"
    if tamper == "wrong-key":
        box = Mailbox(box.directory, b"y" * 32, clock=box.clock)
    elif tamper == "bytes":
        path.write_bytes(path.read_bytes().replace(b"a" * 40, b"c" * 40))
    elif tamper == "rename":
        request_id = "f" * 32
        path.rename(box.directory / f"{request_id}.request.json")
    elif tamper == "mode":
        path.chmod(0o644)
    elif tamper == "oversize":
        path.write_bytes(b"x" * 4097)
    elif tamper == "symlink":
        path.unlink()
        path.symlink_to("/dev/null")
    else:
        path.unlink()
        os.mkfifo(path, 0o600)
    with pytest.raises((MailboxError, OSError)):
        box.claim(request_id)
    assert not list(box.directory.glob("*.claim.json"))


def test_stale_request_and_insecure_directory_refused(setup):
    box, request, now = setup
    box.submit(request)
    now[0] = 1076
    with pytest.raises(h.HandoffError, match="budget"):
        box.claim(request["request_id"])
    now[0] = 1000
    box.directory.chmod(0o755)
    with pytest.raises(MailboxError, match="0700"):
        box.claim(request["request_id"])
    assert not list(box.directory.glob("*.claim.json"))


def test_interrupted_transfer_remains_claimed(setup):
    box, request, _ = setup
    box.submit(request)
    calls = []

    def transfer(*args):
        calls.append(args)
        raise RuntimeError("lost acknowledgement")

    kwargs = dict(transfer=transfer, read_lease=lambda: (None, None), read_base=lambda: request["base"])
    with pytest.raises(RuntimeError, match="lost acknowledgement"):
        box.serve(request["request_id"], "owner", **kwargs)
    with pytest.raises(MailboxError, match="already exists"):
        box.serve(request["request_id"], "owner", **kwargs)
    assert len(calls) == 1
    assert not list(box.directory.glob("*.ack.json"))


def test_ack_requires_claim_and_exact_request(setup):
    box, request, _ = setup
    ack = {"request": request, "lease_sha": "c" * 40, "lease_expires": 1120}
    with pytest.raises(FileNotFoundError):
        box.acknowledge(request, ack)
    box.submit(request)
    box.claim(request["request_id"])
    with pytest.raises(MailboxError):
        box.acknowledge({**request, "candidate": "d" * 40}, ack)
    box.acknowledge(request, ack)
    with pytest.raises(MailboxError, match="already exists"):
        box.acknowledge(request, ack)
