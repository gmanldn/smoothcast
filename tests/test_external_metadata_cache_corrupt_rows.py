"""A corrupt stored metadata row is a cache miss, never an exception (#5158)."""
from __future__ import annotations

import sqlite3

import pytest

from external_metadata_cache import MetadataCache

NOW = 1_800_000_000.0
QUERY = ("film", "Heat", 1995, 0)
RECORD = {"kind": "film", "title": "Heat", "year": 1995, "provider": "Apple",
          "provider_id": 5, "confidence": 0.99, "match_basis": "exact_title_year_unique",
          "description": "A heist.", "genres": ["Drama"]}


@pytest.mark.parametrize("raw", ["{not json", "[" * 100000, b"\xff\xfe", "9" * 5000],
                         ids=["junk", "deep", "blob", "bigint"])
def test_corrupt_metadata_row_is_a_miss(tmp_path, raw):
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    assert cache.put(QUERY, RECORD)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (raw,))
    reopened = MetadataCache(path, clock=lambda: NOW)
    assert reopened.get_identity("apple:movie:5") is None
    assert reopened.get(QUERY) is None
    assert reopened.search("heat") == []


def test_valid_payload_under_wrong_identity_is_a_miss_and_can_be_repaired(tmp_path):
    path = tmp_path / "external.sqlite3"
    cache = MetadataCache(path, clock=lambda: NOW)
    other = ("film", "Other Film", 1995, 0)
    assert cache.put(QUERY, RECORD)
    assert cache.put(other, dict(RECORD, title="Other Film", provider_id=6))
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE external_metadata_v2 SET metadata=(SELECT metadata FROM external_metadata_v2 "
            "WHERE identity_id=?) WHERE identity_id=?", ("apple:movie:6", "apple:movie:5"))
    reopened = MetadataCache(path, clock=lambda: NOW)
    assert reopened.get(QUERY) is None
    assert reopened.get_identity("apple:movie:5") is None
    assert reopened.search("heat") == []
    assert reopened.get(other)["identity_id"] == "apple:movie:6"
    assert reopened.put(QUERY, RECORD)
    repaired = MetadataCache(path, clock=lambda: NOW)
    assert repaired.get(QUERY)["identity_id"] == "apple:movie:5"
    assert repaired.get_identity("apple:movie:5")["title"] == "Heat"
    assert repaired.search("heat")[0]["identity_id"] == "apple:movie:5"
    assert repaired.get(other)["identity_id"] == "apple:movie:6"
