"""A corrupt still-index metadata file never breaks scrub lookups."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import still_index as si  # noqa: E402

JPEG = b"\xff\xd8abcd\xff\xd9"
KEY = "b" * 16


def store_with_still(tmp_path):
    store = si.StillStore(tmp_path)
    assert store.put(KEY, 10.0, JPEG)
    return store, store._dir(KEY) / "index.json"


@pytest.mark.parametrize("text", ["[" * 30_000, '{"a":' * 20_000, "{", ""])
def test_unreadable_meta_is_empty_and_lookup_uses_the_default_step(tmp_path, text):
    store, meta = store_with_still(tmp_path)
    meta.write_text(text)
    assert store.meta(KEY) == {}
    assert store.lookup(KEY, 12.0) == (10.0, JPEG)


@pytest.mark.parametrize("step", ['"x"', "null", "[1]", "true", "-1", "0", "1e999", "NaN"])
def test_a_wrong_typed_or_unusable_step_falls_back_to_the_default(tmp_path, step):
    store, meta = store_with_still(tmp_path)
    meta.write_text('{"step": %s}' % step)
    assert store.lookup(KEY, 12.0) == (10.0, JPEG)
    assert store.lookup(KEY, 10.0 + si.STEP_SECONDS + 1) is None


def test_a_stored_step_still_sets_the_tolerance(tmp_path):
    store, meta = store_with_still(tmp_path)
    meta.write_text('{"step": 1.5}')
    assert store.lookup(KEY, 11.0) == (10.0, JPEG)
    assert store.lookup(KEY, 12.0) is None
