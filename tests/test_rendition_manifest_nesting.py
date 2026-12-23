"""A deeply nested but size-capped rendition manifest reads as empty, not RecursionError."""
import pytest

from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2
DEEP = ["[" * 30_000, '{"a":' * 12_000, '{"version":1,"entries":' + "[" * 30_000]


@pytest.mark.parametrize("text", DEEP)
def test_deeply_nested_manifest_is_discarded(tmp_path, text):
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    (root / "renditions.json").write_text(text)
    assert len(text) <= 64 * 1024
    cache = RenditionCache(root, budget=LIMIT, job_bytes=LIMIT)
    try:
        assert cache._entries == {}
    finally:
        cache.close()
