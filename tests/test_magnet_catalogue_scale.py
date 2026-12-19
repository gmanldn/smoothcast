"""Opt-in maximum-size magnet catalogue search regression (#8061).

Skipped unless SMOOTHCAST_SCALE_TESTS=1 so default runs stay fast. No network.
"""
import os
import sqlite3
import time
import tracemalloc
from contextlib import closing

import pytest

from magnet_catalogue import Catalogue

pytestmark = pytest.mark.skipif(
    os.environ.get("SMOOTHCAST_SCALE_TESTS") != "1",
    reason="set SMOOTHCAST_SCALE_TESTS=1 to run scale tests")

ENTRIES = 200_000
BUDGET_SECONDS = 5.0
MEMORY_BUDGET = 32 * 1024 * 1024


def test_search_bounded_on_200000_entry_catalogue(tmp_path):
    cat = Catalogue(tmp_path / "catalogue" / "magnets.sqlite")
    with closing(cat._connect()) as db:
        with db:
            db.executemany(
                "INSERT INTO observations VALUES (?, 'archive', ?, 'l', 1, 1, ?)",
                ((i.to_bytes(20, "big"), ("Open film %d" % i) + (" rareword" if i % 400 == 0 else ""), i) for i in range(ENTRIES)))
        cat._ensure_title_index(db)
    with closing(sqlite3.connect(cat.path)) as db:
        assert db.execute("SELECT count(*) FROM observations").fetchone()[0] == ENTRIES

    tracemalloc.start()
    try:
        for limit in (1, 8, 100):
            started = time.monotonic()
            found = cat.search("rareword", limit=limit)
            assert time.monotonic() - started < BUDGET_SECONDS
            assert len(found) == limit
            assert len({row["id"] for row in found}) == limit
        for bad in (0, 101, -1, True, None):
            assert cat.search("open film", limit=bad) == []
        # A broad term matches every row: the result is capped, or the 250 ms
        # query deadline aborts it (cached_results() treats that as no results).
        started = time.monotonic()
        try:
            assert len(cat.search("film", limit=100)) <= 100
        except sqlite3.OperationalError as exc:
            assert "interrupted" in str(exc)
        assert time.monotonic() - started < BUDGET_SECONDS
        assert cat.search("zzzznomatch") == []
        assert tracemalloc.get_traced_memory()[1] < MEMORY_BUDGET
    finally:
        tracemalloc.stop()
