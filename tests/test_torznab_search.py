import pytest

from torznab_search import MAX_BYTES, MAX_ITEMS, PAGE_SIZE, MAX_PAGES, SearchResult, parse_page, search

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
    feed([item(A)] * (MAX_ITEMS + 1)), feed([item(A)], offset=1, total=3),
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


@pytest.mark.parametrize("service,indexer,route", [
    ("jackett", "fixture", "/api/v2.0/indexers/fixture/results/torznab/api"),
    ("prowlarr", "7", "/7/api"),
])
def test_reviewed_bridge_uses_real_http_and_canonical_metadata(tmp_path, service, indexer, route):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import time
    from urllib.parse import parse_qs, urlsplit

    from magnet_catalogue import Catalogue
    from torznab_search import search_reviewed_catalogue
    from torznab_transport import LocalEndpoint

    db = Catalogue(tmp_path / "catalogue" / "magnets.sqlite")
    lic = "https://creativecommons.org/licenses/by/3.0/"
    assert db.observe("archive", [{"id": A, "title": "Open film", "size": 42, "license": lic}]) == 1
    assert db.observe("webtorrent", [{"id": B, "title": "Open film", "size": 43, "license": lic}]) == 1
    policy = {"archive": True, "webtorrent": False, "archive_texts": False, "result_limit": 8}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            params = parse_qs(parsed.query)
            calls.append((parsed.path, params))
            raw = CAPS if params.get("t") == ["caps"] else feed([item(C), item(B), item(A)])
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = LocalEndpoint(service, indexer, server.server_address[1], "x" * 32)
            result = search_reviewed_catalogue("Open film", endpoint, db, lambda: policy,
                                               lambda: False, time.monotonic() + 5)
        finally:
            server.shutdown()
            worker.join(timeout=3)
        assert not worker.is_alive()
    assert result.attempted and result.complete
    assert [row["id"] for row in result.rows] == [A]
    assert result.rows[0]["title"] == "Open film" and result.rows[0]["license"] == lic
    assert result.rows[0]["provider"] == "archive"
    assert result.rows[0]["seeders"] is None
    assert [path for path, _ in calls] == [route, route]
    assert calls[1][1]["q"] == ["Open film"]
    assert "apikey" not in result.rows[0] and "link" not in result.rows[0]


@pytest.mark.parametrize("event", ["policy", "removed", "cancelled", "empty", "disabled", "partial"])
def test_reviewed_bridge_rechecks_authority_and_reports_coverage(monkeypatch, event):
    from torznab_search import ReviewedResult, search_reviewed_catalogue
    from torznab_transport import LocalEndpoint

    policy = {"archive": True, "result_limit": 8}
    rows = [{"id": A, "provider": "archive", "title": "Open film"}]
    cancelled = [False]
    calls = []

    class Catalogue:
        def search(self, query, *, providers, limit):
            assert query == "Open film" and providers == ("archive",) and limit == 100
            return list(rows)

    def fetch(self, params, *_):
        calls.append(params)
        if params["t"] == "caps":
            return CAPS
        if event == "policy":
            policy["archive"] = False
        if event == "removed":
            rows.clear()
        if event == "cancelled":
            cancelled[0] = True
        if event == "partial":
            if params["offset"] == "0":
                return feed([item(A)] * 50, total=100)
            raise OSError("fixture unavailable")
        return feed([item(A), item(C)])

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)
    if event == "empty":
        rows.clear()
    if event == "disabled":
        policy["archive"] = False
    result = search_reviewed_catalogue("Open film", LocalEndpoint("prowlarr", "7", 9696, "x" * 32),
                                       Catalogue(), lambda: policy, lambda: cancelled[0], 10,
                                       clock=lambda: 0)
    if event in ("empty", "disabled"):
        assert result == ReviewedResult((), False, False) and calls == []
    elif event == "partial":
        assert result == ReviewedResult(tuple(rows), True, False)
    else:
        assert result == ReviewedResult((), True, False)
        assert len(calls) == 2


@pytest.mark.parametrize("case", ["complete", "partial", "revoked", "expired", "empty", "overcap"])
def test_enrolled_aggregate_shares_deadline_and_fences_snapshot(case, monkeypatch):
    import torznab_search as a

    now = [0.0]
    endpoints = ("one", "two") if case != "empty" else ()
    active, calls = [endpoints], []

    class Registry:
        def active(self):
            return active[0]

    def search(query, endpoint, catalogue, read_policy, cancelled, deadline, *, clock):
        calls.append((endpoint, deadline))
        assert not cancelled()
        now[0] += 1
        if case == "revoked":
            active[0] = ()
            assert cancelled()
        if case == "expired":
            now[0] = 10
        if case == "overcap":
            rows = tuple({"id": str(i)} for i in (range(40) if endpoint == "one" else range(30, 70)))
        else:
            rows = ({"id": "a"}, {"id": endpoint})
        return a.ReviewedResult(rows, True, case != "partial")

    monkeypatch.setattr(a, "search_reviewed_catalogue", search)
    result = a.search_enrolled_catalogues("Open film", Registry(), endpoints, None,
                                          lambda: {}, lambda: False, 10, clock=lambda: now[0])
    if case == "empty":
        assert not result.attempted and not result.complete and not calls
    elif case in ("revoked", "expired"):
        assert result == a.ReviewedResult((), True, False) and len(calls) == 1
    else:
        assert calls == [("one", 5), ("two", 10)]
        assert result.attempted and result.complete == (case == "complete")
        assert len(result.rows) == (50 if case == "overcap" else 3)
        assert len({row["id"] for row in result.rows}) == len(result.rows)


@pytest.mark.parametrize("event", ["timeout", "cancelled", "policy", "removed", "recheck_late"])
def test_late_page_preserves_only_still_authorised_earlier_results(monkeypatch, event):
    from torznab_search import ReviewedResult, search_reviewed_catalogue
    from torznab_transport import LocalEndpoint

    now = [0.0]
    revoked = [False]
    policy = {"archive": True, "result_limit": 8}
    rows = [{"id": A, "provider": "archive", "title": "Open film"},
            {"id": B, "provider": "archive", "title": "Another edition"}]
    calls, reads = [], []

    class Catalogue:
        def search(self, query, *, providers, limit):
            reads.append(now[0])
            if len(reads) == 2 and event == "recheck_late":
                now[0] = 10.0
            return list(rows)

    def fetch(self, params, size, cancelled, deadline):
        calls.append(deadline)
        if params["t"] == "caps":
            return CAPS
        if params["offset"] == "0":
            return feed([item(A)] * 50, total=51)
        # A second page reaches its transport deadline. Its newly observed
        # hash must not be accepted; the earlier page has already passed.
        now[0] = deadline
        if event == "cancelled":
            revoked[0] = True
        elif event == "policy":
            policy["archive"] = False
        elif event == "removed":
            rows.clear()
        return feed([item(B)], offset=50, total=51)

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)
    result = search_reviewed_catalogue(
        "Open film", LocalEndpoint("prowlarr", "7", 9696, "x" * 32),
        Catalogue(), lambda: policy, lambda: revoked[0], 10.0,
        clock=lambda: now[0])
    assert calls == [9.5] * 3
    if event == "timeout":
        assert result == ReviewedResult((rows[0],), True, False)
        assert reads == [0.0, 9.5]
    else:
        assert result == ReviewedResult((), True, False)
