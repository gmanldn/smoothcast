"""Granite 1: coherent acquisition progress under delayed reports."""
import pytest

from mesh_acquisition_assignment import AssignmentLedger, LedgerError, source_key

JOB = "job-progress"


def started(total):
    ledger = AssignmentLedger(lease_seconds=60)
    ledger.create(JOB, source_key("youtube", "synthetic"), 0)
    node, generation = ledger.assign(JOB, "worker", 0)
    ledger.report(JOB, node, generation, "downloading", 1, received=80, total=total)
    return ledger, node, generation


@pytest.mark.parametrize("initial_total", [0, 100])
@pytest.mark.parametrize("revised_total,expected", [(40, 0), (79, 0), (80, 80), (81, 81)])
def test_late_report_cannot_contradict_accepted_bytes(initial_total, revised_total, expected):
    ledger, node, generation = started(initial_total)
    ledger.report(JOB, node, generation, "metadata", 2, received=20, total=revised_total)
    view = ledger.public_view(2)[0]
    assert (view["stage"], view["received"], view["total"]) == ("downloading", 80, expected)
    saved = ledger.snapshot()["jobs"][0]
    assert (saved["received"], saved["total"]) == (80, expected)
    assert ledger.tick(61) == []  # contradictory size does not invalidate the heartbeat
    ledger.report(JOB, node, generation, "verifying", 62, received=90, total=90)
    recovered = ledger.public_view(62)[0]
    assert (recovered["stage"], recovered["received"], recovered["total"]) == ("verifying", 90, 90)


def test_unknown_total_stays_unknown_and_superseded_generation_cannot_change_progress():
    ledger, node, generation = started(100)
    ledger.report(JOB, node, generation, "downloading", 2, received=85, total=0)
    assert (ledger.public_view(2)[0]["received"], ledger.public_view(2)[0]["total"]) == (85, 0)
    assert ledger.tick(63) == [JOB]
    ledger.resolve_ambiguous(JOB, executor_confirmed_stopped=True)
    new_node, new_generation = ledger.assign(JOB, "replacement", 64)
    ledger.report(JOB, new_node, new_generation, "downloading", 65, received=5, total=10)
    before = ledger.snapshot()
    with pytest.raises(LedgerError, match="stale fence"):
        ledger.report(JOB, node, generation, "downloading", 66, received=90, total=100)
    assert ledger.snapshot() == before
    assert (ledger.public_view(66)[0]["received"], ledger.public_view(66)[0]["total"]) == (5, 10)
