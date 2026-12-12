"""A cleanup failure must not turn a finished or failed backup into an exception (#5766)."""
import sqlite3
from pathlib import Path

from src.sqlite_backup import backup_database, list_backups


def _make(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE t(x)")
    db.execute("INSERT INTO t VALUES(1)")
    db.commit()
    db.close()


def _unlink_refused(monkeypatch, names):
    real = Path.unlink

    def unlink(self, *a, **k):
        if any(n in self.name for n in names):
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unlink)


def test_a_retention_prune_that_cannot_delete_keeps_the_new_backup(tmp_path, monkeypatch):
    src = tmp_path / "a.db"
    _make(src)
    old = backup_database(src, tmp_path / "bak", keep=1, wall=lambda: 1.0)
    _unlink_refused(monkeypatch, [old.name])
    new = backup_database(src, tmp_path / "bak", keep=1, wall=lambda: 2.0)
    assert new is not None and new.exists()
    assert new in list_backups(src, tmp_path / "bak")


def test_a_failed_backup_whose_partial_cannot_be_removed_still_reports_failure(tmp_path, monkeypatch):
    src = tmp_path / "a.db"
    _make(src)
    src.write_bytes(b"not a database" * 100)
    _unlink_refused(monkeypatch, [".partial"])
    assert backup_database(src, tmp_path / "bak", wall=lambda: 1.0) is None
