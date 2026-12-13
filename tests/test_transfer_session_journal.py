import itertools
import json

import pytest

from src import transfer_session as T
from src.transfer_journal import TransferJournal

PEERS = [{"id": "a", "online": True, "load": 0.5}]
SHA = "a" * 64


def session(path, clock=lambda: 1000.0):
    n = itertools.count(1)
    return T.Transfers(clock, rng=lambda: f"{next(n):032x}", journal=TransferJournal(path))


def body(**kw):
    d = {"intent": "queue", "client_op_id": "op1", "name": "a.mkv", "size": 100,
         "media_type": "video/x-matroska"}
    d.update(kw)
    return d


def test_resume_after_a_crash_continues_at_the_committed_offset(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    _, v = s.create("o", body(), PEERS)
    tid = v["id"]
    assert s.put_chunk("o", tid, 0, 60)[0] == 200
    s.mark_durable(tid, 40)
    # crash: a new process builds a fresh session over the same journal
    again = session(path)
    st, view = again.resume("o", tid)
    assert st == 200 and view["durable_bytes"] == 40 and view["received_bytes"] == 40
    assert view["state"] == "transferring"
    assert again.put_chunk("o", tid, 40, 60)[0] == 200
    # the same client op id still maps to the same transfer
    assert again.create("o", body(), PEERS)[1]["id"] == tid


def test_bytes_received_but_never_confirmed_durable_are_not_restored(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    _, v = s.create("o", body(), PEERS)
    s.put_chunk("o", v["id"], 0, 70)
    again = session(path)
    st, view = again.resume("o", v["id"])
    assert view["durable_bytes"] == 0 and view["state"] == "negotiating"


def test_durable_offset_is_not_acknowledged_without_an_active_journal_row(tmp_path):
    s = session(tmp_path / "j.db")
    _, view = s.create("o", body(size=10), PEERS)
    tid = view["id"]
    assert s.put_chunk("o", tid, 0, 10)[0] == 200
    s.journal.forget(tid)

    assert s.mark_durable(tid, 10) is False
    assert s.get("o", tid)[1]["durable_bytes"] == 0


def test_finalise_waits_for_journal_completion_before_reporting_ready(tmp_path, monkeypatch):
    s = session(tmp_path / "j.db")
    _, view = s.create("o", body(size=10), PEERS)
    tid = view["id"]
    assert s.put_chunk("o", tid, 0, 10)[0] == 200
    assert s.mark_durable(tid, 10)
    complete = s.journal.complete
    monkeypatch.setattr(s.journal, "complete", lambda *_args: False)

    status, pending = s.finalise("o", tid)
    assert status == 503 and pending["error"] == "journal_unavailable"
    status, pending = s.get("o", tid)
    assert status == 200
    assert pending["state"] == "buffering" and pending["durable_bytes"] == 10
    assert s.journal.restore()[tid]["done"] is False

    monkeypatch.setattr(s.journal, "complete", complete)
    status, ready = s.finalise("o", tid)
    assert status == 200 and ready["state"] == "ready"
    assert s.journal.restore()[tid]["done"] is True


def test_finished_and_cancelled_transfers_are_not_restored(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    _, a = s.create("o", body(client_op_id="a1"), PEERS)
    _, b = s.create("o", body(client_op_id="b1"), PEERS)
    s.put_chunk("o", a["id"], 0, 100)
    s.mark_durable(a["id"], 100)
    assert s.finalise("o", a["id"])[0] == 200
    assert s.cancel("o", b["id"])[0] == 204
    again = session(path)
    assert again.s == {}


def test_a_digest_mismatch_after_restart_still_fails_the_transfer(tmp_path):
    path = tmp_path / "j.db"
    s = session(path)
    _, v = s.create("o", body(size=10, digest=SHA), PEERS)
    s.put_chunk("o", v["id"], 0, 10)
    s.mark_durable(v["id"], 10)
    again = session(path)
    again.resume("o", v["id"])
    again.put_chunk("o", v["id"], 10, 1) if False else None
    again.s[v["id"]]["state"] = "buffering"
    again.s[v["id"]]["received_bytes"] = 10
    assert again.finalise("o", v["id"], "b" * 64)[0] == 422


@pytest.mark.parametrize("meta", ["null", "[]", "1", '"x"', "true", '[[1,[2,{"a":null}]]]', "{}", '{"id":"t1"}', '{"id":"t1","fp":5,"owner":"o","op":"x","durable_bytes":0}', '{"id":"t1","fp":["a"]}'])
def test_unusable_meta_is_dropped_not_fatal(tmp_path, meta):
    j = TransferJournal(tmp_path / "j.db")
    j.begin("t1", owner="o", size=10, digest=None, meta=meta)
    s = T.Transfers(lambda: 1000.0, journal=j)
    assert s.s == {} and "t1" not in j.restore()



def _good_meta(tmp_path):
    n = itertools.count(1)
    j = TransferJournal(tmp_path / "src.db")
    s = T.Transfers(lambda: 1000.0, rng=lambda: f"{next(n):032x}", journal=j)
    _, v = s.create("o", {"intent": "queue", "client_op_id": "op1", "name": "a.mkv", "size": 100,
                          "media_type": "video/x-matroska"}, [{"id": "a", "online": True, "load": 0.5}])
    return v["id"], j.restore()[v["id"]]["meta"]


@pytest.mark.parametrize("field", ["fp", "owner", "op", "size"])
def test_meta_missing_one_required_field_is_dropped(tmp_path, field):
    tid, meta = _good_meta(tmp_path)
    x = json.loads(meta)
    del x[field]
    j = TransferJournal(tmp_path / "j.db")
    j.begin(tid, owner="o", size=100, digest=None, meta=json.dumps(x))
    assert T.Transfers(lambda: 1000.0, journal=j).s == {} and j.restore() == {}


def test_meta_naming_another_transfer_is_dropped_and_a_good_row_survives(tmp_path):
    tid, meta = _good_meta(tmp_path)
    j = TransferJournal(tmp_path / "j.db")
    j.begin("other", owner="o", size=100, digest=None, meta=meta)   # meta says tid, row says other
    j.begin(tid, owner="o", size=100, digest=None, meta=meta)
    s = T.Transfers(lambda: 1000.0, journal=j)
    assert list(s.s) == [tid] and list(j.restore()) == [tid]
