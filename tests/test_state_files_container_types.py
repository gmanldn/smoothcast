"""A wrongly-typed container in an app-written state file degrades, never raises (#2143)."""
import json

import pytest

import loudness
import share_ledger

HUGE = 10 ** 400
KEY = "k"
FIELDS = {"integrated_lufs": -14.0, "true_peak_db": -1.0, "loudness_range_lu": 6.0, "threshold_db": -24.0}


@pytest.mark.parametrize("entries", [[], [1], 5, "x", None, [{"k": FIELDS}]])
def test_loudness_cache_with_a_wrongly_typed_entries_container_is_a_miss(tmp_path, entries):
    path = tmp_path / "music-autogain.json"
    path.write_text(json.dumps({"version": 1, "entries": entries}))
    assert loudness._cache_read(path, KEY) is None


def test_loudness_cache_with_a_huge_number_is_a_miss(tmp_path):
    path = tmp_path / "music-autogain.json"
    path.write_text(json.dumps({"version": 1, "entries": {KEY: {**FIELDS, "integrated_lufs": HUGE}}}))
    assert loudness._cache_read(path, KEY) is None


def test_loudness_cache_good_entry_still_reads(tmp_path):
    path = tmp_path / "music-autogain.json"
    path.write_text(json.dumps({"version": 1, "entries": {KEY: FIELDS}}))
    assert loudness._cache_read(path, KEY) == loudness.Analysis(**FIELDS)


@pytest.mark.parametrize("entries", [5, 2.5, True, {"a": 1}])
def test_share_ledger_with_a_wrongly_typed_entries_container_starts_empty(tmp_path, entries):
    (tmp_path / share_ledger.FILE_NAME).write_text(
        json.dumps({"version": share_ledger.VERSION, "entries": entries, "wants": {}}))
    ledger = share_ledger.ShareLedger(tmp_path)
    assert ledger._entries == {}
