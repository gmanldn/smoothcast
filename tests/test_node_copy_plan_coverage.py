"""Extra branch coverage for receiver-side copy bookkeeping (#357)."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import node_copy_plan as ncp

DATA = b"hello world" * 10
SHA = hashlib.sha256(DATA).hexdigest()
GB = 1024 ** 3


def inc(**kw):
    args = dict(transfer_id="t1", size=len(DATA), sha256=SHA, consent=True, free_bytes=GB)
    args.update(kw)
    return ncp.Incoming(args.pop("transfer_id"), args.pop("size"), args.pop("sha256"), **args)


def feed(t, data=DATA, step=7):
    for i in range(0, len(data), step):
        assert t.chunk(i, data[i:i + step]) == (True, "")


def test_fresh_transfer_is_queued_at_zero():
    t = inc()
    assert (t.state, t.reason, t.offset, t.resume_from(), t.progress()) == (ncp.QUEUED, "", 0, 0, 0.0)


def test_digest_is_lowercased():
    assert inc(sha256=SHA.upper()).sha256 == SHA


@pytest.mark.parametrize("kw,fragment", [
    (dict(consent=False), "not allowed copies"),
    (dict(size=0), "Invalid"), (dict(size=-1), "Invalid"), (dict(size="10"), "Invalid"),
    (dict(sha256="abc"), "Invalid"), (dict(sha256="a" * 65), "Invalid"),
    (dict(free_bytes=0), "Not enough free space"),
])
def test_rejected_up_front(kw, fragment):
    t = inc(**kw)
    assert t.state == ncp.FAILED and fragment in t.reason


def test_consent_is_checked_before_everything_else():
    assert "not allowed" in inc(consent=False, size=0, free_bytes=0).reason


def test_quota_boundary_includes_reserve():
    reserve = 100
    assert inc(size=50, free_bytes=150, reserve_bytes=reserve).state == ncp.QUEUED
    assert inc(size=50, free_bytes=149, reserve_bytes=reserve).state == ncp.FAILED
    assert inc(size=50, free_bytes=GB, reserve_bytes=0).state == ncp.QUEUED
    assert inc(size=GB, free_bytes=GB).state == ncp.FAILED          # default 512 MiB reserve


def test_known_digest_short_circuits_to_done_but_failures_win():
    assert inc(known_digests={SHA}).state == ncp.DONE
    assert inc(known_digests={SHA}).reason == "Already saved on this computer."
    assert inc(known_digests={"other"}).state == ncp.QUEUED
    assert inc(known_digests=set()).state == ncp.QUEUED
    assert inc(known_digests={SHA}, free_bytes=0).state == ncp.FAILED
    assert inc(known_digests={SHA.upper()}).state == ncp.QUEUED     # set is matched exactly


def test_happy_path_in_order_chunks_verifies_ok():
    t = inc()
    feed(t)
    assert t.state == ncp.RECEIVING and t.progress() == 1.0
    assert t.finish() == (True, "") and t.state == ncp.DONE


def test_chunk_rejections_leave_state_untouched():
    t = inc()
    assert t.chunk(5, b"x") == (False, "Expected offset 0.")
    assert t.chunk(0, b"") == (False, "Bad chunk.")
    assert t.chunk(0, b"x" * (len(DATA) + 1)) == (False, "Bad chunk.")
    assert t.chunk(0, bytes(ncp.CHUNK_MAX + 1)) == (False, "Bad chunk.")
    assert (t.offset, t.state) == (0, ncp.QUEUED)
    assert t.chunk(0, DATA[:10]) == (True, "")
    assert t.chunk(0, DATA[:10]) == (False, "Expected offset 10.")      # replay is refused, not skipped
    assert t.resume_from() == 10


def test_chunk_exactly_filling_the_file_is_accepted():
    t = inc()
    assert t.chunk(0, DATA) == (True, "")
    assert t.chunk(len(DATA), b"x") == (False, "Bad chunk.")


def test_chunk_max_boundary():
    big = bytes(ncp.CHUNK_MAX)
    t = ncp.Incoming("t", ncp.CHUNK_MAX, "a" * 64, consent=True, free_bytes=10 * GB)
    assert t.chunk(0, big) == (True, "")


@pytest.mark.parametrize("terminal", ["fail", "cancel_then", "done"])
def test_inactive_transfers_refuse_chunks(terminal):
    t = inc(consent=False) if terminal == "fail" else inc(known_digests={SHA}) if terminal == "done" else inc()
    if terminal == "cancel_then":
        t.cancel()
    assert t.chunk(0, b"x") == (False, "Transfer is not active.")


def test_progress_with_odd_sizes():
    t = inc(size=0)
    assert t.progress() == 0.0
    t.size = "x"
    assert t.progress() == 0.0
    t2 = inc()
    t2.chunk(0, DATA[:len(DATA) // 2])
    assert t2.progress() == pytest.approx((len(DATA) // 2) / len(DATA))


def test_finish_without_data_or_when_inactive():
    t = inc()
    assert t.finish() == (False, "Nothing received.")
    assert t.state == ncp.QUEUED
    assert inc(consent=False).finish()[0] is False
    assert inc(known_digests={SHA}).finish() == (False, "Already saved on this computer.")


def test_finish_incomplete_and_mismatch_fail_permanently():
    t = inc()
    t.chunk(0, DATA[:10])
    assert t.finish() == (False, "The copy is incomplete.") and t.state == ncp.FAILED
    assert t.chunk(10, b"x") == (False, "Transfer is not active.")
    assert t.finish() == (False, "The copy is incomplete.")
    bad = inc()
    bad.chunk(0, b"X" * len(DATA))
    ok, why = bad.finish()
    assert ok is False and "didn't match" in why and bad.state == ncp.FAILED


def test_cancel_and_revoke_only_affect_active_transfers():
    t = inc()
    t.cancel("nope")
    assert (t.state, t.reason) == (ncp.CANCELLED, "nope")
    t.revoke()
    assert t.state == ncp.CANCELLED
    t2 = inc()
    t2.cancel()
    assert t2.reason == "Cancelled."
    r = inc()
    r.chunk(0, b"h")
    r.revoke()
    assert r.state == ncp.FAILED and "Permission was withdrawn" in r.reason
    done = inc()
    feed(done)
    done.finish()
    done.cancel()
    done.revoke()
    assert done.state == ncp.DONE


def test_restart_after_crash_resumes_and_still_verifies():
    t = inc()
    t.restart_after_crash(DATA[:30])
    assert (t.state, t.offset, t.resume_from()) == (ncp.RECEIVING, 30, 30)
    assert t.chunk(30, DATA[30:]) == (True, "")
    assert t.finish() == (True, "")


def test_restart_after_crash_with_empty_prefix_is_queued_and_wrong_prefix_is_caught():
    t = inc()
    t.restart_after_crash(b"")
    assert t.state == ncp.QUEUED and t.offset == 0
    bad = inc()
    bad.restart_after_crash(b"corrupt")
    bad.chunk(7, DATA[7:])
    assert bad.finish()[0] is False
