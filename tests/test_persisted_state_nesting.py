"""Deeply nested persisted state is treated as invalid JSON, never an exception (#6590)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import loudness  # noqa: E402
import share_ledger as sl  # noqa: E402

DEEP = ["[" * 30_000, '{"a":' * 20_000, "[" * 100_000]
ANALYSIS = loudness.Analysis(**{name: 0.0 for name in loudness.Analysis.__dataclass_fields__})


@pytest.mark.parametrize("text", DEEP)
def test_loudness_cache_read_treats_deep_nesting_as_a_miss(tmp_path, text):
    path = tmp_path / "cache.json"
    path.write_text(text)
    assert loudness._cache_read(path, "k") is None


@pytest.mark.parametrize("text", DEEP)
def test_loudness_cache_write_replaces_a_deeply_nested_file(tmp_path, text):
    path = tmp_path / "cache.json"
    path.write_text(text)
    loudness._cache_write(path, "k", ANALYSIS)
    assert loudness._cache_read(path, "k") == ANALYSIS


@pytest.mark.parametrize("text", DEEP)
def test_share_ledger_quarantines_a_deeply_nested_file(tmp_path, text):
    (tmp_path / sl.FILE_NAME).write_text(text)
    ledger = sl.ShareLedger(tmp_path)
    assert (tmp_path / (sl.FILE_NAME + ".bad")).read_text() == text
    assert ledger._entries == {}


def test_valid_files_still_load(tmp_path):
    path = tmp_path / "cache.json"
    loudness._cache_write(path, "k", ANALYSIS)
    assert json.loads(path.read_text())["version"] == 1
    assert loudness._cache_read(path, "k") == ANALYSIS
