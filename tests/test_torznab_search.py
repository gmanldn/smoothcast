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
    import threading

    import torznab_search as a
    together = threading.Barrier(2)   # breaks if one endpoint waits for the other

    now = [0.0]
    endpoints = ("one", "two") if case != "empty" else ()
    active, calls = [endpoints], []

    class Registry:
        def active(self):
            return active[0]

    def search(query, endpoint, catalogue, read_policy, cancelled, deadline, *, clock):
        calls.append((endpoint, deadline))
        assert not cancelled()
        together.wait(5)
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
        assert result == a.ReviewedResult((), True, False) and len(calls) == 2
    else:
        assert sorted(calls) == [("one", 10), ("two", 10)]   # neither gets a divided budget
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


@pytest.mark.parametrize("advertised,sent", [
    ((1000, 2000, 4000, 6000, 8000, 100001), "2000,8000"), ((4000, 6000), None), ((), None)])
def test_search_asks_only_for_advertised_media_categories(advertised, sent):
    from torznab_transport import LocalEndpoint

    nodes = "".join(f'<category id="{number}" name="x"/>' for number in advertised)
    caps = CAPS.replace(b"<caps>", f"<caps><categories>{nodes}</categories>".encode())
    endpoint = LocalEndpoint("prowlarr", "7", 9696, "x" * 32)
    asked = []

    def fetch(params, *args):
        if params["t"] == "caps":
            return caps
        endpoint._target(params)  # the real transport accepts what search sends
        asked.append(params.get("cat"))
        return feed([item(A)])

    assert search("Open film", fetch, {A}, lambda: False, 10, clock=lambda: 0).hashes == (A,)
    assert asked == [sent]


@pytest.mark.parametrize("cat", ["4000", "2000,6000", "2000,2000", "", "2000&apikey=1", 2000])
def test_transport_refuses_other_categories(cat):
    from torznab_transport import LocalEndpoint

    with pytest.raises(ValueError):
        LocalEndpoint("prowlarr", "7", 9696, "x" * 32)._target(
            {"t": "search", "q": "Open film", "limit": "50", "offset": "0", "cat": cat})


def test_each_indexer_backs_off_alone_and_honours_retry_after(monkeypatch):
    import torznab_search as a
    from torznab_transport import LocalEndpoint, RequestFailed

    monkeypatch.setattr(a, "_cooling", {})
    bad, good = (LocalEndpoint("prowlarr", n, 9696, "x" * 32) for n in ("1", "2"))
    now, calls, answer = [0.0], [], [RequestFailed("status", 500)]

    class Registry:
        def active(self):
            return bad, good

    class Catalogue:
        def search(self, query, **_):
            return [{"id": A, "provider": "archive", "title": "Open film"}]

    def fetch(self, params, *_):
        calls.append(self.indexer)
        if self == bad and answer[0]:
            raise answer[0]
        return CAPS if params["t"] == "caps" else feed([item(A)])

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)

    def ask(at):
        now[0] = at
        calls.clear()
        result = a.search_enrolled_catalogues(
            "Open film", Registry(), (bad, good), Catalogue(), lambda: {"archive": True, "result_limit": 8},
            lambda: False, at + 10, clock=lambda: now[0])
        return result, "1" in calls

    result, asked = ask(0)
    assert asked and not result.complete and result.rows  # the healthy one still answers
    result, asked = ask(29)
    assert not asked and not result.complete and result.rows
    assert ask(30)[1]          # second failure: 60 seconds
    assert not ask(89)[1]
    answer[0] = RequestFailed("status", 429, 600)
    assert ask(90)[1]          # the peer asks for longer than our own step
    assert not ask(689)[1]
    answer[0] = None
    result, asked = ask(690)
    assert asked and result.complete and a._cooling == {}


