"""A deeply nested state file is corrupt, set aside, and never crashes the reader (#5254)."""
import pytest

import guest_passes
import store

DEEP_LIST = b"[" * 100_000
DEEP_OBJECT = b'{"a":' * 100_000


@pytest.mark.parametrize("body", [DEEP_LIST, DEEP_OBJECT])
def test_store_read_sets_a_deeply_nested_file_aside_and_returns_the_default(tmp_path, body):
    path = tmp_path / "state.json"
    path.write_bytes(body)
    assert store.Store(path).read({"fallback": 1}) == {"fallback": 1}
    assert not path.exists()
    assert (tmp_path / "state.json.corrupt").read_bytes() == body


def test_store_update_survives_a_deeply_nested_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(DEEP_OBJECT)
    assert store.Store(path).update(lambda data: data.update(ok=True)) is True
    assert store.Store(path).read() == {"ok": True}
    assert (tmp_path / "state.json.corrupt").exists()


def test_guest_passes_start_empty_on_a_deeply_nested_file(tmp_path):
    path = tmp_path / "passes.json"
    path.write_bytes(DEEP_OBJECT)
    assert guest_passes.Passes(path).items == {}
