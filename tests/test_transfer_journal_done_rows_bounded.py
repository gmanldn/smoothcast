"""Finished transfers must not accumulate in the durable journal forever (#5763)."""
import itertools

from src import transfer_session as T
from src.transfer_journal import TransferJournal

PEERS = [{"id": "a", "online": True, "load": 0.5}]


def session(path):
    n = itertools.count(1)
    return T.Transfers(lambda: 1000.0, rng=lambda: f"{next(n):032x}", journal=TransferJournal(path))


def _finish(s, op, size=10):
    o = f"owner-{op}"  # one owner per op: a ready transfer still counts against the per-owner cap
    _, v = s.create(o, {"intent": "queue", "client_op_id": op, "name": "a.mkv", "size": size,
                          "media_type": "video/x-matroska"}, PEERS)
    s.put_chunk(o, v["id"], 0, size)
    s.mark_durable(v["id"], size)
    assert s.finalise(o, v["id"])[0] == 200
    return v["id"]


def test_a_completed_transfer_leaves_no_journal_row(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    for i in range(20):
        tid = _finish(s, f"op{i}")
        assert s.advance(tid, "playing") and s.advance(tid, "completed")
    assert TransferJournal(path).restore() == {}


def test_start_up_clears_rows_finished_before_a_crash(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    for i in range(5):
        _finish(s, f"op{i}")          # ready (done=1) but the process died before "completed"
    assert len(TransferJournal(path).restore()) == 5
    session(path)                     # restart
    assert TransferJournal(path).restore() == {}