def test_cancelled_request_is_not_held_against_an_indexer():
    state = [False]

    def fetch(*_):
        state[0] = True
        raise OSError("interrupted")

    assert search("Open film", fetch, {A}, lambda: state[0], 10, clock=lambda: 0).fault is None


def test_running_out_of_our_own_time_is_not_an_indexer_failure():
    now = [0.0]

    def fetch(*_):
        now[0] = 10
        raise OSError("our deadline")

    assert search("Open film", fetch, {A}, lambda: False, 10, clock=lambda: now[0]).fault is None


def test_an_indexer_only_row_comes_through_the_real_find_search_and_http(monkeypatch, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from urllib.parse import parse_qs, urlsplit

    import link_acquisition
    from magnet_catalogue import Catalogue
    import magnet_sources
    import paths
    from torznab_enrollment import Enrollment, Registry
    from torznab_transport import LocalEndpoint

    caps = CAPS.replace(b"<caps>", b'<caps><categories><category id="2000" name="Movies"/></categories>')
    asked = []

    class Indexer(BaseHTTPRequestHandler):
        def do_GET(self):
            params = parse_qs(urlsplit(self.path).query)
            asked.append(params)
            body = caps if params["t"] == ["caps"] else feed([item(C), item(A)])
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    policy = {**magnet_sources.DEFAULT_POLICY, "archive": True, "archive_texts": False, "webtorrent": False}
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: policy)
    monkeypatch.setattr(link_acquisition, "_archive_search_results", lambda *_: [])
    assert Catalogue(tmp_path / "magnet-catalogue" / "catalogue.sqlite").observe(
        "archive", [{"id": A, "title": "Open film", "size": 42,
                     "license": "https://creativecommons.org/licenses/by/3.0/"}]) == 1
    with ThreadingHTTPServer(("127.0.0.1", 0), Indexer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            registry = Registry(tmp_path / "private-torznab" / "endpoints.json")
            registry.replace((Enrollment(LocalEndpoint("prowlarr", "7", server.server_address[1], "x" * 32),
                                         True),))
            rows = link_acquisition._archive_search_command(
                "launcher", "curl", "open film", lambda: False, policy=policy, indexer_registry=registry)
        finally:
            server.shutdown()
    assert [row["id"] for row in rows] == [A]
    assert asked[1]["cat"] == ["2000"] and asked[1]["q"] == ["open film"]


def test_unverified_search_asks_every_indexer_at_once_and_keeps_enrolment_order(monkeypatch):
    import threading

    import torznab_search as a
    from torznab_transport import LocalEndpoint

    monkeypatch.setattr(a, "_cooling", {})
    a.forget_unverified()
    endpoints = tuple(LocalEndpoint("prowlarr", str(n), 9696, "x" * 32) for n in range(1, 9))
    together = threading.Barrier(len(endpoints))
    caps = CAPS.replace(b"<caps>", b'<caps><categories><category id="2000" name="Movies"/></categories>')

    def fetch(self, params, *_):
        if params["t"] == "caps":
            together.wait(5)
            return caps
        digest = self.indexer * 40
        return feed([f'<item><title>Film {self.indexer}</title><category>2000</category>'
                     f'<attr xmlns="http://torznab.com/schemas/2015/feed" name="infohash" value="{digest}"/></item>'])

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)
    rows, complete = a.search_unverified("Open film", endpoints, lambda: False, 10, clock=lambda: 0)
    a.forget_unverified()
    assert complete
    assert [row["title"] for row in rows] == [f"Film {n}" for n in range(1, 9)]


