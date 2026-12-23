"""Byte-range parsers accept ASCII digits only (RFC 9110 DIGIT), never Unicode digits (#215)."""
import pytest

import portal_media
import server

ARABIC = "bytes=١-٢"
FULLWIDTH = "bytes=０-１"


@pytest.mark.parametrize("header", [ARABIC, FULLWIDTH, "bytes=-٣"])
def test_server_rejects_non_ascii_digits_as_unsatisfiable(header):
    with pytest.raises(ValueError):
        server.parse_range(header, 100)


@pytest.mark.parametrize("header", [ARABIC, FULLWIDTH, "bytes=-٣"])
def test_portal_media_rejects_non_ascii_digits_with_416(header):
    with pytest.raises(portal_media.MediaError) as caught:
        portal_media.parse_range(header, 100)
    assert caught.value.status == 416


def test_ascii_ranges_still_parse():
    assert server.parse_range("bytes=1-2", 100) == (1, 2)
    assert portal_media.parse_range("bytes=1-2", 100) == (1, 2)
    assert server.parse_range("bytes=-5", 100) == (95, 99)
