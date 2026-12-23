"""Fixed catalogue transport: hermetic security and cross-platform adapter tests."""
import socket
import time
from urllib.parse import urlencode

import pytest

import catalogue_https as transport
import link_acquisition as acquisition

APPLE = "https://itunes.apple.com/search?" + urlencode(
    {"term": "Deadpool", "media": "movie", "entity": "movie", "limit": 50})


@pytest.mark.parametrize("url", [
    "http://itunes.apple.com/search?term=Film",
    "https://127.0.0.1/search?q=Film",
    "https://itunes.apple.com.evil.example/search?q=Film",
    "https://user@itunes.apple.com/search?q=Film",
    "https://api.tvmaze.com:443/search/shows?q=Film",
    "https://api.tvmaze.com/search/shows?q=https%3A%2F%2Fprivate",
    "https://api.tvmaze.com/search/shows?q=Film&q=Other",
    "https://api.tvmaze.com/search/shows?q=Film&redirect=1",
    "https://www.wikidata.org/w/api.php?action=edit",
    "https://api.tvmaze.com/search/shows?q=Film#fragment",
])
def test_unapproved_endpoints_rejected_before_connection(monkeypatch, url):
    monkeypatch.setattr(transport, "_PinnedHTTPS",
                        lambda *a: pytest.fail("must not connect"))
    with pytest.raises(ValueError):
        transport.fetch_json(url, lambda: False, time.monotonic() + 10)


def test_exact_routes():
    assert transport.endpoint(APPLE)[0] == "itunes.apple.com"
    assert transport.endpoint("https://api.tvmaze.com/shows/10/episodebynumber?season=2&number=3")[0] == "api.tvmaze.com"
    url = "https://www.wikidata.org/w/api.php?" + urlencode(
        {"format": "json", "action": "wbgetentities", "ids": "Q1|Q2",
         "props": "claims|labels|aliases", "languages": "en"})
    assert transport.endpoint(url)[0] == "www.wikidata.org"


