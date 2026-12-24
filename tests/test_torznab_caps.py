import pytest

from torznab_caps import MAX_BYTES, parse


def test_capabilities_are_explicit_and_independent():
    caps = parse(b'<caps><searching><search available="yes" supportedParams="q"/>'
                 b'<tv-search available="yes" supportedParams="q, season, ep, unknown"/>'
                 b'<movie-search available="no" supportedParams="q"/>'
                 b'<book-search available="yes"/></searching></caps>')
    assert caps.supports("search", "q")
    assert caps.supports("tv-search", "q", "season", "ep")
    assert not caps.supports("search", "season")
    assert not caps.supports("tv-search", "unknown")
    assert not caps.supports("movie-search")
    assert not caps.supports("book-search", "q")
    assert not caps.supports("audio-search")


@pytest.mark.parametrize("raw", [
    b'', b' ' * (MAX_BYTES + 1), b'\xff', b'<caps>', b'<error code="100"/>',
    b'<caps/>', b'<caps><searching/><searching/></caps>',
    b'<caps><searching><search/><search/></searching></caps>',
    b'<!DOCTYPE caps [<!ENTITY x "bad">]><caps><searching/></caps>',
    '<caps><searching/></caps>'.encode('utf-16'),
    b'<caps><searching/>' + b'<x/>' * 2048 + b'</caps>',
])
def test_invalid_or_unsafe_capabilities_fail_closed(raw):
    with pytest.raises(ValueError):
        parse(raw)
