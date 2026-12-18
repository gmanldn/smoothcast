"""Durable public magnet catalogue storage, using no network."""
import base64

from magnet_catalogue import Catalogue, identity


def test_identity_deduplicates_v1_encodings():
    raw = bytes(range(20))
    assert identity(raw.hex().upper()) == identity(base64.b32encode(raw).decode()) == raw
    assert identity("magnet:?xt=urn:btih:" + raw.hex()) is None
    assert identity("a" * 64) is None


def test_catalogue_restart_and_clock_regression(tmp_path):
    path = tmp_path / "catalogue" / "magnets.sqlite"
    now = [100]
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    db = Catalogue(path, clock=lambda: now[0])
    assert db.observe("archive", [row]) == 1
    now[0] = 200
    assert db.observe("archive", [{**row, "title": "Updated title"}]) == 1
    now[0] = 150
    assert db.observe("archive", [row]) == 1
    assert Catalogue(path).lookup(row["id"]) == [
        {"provider": "archive", "title": "Updated title", "size": 42,
         "license": row["license"], "first_seen": 100, "last_seen": 200}]


def test_catalogue_rejects_unreviewed_or_unlicensed_rows(tmp_path):
    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite")
    row = {"id": "ab" * 20, "title": "Open film", "size": 42,
           "license": "https://creativecommons.org/licenses/by/3.0/"}
    assert db.observe("unknown", [row]) == 0
    assert db.observe("archive", [{**row, "license": "unknown"},
                                  {**row, "id": "magnet:?tr=secret"},
                                  {**row, "size": True}]) == 0
    assert db.lookup(row["id"]) == []
