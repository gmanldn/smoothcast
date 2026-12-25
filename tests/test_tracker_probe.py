"""#8129: scrape probing turns tracker replies into recorded health."""
import tracker_book as tb
import tracker_probe as tp


def _reply(complete=None, incomplete=None, known=True):
    row = b"" if complete is None else b"8:completei%de10:incompletei%de" % (complete, incomplete or 0)
    files = b"20:" + tp.PROBE_INFOHASH + b"d" + row + b"e" if known else b""
    return b"d5:filesd" + files + b"ee"


def test_scrape_url_is_built_only_for_http_announce_endpoints():
    url = tp.scrape_url("https://tracker.example.org:443/announce")
    assert url.startswith("https://tracker.example.org:443/scrape?info_hash=%08%AD") and url.endswith("%10")
    assert tp.scrape_url("udp://tracker.example.org:80/announce") is None
    assert tp.scrape_url("https://tracker.example.org/other") is None
    assert tp.scrape_url("http://tracker.example.org/announce") is None  # the egress speaks HTTPS only


def test_replies_are_classified_responding_returning_or_broken():
    assert tp.parse_scrape(_reply(5, 7)) == 12
    assert tp.parse_scrape(_reply(0, 0)) == 0
    assert tp.parse_scrape(_reply(known=False)) == 0
    for bad in (b"", b"<html>", b"d14:failure reason3:nope e", b"d14:failure reason4:nopee", b"li1ee"):
        assert tp.parse_scrape(bad) is None


def test_probe_never_raises_and_reports_peers(tmp_path):
    ok, peers, _ = tp.probe(lambda url, limit: _reply(3, 4), "https://a.example.org/announce")
    assert (ok, peers) == (True, 7)

    def dead(url, limit):
        raise OSError("down")

    assert tp.probe(dead, "https://a.example.org/announce")[:2] == (False, 0)
    assert tp.probe(dead, "udp://a.example.org:80/announce") == (False, 0, 0)


def test_probe_due_records_health_and_skips_udp_and_plain_http(tmp_path):
    now = [1_800_000_000.0]
    book = tb.Book(tmp_path / "b.json", clock=lambda: now[0])
    book.snapshot()
    seen = []

    def fetch(url, limit):
        seen.append(url)
        return _reply(2, 2) if "tracker.eu.org" in url else b"nonsense"

    assert tp.probe_due(fetch, book, limit=4) <= 4 and seen
    states = {row["url"]: row["health"] for row in book.snapshot()["entries"]}
    assert all(u.startswith("https:") or h == "unchecked" for u, h in states.items())
    assert all(u.startswith("https:") for u in seen)
    assert "returning" in states.values() and "silent" in states.values()
    before = len(seen)
    tp.probe_due(fetch, book, limit=4)  # same trackers are not re-probed within the interval
    assert len(seen) - before <= 4 and not set(seen[:before]) & set(seen[before:])


def test_a_tracker_that_returns_peers_outranks_a_silent_one(tmp_path):
    book = tb.Book(tmp_path / "b.json", clock=lambda: 1_800_000_000.0)
    urls = [row["url"] for row in book.snapshot()["entries"] if tb.measurable(row["url"])]
    base = dict(book.ranked())
    book.record_probe(urls[-1], ok=True, peers=9)
    book.record_probe(urls[0], ok=False)
    after = dict(book.ranked())
    assert after[urls[-1]] > base[urls[-1]] and after[urls[0]] < base[urls[0]]