def _hanging_pair(monkeypatch):
    """A healthy indexer and one which, when told to, holds a request past our budget."""
    import threading

    import torznab_search as a
    from torznab_transport import LocalEndpoint, RequestFailed

    monkeypatch.setattr(a, "_cooling", {})
    hung, good = (LocalEndpoint("prowlarr", n, 9696, "x" * 32) for n in ("1", "2"))
    state = {"now": 0.0, "hang": True, "cancel": False, "cancelled": False, "calls": []}

    class Registry:
        def active(self):
            return hung, good

    class Catalogue:
        def search(self, query, **_):
            return [{"id": A, "provider": "archive", "title": "Open film"}]

    answered, note = threading.Event(), a._note

    def noted(endpoint, *args):
        note(endpoint, *args)
        if endpoint == good:
            answered.set()

    monkeypatch.setattr(a, "_note", noted)

    def fetch(self, params, max_bytes, cancelled, deadline):
        state["calls"].append(self.indexer)
        if self == hung and state["hang"]:
            assert answered.wait(5)   # the healthy one finishes while this one hangs
            state["now"], state["cancelled"] = deadline, state["cancel"]
            raise RequestFailed("request")
        return CAPS if params["t"] == "caps" else feed([item(A)])

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)

    def ask(at, budget=20):
        state.update(now=at, cancelled=False)
        answered.clear()
        state["calls"].clear()
        result = a.search_enrolled_catalogues(
            "Open film", Registry(), (hung, good), Catalogue(), lambda: {"archive": True, "result_limit": 8},
            lambda: state["cancelled"], at + budget, clock=lambda: state["now"])
        return result, "1" in state["calls"]

    return state, ask


def test_an_indexer_which_keeps_outrunning_our_budget_is_rested(monkeypatch):
    _, ask = _hanging_pair(monkeypatch)
    assert ask(0)[1]
    result, asked = ask(100)  # one overrun alone does not rest it
    assert asked and result.rows
    result, asked = ask(120)  # two in a row do; the healthy one still answers
    assert not asked and result.rows and not result.complete
    assert ask(160)[1]  # asked again after the rest
    assert not ask(229)[1]  # still hanging: rested again, and for longer (60s, not 30s)


def test_an_answer_between_overruns_starts_the_count_again(monkeypatch):
    state, ask = _hanging_pair(monkeypatch)
    ask(0)
    state["hang"] = False
    ask(100)
    state["hang"] = True
    ask(200)
    assert ask(220)[1]


def test_cancelled_or_unfairly_short_requests_are_not_overruns(monkeypatch):
    state, ask = _hanging_pair(monkeypatch)
    state["cancel"] = True
    ask(0)
    ask(100)
    assert ask(120)[1]
    state["cancel"] = False
    ask(200, budget=1.5)  # too short to judge an indexer by, once the reread is reserved
    ask(300, budget=1.5)
    assert ask(320)[1]


def test_overlapping_fault_cannot_shorten_indexer_retry_after(monkeypatch):
    import torznab_search as ts

    monkeypatch.setattr(ts, "_cooling", {})
    endpoint = object()

    ts._note(endpoint, 300, 100, "Open film", "reviewed")
    ts._note(endpoint, 0, 101, "Open film", "unverified")

    assert ts._rested([endpoint], 399) == ()
    assert ts._rested([endpoint], 400) == (endpoint,)

    ts._note(endpoint, None, 102)
    assert ts._rested([endpoint], 102) == (endpoint,)


def test_completed_overrun_cannot_reapply_cooldown_after_sibling_success(monkeypatch):
    import torznab_search as ts

    endpoint = object()
    monkeypatch.setattr(ts, "_cooling", {endpoint: (0, 0, ts.OVERRUN_LIMIT - 1, None)})
    lock = ts._cooling_lock

    class SuccessfulSiblingAfterUnlock:
        def __enter__(self):
            return lock.__enter__()

        def __exit__(self, *exc):
            lock.__exit__(*exc)
            monkeypatch.setattr(ts, "_cooling_lock", lock)
            ts._note(endpoint, None, 100)

    monkeypatch.setattr(ts, "_cooling_lock", SuccessfulSiblingAfterUnlock())
    ts._note_overrun(endpoint, 100, "Open film", "verified")

    assert endpoint not in ts._cooling
    assert ts._rested([endpoint], 100) == (endpoint,)
