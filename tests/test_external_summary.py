"""Catalogue descriptions stay readable: no space between every letter."""
import external_identify


def test_summary_keeps_words_whole_and_drops_markup_links_and_controls():
    text = "<p>Hello <b>there</b>\x07friend https://example.invalid/x now</p>"
    assert external_identify._summary(text) == "Hello there friend now"
