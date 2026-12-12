"""A deeply nested preset book file reads as an empty book, never RecursionError (#6225)."""
import pytest

import dialogue_presets as dp

DEEP = ["[" * 30_000, '{"user":' * 20_000, '{"user":{"a":' + "[" * 30_000]


@pytest.mark.parametrize("text", DEEP)
def test_deeply_nested_book_file_is_an_empty_book(tmp_path, text):
    path = tmp_path / "book.json"
    path.write_text(text, encoding="utf-8")
    assert dp.load_book(path) == dp.empty_book()
