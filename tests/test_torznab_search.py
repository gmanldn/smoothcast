import pytest

from torznab_search import MAX_BYTES, PAGE_SIZE, MAX_PAGES, SearchResult, parse_page, search

CAPS = b'<caps><searching><search available="yes" supportedParams="q"/></searching></caps>'
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40


def item(*hashes):
    return '<item><title>untrusted</title><link>https://invalid.example/secret</link>' + ''.join(
        f'<torznab:attr name="infohash" value="{h}"/>' for h in hashes) + '</item>'


def feed(items=(), offset=0, total=None):
    response = '' if total is None else f'<torznab:response offset="{offset}" total="{total}"/>'
    return ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>' + response
            + ''.join(items) + '</channel></rss>').encode()


def test_only_single_consistent_hash_is_observed():
    assert parse_page(feed([item(A.upper(), A), item(B, C), item('bad'), item()]), 0) == ((A,), True)


@pytest.mark.parametrize('raw', [b'', b'<error/>', b'<rss/>', b'\xff', b'x' * (MAX_BYTES + 1),
    b'<!DOCTYPE rss [<!ENTITY x "bad">]><rss><channel/></rss>',
    feed([item(A)] * (PAGE_SIZE + 1)), feed([item(A)], offset=1, total=3),
    feed([item(A)], total=0), feed([], total=1), feed([item(A)], total=100),
    b'<rss><channel/><channel/></rss>'])
def test_bad_feeds_are_refused(raw):
    with pytest.raises(ValueError):
        parse_page(raw, 0)


def test_search_queries_caps_and_pages_preserving_only_approved_hashes():
    calls = []
    def fetch(params, size, cancelled, deadline):
        calls.append(params)
        assert not cancelled() and deadline == 10 and size <= MAX_BYTES
        if params['t'] == 'caps':
            return CAPS
        if params['offset'] == '0':
            return feed([item(A), item(C)] + [item(A)] * 48, total=51)
        return feed([item(B)], offset=50, total=51)
    result = search('Open film', fetch, {A, B}, lambda: False, 10, clock=lambda: 0)
    assert result == SearchResult((A, B), True)
    assert calls == [{'t': 'caps'}, {'t': 'search', 'q': 'Open film', 'limit': '50', 'offset': '0'},
                     {'t': 'search', 'q': 'Open film', 'limit': '50', 'offset': '50'}]


def test_failed_later_page_keeps_verified_observation():
    def fetch(params, *args):
        if params['t'] == 'caps':
            return CAPS
        if params['offset'] == '0':
            return feed([item(A)] * 50, total=100)
        raise OSError('offline')
    assert search('Open film', fetch, {A}, lambda: False, 10, clock=lambda: 0) == SearchResult((A,), False)


def test_page_budget_and_duplicate_suppression():
    offsets = []
    def fetch(params, *args):
        if params['t'] == 'caps':
            return CAPS
        offsets.append(int(params['offset']))
        return feed([item(A)] * 50, offset=offsets[-1], total=1000)
    assert search('Open film', fetch, {A}, lambda: False, 10, clock=lambda: 0) == SearchResult((A,), False)
    assert offsets == list(range(0, MAX_PAGES * PAGE_SIZE, PAGE_SIZE))


def test_cancelled_after_fetch_does_not_publish():
    state = [False]
    def fetch(params, *args):
        if params['t'] == 'caps':
            return CAPS
        state[0] = True
        return feed([item(A)])
    assert search('Open film', fetch, {A}, lambda: state[0], 10, clock=lambda: 0) == SearchResult((), False)


def test_empty_and_unsupported_are_distinct():
    def empty(params, *args):
        return CAPS if params['t'] == 'caps' else feed()
    assert search('Open film', empty, {A}, lambda: False, 10, clock=lambda: 0) == SearchResult((), True)
    assert search('Open film', lambda *_: b'<caps><searching/></caps>', {A}, lambda: False, 10,
                  clock=lambda: 0) == SearchResult((), False)


def test_late_page_cannot_publish_new_observations():
    now = [0]
    def fetch(params, *args):
        if params['t'] == 'caps':
            return CAPS
        if params['offset'] == '0':
            return feed([item(A)] * 50, total=51)
        now[0] = 10
        return feed([item(B)], offset=50, total=51)
    assert search('Open film', fetch, {A, B}, lambda: False, 10,
                  clock=lambda: now[0]) == SearchResult((A,), False)