def test_dns_rebinding_mixed_answers_refused(monkeypatch):
    from link_egress import resolve_public
    def resolver(*a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(transport, "resolve_public",
                        lambda h, p: resolve_public(h, p, resolver=resolver))
    monkeypatch.setattr(transport.socket, "socket", lambda *a: pytest.fail("private DNS answer"))
    with pytest.raises(PermissionError):
        transport.fetch_json(APPLE, lambda: False, time.monotonic() + 10)


@pytest.mark.parametrize("status, headers, payload, error", [
    (200, {}, b'{"results":[]}', None),
    (302, {"Location": "https://127.0.0.1/"}, b"", OSError),
    (200, {"Content-Length": "9999999"}, b"", ValueError),
    (200, {"Content-Encoding": "gzip"}, b"", ValueError),
    (200, {}, b"x" * (transport.MAX_BYTES + 1), ValueError),
])
def test_response_is_bounded_no_redirect(monkeypatch, status, headers, payload, error):
    import io
    calls = []
    class Response(io.BytesIO):
        def getheader(self, key, default=None):
            return headers.get(key, default)
    class Connection:
        sock = type("Sock", (), {"settimeout": lambda self, value: None})()
        def connect(self):
            pass
        def request(self, method, target, headers):
            calls.append((method, target, headers))
        def getresponse(self):
            response = Response(payload)
            response.status = status
            return response
        def close(self):
            calls.append("closed")
    monkeypatch.setattr(transport, "_PinnedHTTPS", lambda *a: Connection())
    if error:
        with pytest.raises(error):
            transport.fetch_json(APPLE, lambda: False, time.monotonic() + 10)
    else:
        assert transport.fetch_json(APPLE, lambda: False, time.monotonic() + 10) == {"results": []}
    assert len(calls) == 2 and calls[-1] == "closed"
    assert calls[0][0] == "GET"


def test_native_title_lookup_without_launcher_preserves_guest_gates(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    provider = acquisition.CommandProvider(())
    provider.launcher = ""
    provider.archive_curl = None
    calls = []
    def fetch(url, cancelled, deadline):
        calls.append(transport.endpoint(url))
        return {"results": [{"kind": "feature-movie", "trackName": "Deadpool",
                             "releaseDate": "2016-02-12", "trackTimeMillis": 6480000}]}
    monkeypatch.setattr(transport, "fetch_json", fetch)
    assert provider.title_duration(("film", "deadpool", 2016, 0), lambda: False) == 6480
    assert len(calls) == 1
    assert not provider.search_available() and not provider.magnet_search_available()
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "/explicit/policy")
    assert provider.title_duration(("film", "deadpool", 2016, 0), lambda: False) is None
    assert len(calls) == 1


def test_connect_pins_checked_ip_and_original_tls_hostname(monkeypatch):
    calls = []
    class Sock:
        def settimeout(self, seconds):
            assert 0 < seconds <= 3
        def connect(self, addr):
            calls.append(("connect", addr))
        def close(self):
            calls.append("close")
    monkeypatch.setattr(transport, "resolve_public",
                        lambda host, port: [(socket.AF_INET, "8.8.8.8")])
    sock = Sock()
    connection = transport._PinnedHTTPS("itunes.apple.com", time.monotonic() + 10, lambda: False)
    class Context:
        def wrap_socket(self, raw, *, server_hostname):
            assert raw is sock
            calls.append(("tls", server_hostname))
            return raw
    connection._context = Context()
    monkeypatch.setattr(transport.socket, "socket", lambda family, kind: sock)
    connection.connect()
    assert calls == [("connect", ("8.8.8.8", 443)), ("tls", "itunes.apple.com")]
    connection.close()


def test_cancelled_request_never_resolves_dns(monkeypatch):
    monkeypatch.setattr(transport, "resolve_public",
                        lambda *a: pytest.fail("cancelled request performed DNS"))
    with pytest.raises(TimeoutError):
        transport.fetch_json(APPLE, lambda: True, time.monotonic() + 10)


def test_find_ebook_endpoint_is_narrow_and_read_only():
    params = {"term": "Example", "media": "ebook", "entity": "ebook",
              "limit": 50, "country": "GB"}
    base = "https://itunes.apple.com/search?"
    assert transport.endpoint(base + urlencode(params))[0] == "itunes.apple.com"
    for patch in ({"entity": "song"}, {"media": "music"}, {"limit": 51},
                  {"country": "XX"}, {"term": "https://private"}, {"callback": "x"}):
        with pytest.raises(ValueError):
            transport.endpoint(base + urlencode({**params, **patch}))


@pytest.mark.parametrize("headers,payload,error", [
    (b"Content-Length: 9999999\r\n", b'{"results":[]}', ValueError),
    (b"Content-Length: 20\r\n", b'{"results":[]}', OSError),
    (b"Content-Length: 14\r\n", b'{"results":[]}', None),
    (b"Transfer-Encoding: chunked\r\n", b'e\r\n{"results":[]}\r\n0\r\n\r\n', None),
    (b"Transfer-Encoding: chunked\r\n", b'e\r\n{"results":[]}\r\n', OSError),
    (b"Transfer-Encoding: chunked\r\nContent-Length: 14\r\n",
     b'e\r\n{"results":[]}\r\n0\r\n\r\n', ValueError),
    (b"Transfer-Encoding: gzip\r\n", b'{"results":[]}', ValueError),
    (b"", b"[" * 10000 + b"0" + b"]" * 10000, ValueError),
])
def test_real_http_response_requires_complete_framing(monkeypatch, headers, payload, error):
    """Use the actual HTTPResponse parser, not a BytesIO response imitation."""
    import http.client
    import io

    class Wire:
        def makefile(self, *args, **kwargs):
            return io.BytesIO(b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + headers
                              + b"\r\n" + payload)

    closed = []

    class Connection:
        sock = type("Sock", (), {"settimeout": lambda self, value: None})()

        def connect(self):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            response = http.client.HTTPResponse(Wire())
            response.begin()
            return response

        def close(self):
            closed.append(True)

    monkeypatch.setattr(transport, "_PinnedHTTPS", lambda *args: Connection())
    if error is None:
        assert transport.fetch_json(APPLE, lambda: False, time.monotonic() + 10) == {"results": []}
    else:
        with pytest.raises(error):
            transport.fetch_json(APPLE, lambda: False, time.monotonic() + 10)
    assert closed == [True]
