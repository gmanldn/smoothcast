"""Develop regressions are attributed to a merge SHA; the quarantine is visible (#2314)."""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import regression_attribution as ra

TODAY = datetime.date(2026, 12, 3)


def _write(tmp_path, entries):
    path = tmp_path / "quarantine.json"
    path.write_text(json.dumps({"entries": entries}))
    return path


def test_quarantine_rows_show_owner_ticket_expiry_and_status(tmp_path):
    path = _write(tmp_path, {
        "t/a.py::live": {"owner": "al", "ticket": 1, "expires": "2026-12-10"},
        "t/b.py::old": {"owner": "bo", "ticket": 2, "expires": "2026-12-01"},
        "t/c.py::noowner": {"owner": " ", "ticket": 3, "expires": "2026-12-10"},
    })
    rows = {r["id"]: r["status"] for r in ra.quarantine_rows(path, TODAY)}
    assert rows == {"t/a.py::live": "live", "t/b.py::old": "expired", "t/c.py::noowner": "invalid"}


def test_corrupt_quarantine_file_lists_nothing(tmp_path):
    path = tmp_path / "quarantine.json"
    path.write_text("{nope")
    assert ra.quarantine_rows(path, TODAY) == []


def test_only_unquarantined_failures_are_new(tmp_path):
    path = _write(tmp_path, {"t/a.py::live": {"owner": "al", "ticket": 1, "expires": "2026-12-10"}})
    assert ra.new_failures(["t/a.py::live", "t/z.py::fresh"], path, TODAY) == ["t/z.py::fresh"]


def test_first_bad_finds_the_merge_that_introduced_the_failure():
    shas = ["s1", "s2", "s3", "s4", "s5"]
    calls = []

    def fails(sha):
        calls.append(sha)
        return shas.index(sha) >= 2

    assert ra.first_bad(shas, fails) == "s3"
    assert len(calls) <= 3  # bisection, not a linear scan


def test_first_bad_is_none_when_the_newest_merge_passes_and_oldest_when_all_fail():
    assert ra.first_bad(["a", "b"], lambda s: False) is None
    assert ra.first_bad(["a", "b"], lambda s: True) == "a"
    assert ra.first_bad([], lambda s: True) is None
