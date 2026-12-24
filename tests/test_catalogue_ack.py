"""A durable batch receipt requires every submitted observation to be accepted."""
import sqlite3

import pytest

import magnet_catalogue as mc


@pytest.mark.parametrize("count", [0, 1, 2, 3, True, None, -1, 2.0])
def test_ack_requires_exact_positive_integer_batch_count(monkeypatch, tmp_path, count):
    batch = ({"id": "a" * 40}, {"id": "b" * 40})
    calls = []

    def observe(self, provider, rows):
        calls.append((provider, tuple(rows)))
        return count

    monkeypatch.setattr(mc.Catalogue, "observe", observe)
    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    writer = mc.Catalogue(tmp_path / "catalogue.sqlite", timeout=0.15)
    expected = type(count) is int and count == len(batch)
    assert mc._write_with_retry(writer, "archive", batch, None) is expected
    assert mc.commit_observations("archive", batch) is expected
    assert calls == [("archive", batch)] * 2


def test_empty_batch_is_not_an_acknowledged_write(monkeypatch, tmp_path):
    monkeypatch.setattr(mc.Catalogue, "observe", lambda *args: 0)
    writer = mc.Catalogue(tmp_path / "catalogue.sqlite", timeout=0.15)
    assert not mc._write_with_retry(writer, "archive", (), None)
    assert not mc.commit_observations("archive", ())


def test_retry_requires_complete_receipt_after_lock_contention():
    calls, waits = [], []
    batch = ({"id": "a" * 40}, {"id": "b" * 40})

    class Scope:
        cancelled = False

        def wait(self, delay):
            waits.append(delay)
            return False

    class Writer:
        def observe(self, provider, rows):
            calls.append((provider, rows))
            if len(calls) == 1:
                error = sqlite3.OperationalError("locked")
                error.sqlite_errorcode = getattr(sqlite3, "SQLITE_BUSY", 5)
                raise error
            return 1

    assert not mc._write_with_retry(Writer(), "archive", batch, Scope())
    assert calls == [("archive", batch)] * 2 and waits == [0.05]
