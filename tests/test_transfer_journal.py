import sqlite3

from src.transfer_journal import TransferJournal


def test_committed_offset_survives_a_crash_and_reopen(tmp_path):
    path = tmp_path / "j.db"
    j = TransferJournal(path)
    j.begin("t1", owner="o", size=100, digest="abc")
    j.commit("t1", 40)
    # No close: the process dies here. A new instance must see the commit.
    again = TransferJournal(path)
    assert again.restore() == {"t1": {"owner": "o", "size": 100, "digest": "abc",
                                      "committed": 40, "done": False, "meta": None}}


def test_an_unconfirmed_offset_is_never_restored(tmp_path):
    path = tmp_path / "j.db"
    j = TransferJournal(path)
    j.begin("t1", owner="o", size=100, digest=None)
    j.commit("t1", 40)
    # received 70 but only 40 was ever confirmed durable: nothing records 70
    again = TransferJournal(path)
    assert again.restore()["t1"]["committed"] == 40
    j.commit("t1", 30)  # never goes backwards
    j.commit("t1", 400)  # never past the declared size
    assert TransferJournal(path).restore()["t1"]["committed"] == 100


def test_a_hash_mismatch_refuses_completion_and_keeps_it_unfinished(tmp_path):
    path = tmp_path / "j.db"
    j = TransferJournal(path)
    j.begin("t1", owner="o", size=10, digest="good")
    j.commit("t1", 10)
    assert j.complete("t1", "bad") is False
    assert TransferJournal(path).restore()["t1"]["done"] is False
    assert j.complete("t1", "good") is True
    assert TransferJournal(path).restore()["t1"]["done"] is True


def test_completion_needs_every_byte_committed(tmp_path):
    j = TransferJournal(tmp_path / "j.db")
    j.begin("t1", owner="o", size=10, digest="good")
    j.commit("t1", 9)
    assert j.complete("t1", "good") is False


def test_unknown_transfer_and_forget(tmp_path):
    j = TransferJournal(tmp_path / "j.db")
    j.commit("nope", 5)
    assert j.complete("nope", None) is False
    j.begin("t1", owner="o", size=1, digest=None)
    j.forget("t1")
    assert j.restore() == {}


def test_journal_opens_through_the_shared_bounded_helper(tmp_path, monkeypatch):
    import sqlite_busy
    budgets, raw = [], []
    real, real_raw = sqlite_busy.connect_bounded, sqlite3.connect

    def spy(database, budget="background", **kw):
        budgets.append(budget)
        return real(database, budget, **kw)

    def spy_raw(*a, **kw):
        raw.append(a)
        return real_raw(*a, **kw)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", spy)
    monkeypatch.setattr(sqlite3, "connect", spy_raw)
    TransferJournal(tmp_path / "j.db").begin("t", owner="o", size=1, digest=None)
    assert budgets and set(budgets) == {"background"} and len(raw) == len(budgets)
