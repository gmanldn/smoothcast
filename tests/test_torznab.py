"""#10479: the Torznab protocol: what may be asked, how, and what is believed."""
import http.server
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import torznab as t

RECORDED = Path(__file__).parent / "fixtures" / "torznab_real"
KEY = "sentinel-key-0123456789"
HASH = "a" * 40


def xml(body: str) -> bytes:
    return f'<?xml version="1.0" encoding="UTF-8"?>{body}'.encode()


def feed(items: str) -> bytes:
    return xml(f'<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{items}</channel></rss>')


def item(title="Open film", extra="", attrs=f'<torznab:attr name="infohash" value="{HASH}"/>'):
    return f"<item><title>{title}</title>{extra}{attrs}</item>"


def rows(items: str, origin="http://127.0.0.1:9117"):
    return t.parse_items(t.parse_xml(feed(items)), origin)


@pytest.fixture
def server():
    """A synthetic indexer on loopback. ``reply(handler)`` answers; ``seen`` holds the targets."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.seen.append(self.path)
            self.server.reply(self)

        def log_message(self, *_):
            pass

    one = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    one.daemon_threads, one.seen = True, []
    thread = threading.Thread(target=one.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    one.address = t.parse_address(f"http://127.0.0.1:{one.server_port}/1/api")
    yield one
    one.shutdown()
    one.server_close()
    thread.join(2)


def send(status=200, body=b"", **headers):
    def reply(handler):
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name.replace("_", "-"), value)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    return reply


def ask(address, params=None, limit=65536, cancelled=lambda: False, seconds=3.0, **wire):
    return t.ask(address, KEY, params or {"t": "caps"}, limit, cancelled, time.monotonic() + seconds, **wire)


def fault(call, *args, **kwargs):
    with pytest.raises(t.Fault) as caught:
        call(*args, **kwargs)
    assert KEY not in str(caught.value) + repr(caught.value) and "127.0.0.1" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ or caught.value.__context__ is None
    return caught.value


# ---------------------------------------------------------------- recorded replies

@pytest.mark.parametrize("app,title", [("jackett", "Jackett"), ("prowlarr", "Prowlarr")])
def test_recorded_replies_from_real_servers_are_understood(app, title):
    caps = t.parse_caps(t.parse_xml((RECORDED / f"{app}_caps.xml").read_bytes()))
    assert caps["app"] == title and caps["modes"]["search"] == ["q"]
    assert caps["modes"]["tvsearch"] == ["q", "season", "ep"]
    assert caps["categories"] == [2000, 3000, 5000, 7000, 8000]   # never console, PC or adult
    found = t.parse_items(t.parse_xml((RECORDED / f"{app}_page.xml").read_bytes()), "http://127.0.0.1:9117")
    assert len(found) == 2 and all(len(one.digest) == 40 and one.size and one.link is None for one in found)
    assert t.parse_items(t.parse_xml((RECORDED / f"{app}_empty.xml").read_bytes()), "http://127.0.0.1:1") == []


@pytest.mark.parametrize("name,kind", [("jackett_error_100", "key"), ("jackett_error_201", "setup")])
def test_an_error_sent_with_http_200_is_a_failure(server, name, kind):
    server.reply = send(200, (RECORDED / f"{name}.xml").read_bytes())
    assert fault(ask, server.address).kind == kind


# ---------------------------------------------------------------- addresses

@pytest.mark.parametrize("typed,text,scope", [
    ("http://localhost:9696/1/api", "http://localhost:9696/1", "local"),
    (" http://192.168.1.20:9117/api/v2.0/indexers/x/results/torznab/ ",
     "http://192.168.1.20:9117/api/v2.0/indexers/x/results/torznab", "local"),
    ("http://nas:9696/3", "http://nas:9696/3", "local"),
    ("http://[::1]:9/2", "http://[::1]:9/2", "local"),
    ("https://indexer.example.org/", "https://indexer.example.org", "internet"),
    ("http://100.64.0.0:9696", "http://100.64.0.0:9696", "tailscale"),                  # both edges of the range
    ("http://100.127.255.255:9696", "http://100.127.255.255:9696", "tailscale"),
    ("http://[fd7a:115c:a1e0::1]:9696", "http://[fd7a:115c:a1e0::1]:9696", "tailscale"),
    ("http://nas.tail1234.ts.net:9696", "http://nas.tail1234.ts.net:9696", "tailscale"),
    ("https://100.63.255.255", "https://100.63.255.255", "internet"),                   # one either side is internet
    ("https://100.128.0.0", "https://100.128.0.0", "internet"),
])
def test_an_address_is_kept_without_its_api_ending(typed, text, scope):
    address = t.parse_address(typed)
    assert (address.text, address.scope) == (text, scope)
    assert t.parse_address(address.text) == address


@pytest.mark.parametrize("typed", [
    "", None, "ftp://localhost/", "localhost:9696", "http://", "http://localhost:0/", "http://localhost:99999/",
    "http://100.63.255.255/", "http://100.128.0.0/", "http://ts.net.example.org/",
    "http://indexer.example.org/", "http://8.8.8.8/",                     # the internet needs https
    "http://169.254.169.254/", "https://169.254.169.254/", "http://0.0.0.0/", "http://224.0.0.1/",
    "http://100.100.100.200/", "http://127.1/", "http://2130706433/", "http://0x7f000001/", "http://[fe80::1]/",
    "http://[::ffff:8.8.8.8]/", "http://localhost/a/../b", "http://localhost/%2e%2e/b", "http://local\\host/",
    "http://localhost/a b", "http://localhost/\r\nX: y",
])
def test_an_address_that_cannot_be_asked_safely_is_refused(typed):
    with pytest.raises(ValueError):
        t.parse_address(typed)


@pytest.mark.parametrize("typed", [f"http://localhost:9696/1/api?apikey={KEY}", f"http://me:{KEY}@localhost/",
                                   f"http://localhost/#{KEY}"])
def test_a_refused_address_is_never_repeated(typed):
    with pytest.raises(ValueError) as refused:
        t.parse_address(typed)
    assert KEY not in str(refused.value)


@pytest.mark.parametrize("key", ["two words", "line\r\nbreak", "\u00e9", "x" * 257, None, 5])
def test_a_key_that_could_change_the_request_is_refused(key):
    with pytest.raises(ValueError) as refused:
        t.valid_key(key)
    assert str(key) not in str(refused.value)


def resolver(*addresses):
    return lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (one, port)) for one in addresses]


def never_dial(*_args):
    raise AssertionError("a refused address was connected to")


@pytest.mark.parametrize("typed,answers", [
    ("https://indexer.example.org", ["127.0.0.1"]), ("https://indexer.example.org", ["192.168.1.1"]),
    ("https://indexer.example.org", ["93.184.216.34", "10.0.0.1"]),      # one bad answer refuses all
    ("https://indexer.example.org", ["169.254.169.254"]), ("http://nas:9696", ["93.184.216.34"]),
    ("http://nas:9696", ["192.168.1.9", "93.184.216.34"]),
    ("http://nas.tail1.ts.net:9696", ["100.64.0.1", "93.184.216.34"]),   # a mix, and each kind alone
    ("http://nas.tail1.ts.net:9696", ["100.64.0.1", "192.168.1.9"]), ("http://nas.tail1.ts.net:9696", ["100.63.255.255"]),
    ("http://nas.tail1.ts.net:9696", ["100.100.100.200"]), ("http://nas.tail1.ts.net:9696", ["127.0.0.1"]),
    ("http://localhost:9696", ["192.168.1.9"]), ("http://localhost:9696", ["127.0.0.1", "192.168.1.9"]),
    ("http://nas:9696", ["100.64.0.1"]), ("https://indexer.example.org", ["100.64.0.1"]),
])
def test_a_name_that_leads_elsewhere_is_refused_before_connecting(typed, answers):
    refused = fault(ask, t.parse_address(typed), resolver=resolver(*answers), dial=never_dial)
    assert refused.kind == "address"


def test_the_connection_itself_is_checked_and_nothing_is_sent_to_a_wrong_peer():
    class Socket:
        closed, sent = False, []

        def getpeername(self):
            return ("127.0.0.1", 443)

        def sendall(self, data):
            self.sent.append(data)

        def close(self):
            self.closed = True

    sock, dialled = Socket(), []
    refused = fault(ask, t.parse_address("https://indexer.example.org"), resolver=resolver("93.184.216.34"),
                    dial=lambda where, timeout: dialled.append(where) or sock)
    assert refused.kind == "address" and sock.closed and sock.sent == []
    assert dialled == [("93.184.216.34", 443)]   # the checked number, never the name again


def test_a_tailscale_name_connects_only_to_the_addresses_that_were_checked():
    dialled = []

    def dial(where, _timeout):
        dialled.append(where)
        raise ConnectionRefusedError

    refused = fault(ask, t.parse_address("http://nas.tail1.ts.net:9696"), dial=dial,
                    resolver=resolver("100.64.0.1", "fd7a:115c:a1e0::5"))
    assert refused.kind == "connect" and dialled == [("100.64.0.1", 9696), ("fd7a:115c:a1e0::5", 9696)]


def test_an_untrusted_certificate_ends_the_request_before_the_key_is_sent(server):
    server.reply = send()
    address = t.Address("https", "127.0.0.1", server.server_port, "", "local")   # the far side speaks plain HTTP
    assert fault(ask, address).kind == "certificate"
    assert not any(KEY in one for one in server.seen)
    assert ssl.create_default_context().verify_mode == ssl.CERT_REQUIRED


# ---------------------------------------------------------------- one request

def test_the_request_holds_only_our_parameters_and_the_key(server):
    server.reply = send(200, feed(item()))
    ask(server.address, {"t": "search", "q": "a&apikey=x #?", "cat": "2000"})
    target = urlsplit(server.seen[0])
    assert target.path == "/1/api"
    assert parse_qs(target.query) == {"t": ["search"], "q": ["a&apikey=x #?"], "cat": ["2000"], "apikey": [KEY]}


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("where", ["http://127.0.0.1:{port}/elsewhere", "http://localhost:{port}/x", "https://example.org/"])
def test_a_redirect_is_never_followed(server, status, where):
    server.reply = send(status, Location=where.format(port=server.server_port))
    assert fault(ask, server.address).kind == "moved" and len(server.seen) == 1


@pytest.mark.parametrize("status,headers,kind,wait", [
    (401, {}, "key", 0), (403, {}, "key", 0), (404, {}, "missing", 0), (500, {}, "status", 0),
    (429, {"Retry_After": "120"}, "busy", 120), (503, {"Retry_After": "999999"}, "busy", 3600),
    (429, {"Retry_After": "Wed, 21 Oct 2015 07:28:00 GMT"}, "busy", 0), (429, {"Retry_After": "soon"}, "busy", 0),
])
def test_http_failures_are_told_apart(server, status, headers, kind, wait):
    server.reply = send(status, b"private words from the server", **headers)
    found = fault(ask, server.address)
    assert (found.kind, found.retry_after) == (kind, wait)


def test_an_oversized_answer_is_refused_with_or_without_a_declared_size(server):
    server.reply = send(200, b"x" * 5000)
    assert fault(ask, server.address, limit=1000).kind == "size"

    def undeclared(handler):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n" + b"x" * 200_000)
    server.reply = undeclared
    assert fault(ask, server.address, limit=1000).kind == "size"

    def headers(handler):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\n" + b"X-A: " + b"x" * 60_000 + b"\r\n" * 2)
    server.reply = headers
    assert fault(ask, server.address, limit=1000).kind in {"size", "broken"}


@pytest.mark.parametrize("where", ["headers", "body"])
def test_a_server_that_sends_one_byte_at_a_time_cannot_outlast_the_deadline(server, where):
    stop = threading.Event()

    def drip(handler):
        if where == "body":
            handler.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n")
        else:
            handler.wfile.write(b"HTTP/1.0 200 OK\r\nX-A: ")
        while not stop.wait(0.05):
            try:
                handler.wfile.write(b"x")
                handler.wfile.flush()
            except OSError:
                return
    server.reply = drip
    began = time.monotonic()
    try:
        assert fault(ask, server.address, seconds=0.6).kind == "slow"
        assert time.monotonic() - began < 2.0
    finally:
        stop.set()


def test_a_cancelled_search_stops_reading(server):
    stop, cancelled = threading.Event(), threading.Event()

    def silent(_handler):
        cancelled.set()
        stop.wait(5)
    server.reply = silent
    began = time.monotonic()
    try:
        assert fault(ask, server.address, cancelled=cancelled.is_set, seconds=5).kind == "cancelled"
        assert time.monotonic() - began < 2.0
    finally:
        stop.set()


def test_a_cut_short_answer_is_not_an_empty_one(server):
    def short(handler):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\nContent-Length: 500\r\n\r\n<rss>")
    server.reply = short
    assert fault(ask, server.address).kind == "broken"


# ---------------------------------------------------------------- XML

@pytest.mark.parametrize("body", [
    b'<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><rss><channel>&b;</channel></rss>',
    b'<!DOCTYPE x SYSTEM "file:///etc/passwd"><rss/>',
    '<!DOCTYPE x [<!ENTITY a "a">]><rss/>'.encode("utf-16"),
    b'<?xml version="1.0" encoding="UTF-7"?>+ADwAIQ-DOCTYPE x+AD4-<rss/>',
    b"<rss>" + b"<a>" * 50 + b"</a>" * 50 + b"</rss>",
    b"<rss>" + b"<a/>" * (t.MAX_ELEMENTS + 1) + b"</rss>",
    b"<rss>", b"", b"not xml", b"\x00<rss/>", b"\xff\xfe\xfa", b"<rss>&undefined;</rss>",
])
def test_entities_depth_and_size_are_refused_while_reading(body):
    assert fault(t.parse_xml, body).kind == "format"


@pytest.mark.parametrize("body", [b"<html><body>Sign in</body></html>", b"<rss/>"])
def test_a_page_that_is_not_an_indexer_is_not_an_empty_answer(body):
    root = t.parse_xml(body)
    assert fault(t.parse_items, root, "http://x:1").kind == "format"
    assert fault(t.parse_caps, root).kind == "format"


# ---------------------------------------------------------------- capabilities

def caps(searching: str):
    return t.parse_caps(t.parse_xml(xml(f"<caps><searching>{searching}</searching></caps>")))


def test_only_modes_and_parameters_the_indexer_lists_are_used():
    full = caps('<search available="yes" supportedParams="q"/>'
                '<tv-search available="yes" supportedParams="q,season,ep,tvdbid"/>'
                '<movie-search available="yes" supportedParams="q,imdbid"/><audio-search available="yes"/>')
    assert t.queries(full, "Show S01E02", ("Show", 1, 2)) == [{"t": "tvsearch", "q": "Show", "season": "1", "ep": "2"}]
    assert t.queries(full, "a film") == [{"t": "search", "q": "a film"}]
    assert t.queries(full, "tt1254207", None, "tt1254207") == [{"t": "movie", "imdbid": "1254207"}]
    plain = caps('<search available="yes" supportedParams="q"/><tv-search available="no" supportedParams="q,season,ep"/>')
    assert t.queries(plain, "Show S01E02", ("Show", 1, 2)) == [{"t": "search", "q": "Show S01E02"}]
    assert t.queries(plain, "tt1254207", None, "tt1254207") == []
    films = caps('<search available="no"/><movie-search available="yes" supportedParams="q"/>')
    assert t.queries(films, "a film") == [{"t": "movie", "q": "a film"}]


@pytest.mark.parametrize("typed, asked", [
    ("Lantern Harbour (2008)", "Lantern Harbour 2008"), ("Lantern Harbour 2008", "Lantern Harbour 2008"),
    ("Lantern Harbour (Live) (1999)", "Lantern Harbour (Live) 1999"), ("Room (3008)", "Room (3008)")])
def test_a_year_in_brackets_is_asked_for_as_releases_write_it(typed, asked):
    """Seen with a real Prowlarr 3.2.1: it passes the brackets on, and release names do not have them."""
    words, film = {"modes": {"search": ["q"]}}, {"modes": {"movie": ["q"]}}
    assert t.queries(words, typed) == [{"t": "search", "q": asked}]
    assert t.queries(film, typed) == [{"t": "movie", "q": asked}]
    shows = {"modes": {"tvsearch": ["q", "season", "ep"]}}
    assert t.queries(shows, typed + " S01E02", (typed, 1, 2)) == [{"t": "tvsearch", "q": asked, "season": "1", "ep": "2"}]


# ---------------------------------------------------------------- results

def test_usenet_console_pc_and_adult_results_are_left_out():
    def category(number):
        return f'<category>{number}</category>'
    found = rows(item("Film", category(2040)) + item("Console", category(1010)) + item("Program", category(4000))
                 + item("Adult", category(6000)) + item("Adult by attr", "", f'<torznab:attr name="category" value="6010"/>'
                                                        f'<torznab:attr name="infohash" value="{HASH}"/>')
                 + item("Usenet", '<enclosure url="http://127.0.0.1:9117/x" type="application/x-nzb"/>')
                 + item("Usenet link", "<link>http://127.0.0.1:9117/a.nzb?k=1</link>"))
    assert [one.title for one in found] == ["Film"]


def test_a_magnet_gives_its_infohash_and_only_valid_trackers():
    magnet = (f"magnet:?xt=urn:btih:{HASH.upper()}&amp;tr=https%3A%2F%2Ftracker.example.org%2Fannounce"
              "&amp;tr=http%3A%2F%2F127.0.0.1%2Fannounce&amp;tr=javascript%3Aalert(1)")
    [one] = rows(item(attrs=f'<torznab:attr name="magneturl" value="{magnet}"/>'))
    assert one.digest == HASH and one.trackers == ("https://tracker.example.org/announce",)


@pytest.mark.parametrize("url,kept", [
    ("http://127.0.0.1:9117/dl/x?jackett_apikey=k&amp;path=p", "/dl/x?jackett_apikey=k&path=p"),
    ("http://127.0.0.1:9118/dl/x", None), ("https://127.0.0.1:9117/dl/x", None), ("http://example.org/x.torrent", None),
    ("http://u:p@127.0.0.1:9117/x", None), ("file:///etc/passwd", None), ("//127.0.0.1:9117/x", None),
])
def test_only_a_torrent_link_served_by_the_indexer_itself_is_kept(url, kept):
    found = rows(item(attrs="", extra=f'<enclosure url="{url}" type="application/x-bittorrent" length="7"/>'))
    assert [one.link for one in found] == ([kept] if kept else [])
    assert all("apikey" not in repr(one) for one in found)


def test_titles_are_one_bounded_line_and_numbers_are_checked():
    [one] = rows(item("&lt;b&gt;Film&#10;two\u202e" + "x" * 500, "<size>12</size>",
                      f'<torznab:attr name="infohash" value="{HASH}"/><torznab:attr name="seeders" value="-5"/>'))
    assert one.title.startswith("<b>Film two") and len(one.title) <= 200 and "\u202e" not in one.title
    assert one.seeders is None and one.size == 12


def test_the_most_shared_results_are_kept_from_a_long_answer():
    many = "".join(item(f"Film {n}", "", f'<torznab:attr name="infohash" value="{n:040x}"/>'
                        f'<torznab:attr name="seeders" value="{n}"/>') for n in range(300))
    found = rows(many)
    assert len(found) == t.MAX_ROWS and found[0].seeders == 299


# ---------------------------------------------------------------- .torrent files

def test_a_file_comes_from_the_indexer_and_a_redirect_only_counts_as_a_magnet(server):
    def fetch():
        return t.fetch_torrent(server.address, "/dl?apikey=" + KEY, lambda: False, time.monotonic() + 3)
    server.reply = send(200, b"d4:infode")
    assert fetch() == b"d4:infode"
    server.reply = send(302, Location=f"magnet:?xt=urn:btih:{HASH}&dn=x")
    assert fetch() == HASH
    server.reply = send(302, Location="http://127.0.0.1/other.torrent")
    assert fault(fetch).kind == "moved"
    server.reply = send(302, Location="magnet:?dn=none")
    assert fault(fetch).kind == "moved"
    assert len(server.seen) == 4
