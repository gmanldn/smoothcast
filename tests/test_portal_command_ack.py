import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import command_receipt as cr
import portal_command_ack as pa
from command_journal import CommandJournal


def _ack(tmp_path):
    p = str(tmp_path / "j.db")
    return p, CommandJournal(p)


def test_commit_acks_and_duplicate_replays_without_rerun(tmp_path):
    _, j = _ack(tmp_path)
    a = pa.PortalCommandAck(j)
    state, row = a.begin("p", "c", "1", "play", "fp")
    assert state == pa.NEW and row["status"] == cr.EXECUTING
    assert a.begin("p", "c", "1", "play", "fp")[0] == pa.IN_FLIGHT
    assert a.commit("p", "c", "1", "rev 7")
    state, row = a.begin("p", "c", "1", "play", "fp")
    assert (state, row["status"], row["message"]) == (pa.REPLAY, cr.CONFIRMED, "rev 7")
    assert not a.fail("p", "c", "1")  # terminal is final


def test_same_id_different_data_or_participant(tmp_path):
    _, j = _ack(tmp_path)
    a = pa.PortalCommandAck(j)
    a.begin("p", "c", "1", "play", "fp")
    assert a.begin("p", "c", "1", "pause", "other")[0] == pa.CONFLICT
    assert a.begin("q", "c", "1", "pause", "other")[0] == pa.NEW
    assert a.begin("p", "c", "1", "play", "fp")[1]["command_id"] == pa.stable_id("p", "c", "1") != "1"


def test_failure_is_recorded_and_replayed(tmp_path):
    _, j = _ack(tmp_path)
    a = pa.PortalCommandAck(j)
    a.begin(None, "c", "1", "seek", "fp")
    assert a.fail(None, "c", "1", "boom")
    state, row = a.begin(None, "c", "1", "seek", "fp")
    assert state == pa.REPLAY and row["status"] == cr.FAILED


def test_restart_resolves_unacked_as_uncertain_and_keeps_acked(tmp_path):
    p, j = _ack(tmp_path)
    a = pa.PortalCommandAck(j)
    a.begin("p", "c", "done", "play", "f1")
    a.commit("p", "c", "done")
    a.begin("p", "c", "mid", "pause", "f2")   # crash before commit
    j.close()

    j2 = CommandJournal(p)
    a2 = pa.PortalCommandAck(j2)
    assert len(j2.pending()) == 1
    assert a2.recover_uncertain() == [pa.stable_id("p", "c", "mid")]
    assert j2.pending() == []
    state, row = a2.begin("p", "c", "mid", "pause", "f2")
    assert state == pa.REPLAY and row["status"] == cr.UNCERTAIN and "restart" in row["message"]
    assert not a2.commit("p", "c", "mid")  # late ack cannot flip uncertain to confirmed
    assert a2.begin("p", "c", "done", "play", "f1")[1]["status"] == cr.CONFIRMED
    assert a2.recover_uncertain() == []
