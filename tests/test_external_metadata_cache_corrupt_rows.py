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
