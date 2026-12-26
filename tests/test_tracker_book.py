"""Tracker book (#2270): untrusted harvest, ranking, eviction, ordering. No network."""
import pytest
import magnet_sources
import tracker_book as tb


def book(tmp_path, now):
    return tb.Book(tmp_path / "book.json", clock=lambda: now[0])


def test_canonical_accepts_public_and_rejects_unsafe():
    assert tb.canonical("udp://Tracker.Example.org:6969/announce") == "udp://tracker.example.org:6969/announce"
    assert tb.canonical("udp://tracker.example.org:6969") == "udp://tracker.example.org:6969/announce"
    assert tb.canonical("https://t.example.org:443/announce") == "https://t.example.org/announce"
    assert tb.canonical("http://t.example.org:8080/announce") == "http://t.example.org:8080/announce"
    assert tb.canonical("udp://1.2.3.4:80/announce") == "udp://1.2.3.4:80/announce"
    for bad in ("udp://t.example.org/announce", "ftp://t.example.org/announce", "wss://t.example.org",
                "http://127.0.0.1/announce", "http://10.0.0.1/announce", "http://host.local/announce",
                "http://u:p@t.example.org/announce", "http://t.example.org/announce?k=v",
                "http://t.example.org/a,http://x.example.org/announce", "http://localhost/announce",
                "udp://t.example.org:0/announce", "udp://t.example.org:99999/announce",
                "http://t.example.org/an nounce", "http://[::1]/announce", "http://t.example.org/%2e", "", 5):
        assert tb.canonical(bad) is None, bad


def test_parse_list_dedups_and_drops_junk():
    text = "udp://a.example.org:1/announce\n\nudp://A.example.org:1/announce\njunk\nhttp://127.0.0.1/announce\n"
    assert tb.parse_list(text) == ["udp://a.example.org:1/announce"]
    assert tb.parse_list(None) == []


