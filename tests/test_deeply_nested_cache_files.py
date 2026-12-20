"""Deeply nested JSON in a stored cache file is a miss, never a RecursionError."""
from __future__ import annotations

import media_index

DEEP = "[" * 200_000


def test_media_index_get_treats_deeply_nested_file_as_a_miss(tmp_path):
    store = media_index.MediaIndexStore(tmp_path)
    store._file("abc123").write_text(DEEP, encoding="utf-8")
    assert store.get("abc123") is None


def test_media_index_sidecar_treats_deeply_nested_file_as_empty(tmp_path):
    store = media_index.MediaIndexStore(tmp_path)
    store._facts_file("abc123").write_text(DEEP, encoding="utf-8")
    assert store._read_sidecar("abc123") == {}
