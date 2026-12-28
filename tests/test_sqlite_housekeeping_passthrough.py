"""Housekeeping honours its interval, retention, clock and busy knobs end to end (#5766)."""
import sqlite3

import sqlite_housekeeping as hk
from sqlite_backup import list_backups


def _db(path):
    c = sqlite3.connect(path)
    c.execute("create table t(x)")
    c.execute("insert into t values (1)")
    c.commit()
    c.close()
    return path


def _busy_from(call_number):
    """A busy() that reports False until its Nth call, then True for good."""
    calls = []

    def busy():
        calls.append(1)
        return len(calls) >= call_number
    return busy


def test_backup_is_due_exactly_at_the_interval_judged_from_the_newest_backup(tmp_path):
    db, bak = _db(tmp_path / "a.db"), tmp_path / "bak"
    for now in (1000.0, 5000.0):
        assert hk.housekeep(db, bak, wall=lambda now=now: now, interval=100.0, keep=5)["backup"]
    assert len(list_backups(db, bak)) == 2
    assert "backup" not in hk.housekeep(db, bak, wall=lambda: 5099.0, interval=100.0, keep=5)
    assert hk.housekeep(db, bak, wall=lambda: 5100.0, interval=100.0, keep=5)["backup"]


def test_keep_limits_retained_backups(tmp_path):
    db, bak = _db(tmp_path / "a.db"), tmp_path / "bak"
    for now in (1000.0, 5000.0, 9000.0):
        hk.housekeep(db, bak, wall=lambda now=now: now, interval=100.0, keep=1)
    assert len(list_backups(db, bak)) == 1


def test_busy_is_checked_again_before_maintenance_and_before_the_backup(tmp_path):
    db = _db(tmp_path / "a.db")
    during_maintenance = hk.housekeep(db, tmp_path / "m", busy=_busy_from(2), wall=lambda: 1000.0)
    assert during_maintenance["maintenance"]["deferred"] is True
    assert during_maintenance["backup"] is None
    before_backup = hk.housekeep(db, tmp_path / "b", busy=_busy_from(3), wall=lambda: 1000.0)
    assert before_backup["maintenance"]["deferred"] is False
    assert before_backup["backup"] is None
    assert list_backups(db, tmp_path / "b") == []


def test_many_passes_interval_keep_clock_and_busy_to_each_database(tmp_path):
    db = _db(tmp_path / "a.db")
    bak = db.parent / hk.BACKUP_DIR_NAME
    for now in (1000.0, 5000.0, 9000.0):
        out = hk.housekeep_many([db], wall=lambda now=now: now, interval=100.0, keep=1)
        assert out[str(db)]["backup"] is not None
    assert len(list_backups(db, bak)) == 1
    assert hk._newest_stamp(db, bak) == 9000.0
    # busy turns true on the second check, inside housekeep itself
    assert hk.housekeep_many([db], busy=_busy_from(2), wall=lambda: 20000.0,
                             interval=100.0) == {str(db): {"deferred": True}}


def test_an_unparseable_backup_name_is_skipped_not_treated_as_no_backup(tmp_path):
    """list_backups is a glob, so a stray name sorting last can reach _newest_stamp."""
    db, bak = _db(tmp_path / "a.db"), tmp_path / "bak"
    assert hk.housekeep(db, bak, wall=lambda: 1000.0, interval=100.0, keep=5)["backup"]
    stray = bak / f"{db.name}.zzz{list_backups(db, bak)[0].suffix}"
    stray.write_bytes(b"")
    assert list_backups(db, bak)[-1] == stray
    assert hk._newest_stamp(db, bak) == 1000.0
    assert "backup" not in hk.housekeep(db, bak, wall=lambda: 1050.0, interval=100.0, keep=5)


def test_a_missing_database_is_deferred_and_creates_nothing(tmp_path):
    bak = tmp_path / "bak"
    assert hk.housekeep(tmp_path / "absent.db", bak, wall=lambda: 1000.0) == {"deferred": True}
    assert not bak.exists() and not (tmp_path / "absent.db").exists()


def test_one_failing_database_reports_its_error_name_and_never_blocks_the_rest(tmp_path, monkeypatch):
    first, second = _db(tmp_path / "a.db"), _db(tmp_path / "b.db")
    real = hk.housekeep

    def flaky(db, *args, **kwargs):
        if db.name == "a.db":
            raise RuntimeError("boom")
        return real(db, *args, **kwargs)

    monkeypatch.setattr(hk, "housekeep", flaky)
    out = hk.housekeep_many([first, second], wall=lambda: 1000.0)
    assert out[str(first)] == {"error": "RuntimeError"}
    assert out[str(second)]["backup"] is not None