def test_ranking_favours_more_sources_and_demotes_failures(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    both, one, bad = "udp://a.example.org:1/announce", "udp://b.example.org:1/announce", "udp://c.example.org:1/announce"
    b.ingest({"newtrackon-stable": [both, bad], "ngosang-best": [both, one, bad]})
    assert [u for u, _ in b.ranked()][0] == both
    for _ in range(3):
        b.record_failure(bad)
    order = [u for u, _ in b.ranked()]
    assert order.index(bad) > order.index(one)
    assert bad not in b.ordered()  # inside its failure backoff
    now[0] += 3 * 86400
    assert bad in b.ordered()  # backoff expires; ranking still reflects failures


def test_usage_lifts_priority(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    a, c = "udp://a.example.org:1/announce", "udp://b.example.org:1/announce"
    b.ingest({"ngosang-all": [a, c]})
    first = [u for u, _ in b.ranked()][0]
    other = c if first == a else a
    b.record_use([other] * 1)
    b.record_use([other], success=True)
    for _ in range(20):
        b.record_use([other])
    assert [u for u, _ in b.ranked()][0] == other


def test_book_capped_and_stale_entries_evicted(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    many = [f"udp://t{i}.example.org:1/announce" for i in range(150)]
    assert b.ingest({"ngosang-all": many}) == tb.MAX_BOOK
    now[0] += tb.STALE_SECONDS + 10
    b.ingest({"ngosang-all": ["udp://fresh.example.org:1/announce"]})
    assert [u for u, _ in b.ranked()] == ["udp://fresh.example.org:1/announce"]


def test_ordered_puts_owner_first_filters_scheme_and_toggle(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    b.ingest({"newtrackon-stable": ["udp://u.example.org:1/announce", "https://h.example.org/announce"]})
    owner = ["http://mine.example.org/announce"]
    got = b.ordered(owner)
    assert got[0] == owner[0] and set(got[1:]) == {"udp://u.example.org:1/announce", "https://h.example.org/announce"}
    assert b.ordered(owner, schemes=("http", "https")) == [owner[0], "https://h.example.org/announce"]
    assert len(b.ordered(owner, limit=2)) == 2
    b.set_enabled(False)
    assert b.ordered(owner) == owner and not b.enabled()


def test_corrupt_rows_and_foreign_urls_are_ignored(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    b.store.write({"trackers": {"http://127.0.0.1/announce": {}, "udp://ok.example.org:1/announce": "junk", "x": 1}})
    assert [u for u, _ in b.ranked()] == ["udp://ok.example.org:1/announce"]


def test_refresh_merges_sources_and_survives_failures(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)

    def fetch(url, limit):
        if "newtrackon" in url:
            raise OSError("down")
        return b"udp://a.example.org:1/announce\nbogus\nhttp://10.0.0.1/announce\n"

    assert tb.refresh(fetch, b) == 1
    assert not b.due()
    now[0] += tb.REFRESH_SECONDS + 1
    assert b.due()
    assert tb.refresh(lambda u, n: (_ for _ in ()).throw(OSError()), b) == -1
    assert not b.due()  # failed refresh waits RETRY_SECONDS
    now[0] += tb.RETRY_SECONDS + 1
    assert b.due()
    assert [u for u, _ in b.ranked()] == ["udp://a.example.org:1/announce"]  # untouched by failure


def test_tracker_options_orders_owner_then_harvest():
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": ["http://mine.example.org/announce"]}
    opts = magnet_sources.tracker_options(policy, ["udp://a.example.org:1/announce", "http://127.0.0.1/announce",
                                                   "http://mine.example.org/announce"])
    assert opts[1] == "--bt-tracker=http://mine.example.org/announce,udp://a.example.org:1/announce"


def test_owner_policy_now_accepts_udp_and_ports():
    saved = magnet_sources.validate_policy({**magnet_sources.DEFAULT_POLICY,
                                            "trackers": ["udp://t.example.org:6969/announce"]})
    assert saved["trackers"] == ["udp://t.example.org:6969/announce"]


def test_background_refresh_uses_the_task_runtime_and_releases_its_guard(tmp_path, monkeypatch):
    import task_runtime
    b = book(tmp_path, [10 * tb.REFRESH_SECONDS])  # long past any last refresh: due
    submitted = []

    class Runtime:
        def scope(self, deadline=None):
            return task_runtime.Scope(deadline)

        def submit(self, work_class, scope, fn, on_done=None):
            submitted.append(work_class)
            from concurrent.futures import Future

            future = Future()
            future.set_result(fn(scope))  # run inline so the test is deterministic
            return future

    monkeypatch.setattr(task_runtime, "shared", lambda: Runtime())
    monkeypatch.setattr(tb, "refresh", lambda fetch, book, **kwargs: submitted.append("refreshed"))
    assert tb.refresh_in_background(lambda url, limit: b"", b)
    assert submitted == ["network", "refreshed"]
    assert tb._REFRESH_LOCK.acquire(blocking=False)  # the guard was released
    tb._REFRESH_LOCK.release()


def test_fresh_book_has_release_trackers_before_network_refresh(tmp_path):
    now = [tb.BOOTSTRAP_OBSERVED_AT + 60]
    b = book(tmp_path, now)
    owner = ["https://owner.example.org/announce"]
    assert len(tb.BOOTSTRAP_TRACKERS) == len(set(tb.BOOTSTRAP_TRACKERS)) == 12
    assert all(tb.canonical(url) == url for url in tb.BOOTSTRAP_TRACKERS)
    ordered = b.ordered(owner)
    assert ordered[0] == owner[0]
    assert set(ordered[1:]) == set(tb.BOOTSTRAP_TRACKERS)
    assert len(b.ordered(owner, limit=3)) == 3
    assert all(url.startswith("https://") for url in b.ordered(schemes=("https",)))
    assert b.due()
    snap = b.snapshot()
    assert snap["count"] == 12 and snap["last_refresh"] == 0
    assert all(row["last_success"] == 0 and not row["sources"]
               for row in b.store.read()["trackers"].values())
    assert book(tmp_path, now).ordered(owner) == ordered


def test_bootstrap_respects_owner_opt_out_and_existing_empty_book(tmp_path):
    b = book(tmp_path, [tb.BOOTSTRAP_OBSERVED_AT + 60])
    b.set_enabled(False)
    assert b.ordered() == [] and b.snapshot()["count"] == 0
    b.set_enabled(True)
    b.store.update(lambda data: data.__setitem__("trackers", {}))
    assert b.ordered() == [] and b.snapshot()["count"] == 0


def test_bootstrap_survives_failed_refresh_and_yields_to_fresh_evidence(tmp_path):
    now = [tb.BOOTSTRAP_OBSERVED_AT + 60]
    b = book(tmp_path, now)
    before = b.ordered()
    assert tb.refresh(lambda *_: b"", b) == -1
    assert b.ordered() == before
    fresh = "https://fresh.example.org/announce"
    b.ingest({"newtrackon-stable": [fresh]})
    assert b.ordered()[0] == fresh
    now[0] += tb.STALE_SECONDS + 1
    b.ingest({"newtrackon-stable": [fresh]})
    assert b.ordered() == [fresh]


def test_ngosang_primary_success_does_not_contact_mirrors(tmp_path):
    b = book(tmp_path, [1000.0])
    calls = []

    def fetch(url, limit):
        calls.append(url)
        assert limit == tb.MAX_LIST_BYTES
        return b"https://tracker.example.org/announce"

    assert tb.refresh(fetch, b, sources=("ngosang-best",)) == 1
    assert calls == [tb.SOURCES["ngosang-best"][0]]


def test_ngosang_mirrors_fail_over_without_extra_source_votes(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    calls = []

    def fetch(url, limit):
        calls.append(url)
        if len(calls) == 1:
            return b"\xff"
        if len(calls) == 2:
            return b"x" * (limit + 1)
        return b"https://tracker.example.org/announce\nhttps://tracker.example.org/announce"

    assert tb.refresh(fetch, b, sources=("ngosang-all",)) == 1
    assert calls == [
        tb.SOURCES["ngosang-all"][0],
        "https://ngosang.github.io/trackerslist/trackers_all.txt",
        "https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_all.txt",
    ]
    restored = book(tmp_path, now)
    rows = restored.store.read()["trackers"]
    assert rows["https://tracker.example.org/announce"]["sources"] == {"ngosang-all": now[0]}
    assert "ngosang-all" not in restored.due_sources()


def test_ngosang_total_outage_keeps_last_good_book(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    assert tb.refresh(lambda *_: b"https://tracker.example.org/announce", b,
                      sources=("ngosang-best",)) == 1
    before = b.store.read()["trackers"]
    now[0] += tb.REFRESH_SECONDS
    calls = []

    def fetch(url, limit):
        calls.append(url)
        return b"http://127.0.0.1/announce"

    assert tb.refresh(fetch, b, sources=("ngosang-best",)) == -1
    assert len(calls) == 3
    restored = book(tmp_path, now)
    assert restored.store.read()["trackers"] == before
    assert "ngosang-best" not in restored.due_sources()
    now[0] += tb.RETRY_SECONDS
    assert "ngosang-best" in restored.due_sources()

def test_probe_results_decide_each_trackers_health(tmp_path):
    book, now = _probe_book(tmp_path)
    urls = sorted((e["url"] for e in book.snapshot()["entries"]), key=lambda u: not tb.measurable(u))[:2]
    assert {e["health"] for e in book.snapshot()["entries"]} == {"unchecked"}
    book.record_probe(urls[0], ok=True, peers=12, millis=80)
    book.record_probe(urls[1], ok=True, peers=0, millis=90)
    health = {e["url"]: e for e in book.snapshot()["entries"]}
    assert [health[u]["health"] for u in urls] == ["returning", "responding"]
    assert health[urls[0]]["peers"] == 12 and health[urls[0]]["probe_ms"] == 80
    assert book.snapshot()["returning"] == 1
    book.record_probe(urls[1], ok=False)
    assert {e["url"]: e["health"] for e in book.snapshot()["entries"]}[urls[1]] == "silent"
    now[0] += tb.STALE_SECONDS + 1  # an old check proves nothing
    assert {e["health"] for e in book.snapshot()["entries"]} == {"unchecked"}


def test_due_for_probe_is_oldest_first_and_skips_backed_off_trackers(tmp_path):
    book, now = _probe_book(tmp_path)
    urls = [e["url"] for e in book.snapshot()["entries"] if tb.measurable(e["url"])]
    book.record_probe(urls[0], ok=True, peers=1)
    now[0] += 60
    assert urls[0] not in book.due_for_probe(limit=50)
    for _ in range(3):
        book.record_failure(urls[1])
    assert urls[1] not in book.due_for_probe(limit=50)
    now[0] += 6 * 3600
    assert urls[0] in book.due_for_probe(limit=50) and urls[1] in book.due_for_probe(limit=50)  # back-off has ended


def _probe_book(tmp_path):
    now = [1_800_000_000.0]
    book = tb.Book(tmp_path / "probe.json", clock=lambda: now[0])
    book.snapshot()
    return book, now


def test_host_can_switch_published_lists_off_and_the_choice_is_kept(tmp_path):
    book, now = _probe_book(tmp_path)
    names = list(tb.SOURCES)
    assert book.chosen_sources() == tuple(names) and set(book.due_sources()) == set(names)
    assert book.set_sources({names[0]: False})
    assert names[0] not in book.chosen_sources() and names[0] not in book.due_sources()
    lists = {row["name"]: row["on"] for row in book.snapshot()["lists"]}
    assert lists[names[0]] is False and all(lists[n] for n in names[1:])
    fetched = []
    tb.refresh(lambda url, limit: fetched.append(url) or b"udp://tracker.example.org:80/announce\n", book)
    assert tb.SOURCES[names[0]][0] not in fetched and len(fetched) == len(names) - 1
    assert tb.Book(tmp_path / "probe.json").chosen_sources() == tuple(names[1:])


def test_at_least_one_list_stays_on_and_unknown_names_are_refused(tmp_path):
    book, _ = _probe_book(tmp_path)
    for bad in ({}, {"nope": True}, {"ngosang-best": "yes"}, {n: False for n in tb.SOURCES}):
        with pytest.raises(ValueError):
            book.set_sources(bad)
    assert book.chosen_sources() == tuple(tb.SOURCES)


def test_owner_transports_cannot_crowd_out_compatible_harvested_trackers(tmp_path):
    b = book(tmp_path, [tb.BOOTSTRAP_OBSERVED_AT + 60])
    compatible = "https://fresh.example.org/announce"
    b.ingest({"newtrackon-stable": [compatible]})
    owner = [f"udp://tracker{i}.example.org:6969/announce" for i in range(20)]
    owner += ["http://owner.example.org/announce", "https://mine.example.org/announce"]
    assert b.ordered(owner, limit=2, schemes=("https",)) == [
        "https://mine.example.org/announce", compatible]
    assert b.ordered(owner, limit=1) == owner[:1]
    assert b.ordered(owner, limit=0) == []
    b.set_enabled(False)
    assert b.ordered(owner, limit=2, schemes=("https",)) == [
        "https://mine.example.org/announce"]


def test_tracker_selection_canonicalises_owner_and_enforces_hard_budget(tmp_path):
    b = book(tmp_path, [tb.BOOTSTRAP_OBSERVED_AT + 60])
    b.set_enabled(False)
    owner = ["https://127.0.0.1/announce", "https://MINE.example.org:443/announce",
             "https://mine.example.org/announce"]
    assert b.ordered(owner, limit=2) == ["https://mine.example.org/announce"]
    many = [f"https://tracker{i}.example.org/announce" for i in range(100)]
    assert b.ordered(many, limit=1000) == many[:tb.MAX_ACTIVE]


def test_unchanged_feed_restamps_the_held_list_and_counts_as_a_good_refresh(tmp_path):
    now = [1000.0]
    b = book(tmp_path, now)
    best = "ngosang-best"
    origin = tb.SOURCES[best][0]
    sent = []
    reply = [b"udp://a.example.org:1/announce\n\n200 \"v1\""]

    def conditional(url, limit, etag):
        sent.append((url, etag))
        if url != origin:
            raise OSError("mirror down")
        return reply[0]

    def run():
        sent.clear()
        return tb.refresh(None, b, sources=(best,), conditional=conditional)

    assert run() == 1 and sent == [(origin, "")]
    reply[0] = b'\n304 "v1"'
    now[0] += tb.STALE_SECONDS + 1  # a re-stamped row must survive the prune
    assert run() == 1 and sent == [(origin, '"v1"')]
    assert b.due_sources() == tuple(n for n in tb.SOURCES if n != best)
    assert b.store.read()["trackers"]["udp://a.example.org:1/announce"]["last_seen"] == now[0]
    # A failure keeps the held list; mirrors never receive the origin's validator.
    reply[0] = b"oops\n500 "
    assert run() == -1
    assert [etag for _url, etag in sent] == ['"v1"', "", ""]
    assert b.held_lists()[best]["urls"] == ["udp://a.example.org:1/announce"]
    # A new body without an ETag drops the validator.
    reply[0] = b"udp://b.example.org:1/announce\n\n200 "
    run()
    assert b.held_lists() == {}


def test_reply_trailer_rejects_unsafe_etags():
    assert tb.read_reply(b'x\ny\n200 W/"ab"') == (b"x\ny", b"200", 'W/"ab"')
    for bad in (b"%header{etag}", b'"a b"', b'"a"\r', b"bare", b'"' + b"a" * 129 + b'"'):
        assert tb.read_reply(b"x\n200 " + bad)[2] == ""


def test_sqlite_migrates_legacy_policy_and_retains_it_across_restart(tmp_path):
    import sqlite3

    legacy = tmp_path / "book.json"
    path = tmp_path / "book.sqlite3"
    old = tb.Book(legacy, clock=lambda: 1000.0)
    url = "https://fixture.example.org/announce"
    old.ingest({"ngosang-all": [url]})
    old.set_sources({"ngosang-best": False})
    old.record_probe(url, ok=True, peers=3, millis=10)
    old.set_enabled(False)
    before = old.store.read()
    migrated = tb.Book(path, clock=lambda: 1000.0)
    assert migrated.store.read() == before
    assert migrated.set_enabled(True)
    restored = tb.Book(path, clock=lambda: 1000.0)
    assert restored.store.read() == {**before, "enabled": True}
    assert old.store.read() == before
    assert path.read_bytes().startswith(b"SQLite format 3")
    from contextlib import closing
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_successful_feed_replaces_membership_but_failure_preserves_other_sources(tmp_path):
    b = tb.Book(tmp_path / "book.sqlite3", clock=lambda: 1000.0)
    old, shared, fresh = ["https://" + x + ".example.org/announce"
                          for x in ("old", "shared", "fresh")]
    b.ingest({"ngosang-all": [old, shared], "ngosang-best": [shared]})
    b.ingest({"ngosang-all": [fresh]}, attempted=("ngosang-all", "ngosang-best"))
    rows = b.store.read()["trackers"]
    assert set(rows) == {fresh, shared}
    assert set(rows[shared]["sources"]) == {"ngosang-best"}


def test_blacklist_comments_canonicalisation_persistence_and_last_good(tmp_path):
    now = [1000.0]
    path = tmp_path / "book.sqlite3"
    b = tb.Book(path, clock=lambda: now[0])
    bad = "https://blocked.example.org/announce"
    good = "https://approved.example.org/announce"
    b.ingest({"ngosang-all": [bad, good]})
    assert tb.refresh_blacklist(lambda *_: b"https://BLOCKED.example.org:443/announce # suspicious\n"
                                b"wss://unavailable.example.org/announce # unsupported", b)
    b = tb.Book(path, clock=lambda: now[0])
    assert b.blocked() == {bad}
    assert b.ordered([bad, good]) == [good]
    assert b.owner_due_for_probe([bad], before=2000) == []
    assert b.snapshot()["blacklist_count"] == 1 and not b.blacklist_due()
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": [bad, good]}
    options = magnet_sources.tracker_options(policy, [bad, good], blocked=b.blocked())
    assert bad not in " ".join(options) and good in " ".join(options)
    now[0] += tb.REFRESH_SECONDS
    assert b.blacklist_due()
    assert not tb.refresh_blacklist(lambda *_: b"<html>error</html>", b)
    assert b.blocked() == {bad} and not b.blacklist_due()
    now[0] += tb.RETRY_SECONDS
    assert b.blacklist_due()
    before = b.store.read()
    assert not tb.refresh_blacklist(lambda *_: b"", b, cancelled=lambda: True)
    assert b.store.read() == before
    b.ingest({"ngosang-all": [bad, good]})
    assert bad not in dict(b.ranked())
