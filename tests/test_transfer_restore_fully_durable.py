"""A crash after every byte is durable but before finalise must still be finishable (#5763)."""
import itertools

from src import transfer_session as T
from src.transfer_journal import TransferJournal

PEERS = [{"id": "a", "online": True, "load": 0.5}]


def session(path):
    n = itertools.count(1)
    return T.Transfers(lambda: 1000.0, rng=lambda: f"{next(n):032x}", journal=TransferJournal(path))


def _fully_durable_then_crash(path):
    s = session(path)
    _, v = s.create("o", {"intent": "queue", "client_op_id": "op1", "name": "a.mkv", "size": 100,
                          "media_type": "video/x-matroska"}, PEERS)
    tid = v["id"]
    assert s.put_chunk("o", tid, 0, 100)[0] == 200
    s.mark_durable(tid, 100)
    return session(path), tid          # the process died before finalise; a new one restores


def test_restored_fully_durable_transfer_can_be_finalised(tmp_path):
    again, tid = _fully_durable_then_crash(tmp_path / "j.db")
    st, view = again.resume("o", tid)
    assert st == 200 and view["durable_bytes"] == 100
    st, view = again.finalise("o", tid)
    assert st == 200 and view["state"] == "ready"


def test_restored_fully_durable_transfer_does_not_accept_more_data(tmp_path):
    again, tid = _fully_durable_then_crash(tmp_path / "j.db")
    assert again.put_chunk("o", tid, 100, 1)[0] in (409, 416)
