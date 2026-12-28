"""A database that cannot be set up must not leave its connection open (fd and WAL handle leak)."""
from __future__ import annotations

import sqlite3

import pytest

import command_journal
import library_index
import library_index_v2
import sqlite_busy
import transfer_journal


class _Spy(sqlite3.Connection):
    opened: list = []

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.closed = False
        _Spy.opened.append(self)

    def close(self):
        self.closed = True
        super().close()


@pytest.fixture
def spy(monkeypatch):
    _Spy.opened = []
    real = sqlite_busy.connect_bounded

    def connect(database, budget="background", **kwargs):
        return real(database, budget, factory=_Spy, **kwargs)

    monkeypatch.setattr(sqlite_busy, "connect_bounded", connect)
    monkeypatch.setattr(command_journal, "connect_bounded", connect)
    return _Spy.opened


def _garbage(tmp_path):
    path = tmp_path / "bad.db"
    path.write_bytes(b"this is not a sqlite database " * 64)
    return path


OPENERS = {
    "library_index._db_open": lambda p: library_index._db_open(p),
    "library_index_v2._open": lambda p: library_index_v2._open(p),
    "CommandJournal": lambda p: command_journal.CommandJournal(str(p)),
    "TransferJournal": lambda p: transfer_journal.TransferJournal(p),
}


@pytest.mark.parametrize("name", sorted(OPENERS))
def test_failed_setup_closes_the_connection(name, tmp_path, spy):
    with pytest.raises(sqlite3.DatabaseError):
        OPENERS[name](_garbage(tmp_path))
    assert spy, "the opener never reached the database"
    assert all(c.closed for c in spy), f"{name} left a connection open"
