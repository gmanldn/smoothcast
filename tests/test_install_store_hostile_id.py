"""A corrupt stored install id is replaced, not kept forever (#5282)."""
import sqlite3

import pytest

import developer_command_telemetry as telemetry
import install_store

BAD = ["x" * 129, "   ", " pad ", "a\x00b", "é" * 200, b"\xff\xfe", "line\nbreak"]


@pytest.mark.parametrize("bad", BAD, ids=range(len(BAD)))
def test_initialize_replaces_an_unusable_stored_install_id(tmp_path, bad):
    db = tmp_path / "install.db"
    install_store.initialize(db, record_start=False)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE metadata SET value=? WHERE key='install_id'", (bad,))
    (tmp_path / "developer-telemetry.enabled").write_text("1")
    facts = install_store.initialize(db, record_start=False)
    assert isinstance(facts["install_id"], str) and 1 <= len(facts["install_id"]) <= 128
    assert facts["install_id"] != bad
    assert install_store.metadata(db)["install_id"] == facts["install_id"]
    assert telemetry.install_correlation(db) is not None


def test_usable_stored_install_id_is_preserved(tmp_path):
    db = tmp_path / "install.db"
    first = install_store.initialize(db, record_start=False)
    again = install_store.initialize(db, record_start=False)
    assert first["install_id"] == again["install_id"]
