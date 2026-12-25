"""Torznab against what real Jackett and Prowlarr actually send (Refs #9659).

The files in ``fixtures/torznab_real`` were captured from the official Jackett
and Prowlarr releases with the Internet Archive indexer configured, then cut to
two results and stripped of keys. They pin the shapes real apps use, so a
change that only passes against hand-written stand-ins is caught here.
"""
from __future__ import annotations

import http.server
import io
import threading
import time
from pathlib import Path

import pytest

import torznab_admin
import torznab_caps
import torznab_search
import torznab_settings as ts
from torznab_enrollment import Registry
import torznab_transport
from torznab_transport import LocalEndpoint, RequestFailed

REAL = Path(__file__).parent / "fixtures" / "torznab_real"
KEY = "Fixture" + "0123456789abcdef"


def real(name: str) -> bytes:
    return (REAL / name).read_bytes()


@pytest.mark.parametrize("app", ["jackett", "prowlarr"])
def test_real_capability_documents_are_understood(app):
    raw = real(f"{app}_caps.xml")
    caps = torznab_caps.parse(raw)
    assert caps.supports("search", "q") and caps.supports("tv-search", "season")
    detail = torznab_caps.describe(raw)
    assert detail["server"] == app.capitalize() and detail["version"] == ""     # neither app sends a version
    assert detail["limit_max"] == 100 and detail["limit_default"] == 100 and detail["text_search"] is True
    assert [mode["mode"] for mode in detail["modes"]] == ["search", "tv-search", "movie-search", "audio-search", "book-search"]
    assert detail["category_count"] == 18 and {"id": 2000, "name": "Movies", "subs": 0} in detail["categories"]
    assert b"music-search" in raw                                               # an extra mode both apps send is ignored


def test_real_error_documents_are_told_apart():
    assert torznab_caps.describe(real("jackett_error_100.xml")) == {"kind": "error", "code": 100}
    assert torznab_caps.describe(real("jackett_error_201.xml")) == {"kind": "error", "code": 201}
    for name in ("jackett_error_100.xml", "jackett_error_201.xml"):
        with pytest.raises(ValueError):
            torznab_caps.parse(real(name))


@pytest.mark.parametrize("app,hashes", [
    ("jackett", 2), ("prowlarr", 2),
])
def test_a_real_result_page_yields_only_fingerprints(app, hashes):
    raw = real(f"{app}_page.xml")
    assert b"apikey=" in raw and b"127.0.0.1" in raw            # real pages carry the app's own key in their links
    found, complete = torznab_search.parse_page(raw, 0)
    assert len(found) == hashes and complete is True             # two results, fewer than a page: finished
    assert all(len(digest) == 40 and digest == digest.lower() and digest.isalnum() for digest in found)
    assert "apikey" not in repr(found) and "127.0.0.1" not in repr(found)


@pytest.mark.parametrize("app", ["jackett", "prowlarr"])
def test_a_real_empty_page_means_finished_not_failed(app):
    assert torznab_search.parse_page(real(f"{app}_empty.xml"), 50) == ((), True)
    assert torznab_search.parse_page(real(f"{app}_empty.xml"), 0) == ((), True)


def test_a_real_search_keeps_only_what_the_catalogue_already_lists():
    pages = {"0": real("prowlarr_page.xml")}
    listed, _ = torznab_search.parse_page(pages["0"], 0)

    def fetch(params, max_bytes, cancelled, deadline):
        return real("prowlarr_caps.xml") if params == {"t": "caps"} else pages[params["offset"]]

    result = torznab_search.search("sintel", fetch, {listed[0], "f" * 40}, lambda: False, time.monotonic() + 5)
    assert result.hashes == (listed[0],) and result.complete is True
    nothing = torznab_search.search("sintel", fetch, set(), lambda: False, time.monotonic() + 5)
    assert nothing.hashes == () and nothing.complete is True


def _page_of(count: int) -> bytes:
    """A real Prowlarr page widened to ``count`` results, each with its own fingerprint."""
    raw = real("prowlarr_page.xml").decode()
    head, rest = raw.split("<item>", 1)
    first = "<item>" + rest.split("</item>", 1)[0] + "</item>"
    tail = raw.rsplit("</item>", 1)[1]
    original = "5301d943b64fa79bc6e1ab36fae18dec67995bfb"
    assert original in first
    return (head + "".join(first.replace(original, f"{n:040x}") for n in range(1, count + 1)) + tail).encode()


def test_an_app_that_ignores_the_asked_page_size_is_still_read():
    """Real Prowlarr answers limit=50 with up to 100 results, then nothing at offset 50."""
    asked = []

    def fetch(params, max_bytes, cancelled, deadline):
        asked.append(params.get("offset"))
        if params == {"t": "caps"}:
            return real("prowlarr_caps.xml")
        return _page_of(100) if params["offset"] == "0" else real("prowlarr_empty.xml")

    hashes, complete = torznab_search.parse_page(_page_of(100), 0)
    assert len(hashes) == 100 and complete is False
    wanted = {f"{n:040x}" for n in (1, 50, 51, 100)}
    result = torznab_search.search("big buck bunny", fetch, wanted, lambda: False, time.monotonic() + 5)
    assert set(result.hashes) == wanted and result.complete is True and asked == [None, "0", "50"]
    with pytest.raises(ValueError, match="Oversized"):
        torznab_search.parse_page(_page_of(torznab_search.MAX_ITEMS + 1), 0)


def test_a_full_real_sized_page_fits_the_byte_and_element_limits():
    page = _page_of(100)
    assert len(page) < torznab_search.MAX_BYTES / 2                      # about 150 KiB, as measured on Prowlarr
    padded = page.replace(b"<description />", b"<description>" + b"x" * 2500 + b"</description>")
    assert 256 * 1024 < len(padded) < torznab_search.MAX_BYTES           # wordy indexers no longer lose the page
    assert len(torznab_search.parse_page(padded, 0)[0]) == 100
    LocalEndpoint("prowlarr", "1", 9696, KEY)._target({"t": "caps"})
    with pytest.raises(ValueError):
        LocalEndpoint("prowlarr", "1", 9696, KEY).fetch({"t": "caps"}, torznab_search.MAX_BYTES + 1, lambda: False, 0)


# ----------------------------------------------------- a slow but honest app

class _App(http.server.BaseHTTPRequestHandler):
    delay = 0.0
    status = 200
    body = b""

    def log_message(self, *args):
        pass

    def do_GET(self):
        time.sleep(type(self).delay)
        try:
            self.send_response(type(self).status)
            self.send_header("Content-Length", str(len(type(self).body)))
            self.end_headers()
            self.wfile.write(type(self).body)
        except OSError:
            pass                      # the caller gave up first


@pytest.fixture
def app():
    handler = type("Handler", (_App,), {})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    handler.port = server.server_address[1]
    yield handler
    server.shutdown()
    server.server_close()
    thread.join(5)


def test_an_app_that_takes_seconds_to_start_answering_is_still_heard(app):
    app.delay, app.body = 2.6, real("prowlarr_caps.xml")       # over the old two-second wait
    endpoint = LocalEndpoint("prowlarr", "1", app.port, KEY)
    began = time.monotonic()
    raw = endpoint.fetch({"t": "caps"}, torznab_caps.MAX_BYTES, lambda: False, time.monotonic() + 8)
    assert raw == app.body and 2.5 <= time.monotonic() - began < 6


def test_the_deadline_still_ends_a_wait_on_a_slow_app(app):
    app.delay, app.body = 4.0, real("prowlarr_caps.xml")
    endpoint = LocalEndpoint("prowlarr", "1", app.port, KEY)
    began = time.monotonic()
    with pytest.raises(RequestFailed) as stopped:
        endpoint.fetch({"t": "caps"}, torznab_caps.MAX_BYTES, lambda: False, time.monotonic() + 1.0)
    assert time.monotonic() - began < 2.5 and stopped.value.stage == "request" and stopped.value.status == 0


def test_cancelling_still_ends_a_wait_on_a_slow_app_at_once(app):
    app.delay, app.body = 4.0, real("prowlarr_caps.xml")
    endpoint = LocalEndpoint("prowlarr", "1", app.port, KEY)
    began = time.monotonic()
    with pytest.raises(RequestFailed):
        endpoint.fetch({"t": "caps"}, torznab_caps.MAX_BYTES, lambda: time.monotonic() - began > 0.5,
                       time.monotonic() + 30)
    assert time.monotonic() - began < 2.0


def test_cancelling_ends_the_wait_where_shutdown_does_not_wake_a_read(app, monkeypatch):
    monkeypatch.setattr(torznab_transport, "_interrupt", lambda _wire: None)   # as on Windows
    app.delay, app.body = 4.0, real("prowlarr_caps.xml")
    endpoint = LocalEndpoint("prowlarr", "1", app.port, KEY)
    began = time.monotonic()
    with pytest.raises(RequestFailed):
        endpoint.fetch({"t": "caps"}, torznab_caps.MAX_BYTES, lambda: time.monotonic() - began > 0.5,
                       time.monotonic() + 30)
    assert time.monotonic() - began < 2.0


# ------------------------------------------- the connection test, real replies

@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path / "private-torznab" / "endpoints.json")


def _connect(registry, service, indexer, port):
    request = {"service": service, "indexer": indexer, "port": port}
    ts.apply({"action": "enrol", **request, "api_key": KEY}, registry)
    return {"action": "test", **request}


def test_connection_test_says_when_the_app_knows_the_indexer_but_it_is_not_set_up(app, registry):
    app.body = real("jackett_error_201.xml")
    result = ts.check(_connect(registry, "jackett", "internetarchive", app.port), registry)
    assert result["ok"] is False and result["state"] == "not_configured"
    assert "not set up there yet" in result["message"] and "Indexer is not configured" not in result["message"]


def test_connection_test_says_when_jackett_has_no_indexer_by_that_name(app, registry):
    app.status = 500                                            # what Jackett really sends for an unknown name
    result = ts.check(_connect(registry, "jackett", "nosuchthing", app.port), registry)
    assert result["state"] == "wrong_indexer" and "Jackett has no indexer with that name" in result["message"]
    other = ts.check(_connect(registry, "prowlarr", "4", app.port), registry)
    assert other["state"] == "refused" and "status 500" in other["message"]   # only Jackett means that by 500


def test_connection_test_reads_a_real_refused_key_and_a_real_ready_reply(app, registry):
    request = _connect(registry, "jackett", "internetarchive", app.port)
    app.body = real("jackett_error_100.xml")                    # Jackett answers a wrong key with 200 and this
    assert ts.check(request, registry)["state"] == "key_refused"
    app.body = real("jackett_caps.xml")
    ready = ts.check(request, registry)
    assert ready["ok"] is True and ready["detail"]["server"] == "Jackett" and ready["detail"]["category_count"] == 18


def test_connection_test_names_an_app_that_answers_too_slowly(app, registry):
    app.delay, app.body = 3.0, real("prowlarr_caps.xml")
    result = ts.check(_connect(registry, "prowlarr", "1", app.port), registry, seconds=0.6)
    assert result["state"] == "slow" and "did not answer within" in result["message"]


# ----------------------------------------------------------- terminal parity

def test_the_terminal_command_can_test_a_connection_and_changes_nothing(app, registry):
    app.body = real("prowlarr_caps.xml")
    _connect(registry, "prowlarr", "1", app.port)
    before = registry.path.read_bytes()
    out, err = io.StringIO(), io.StringIO()
    code = torznab_admin.main(["test", "prowlarr", "1", str(app.port)], registry=registry, out=out, err=err)
    assert code == 0 and '"state": "reachable"' in out.getvalue() and '"categories": 18' in out.getvalue()
    assert KEY not in out.getvalue() + err.getvalue() and registry.path.read_bytes() == before
    app.status = 401
    out = io.StringIO()
    assert torznab_admin.main(["test", "prowlarr", "1", str(app.port)], registry=registry, out=out, err=err) == 2
    assert '"state": "key_refused"' in out.getvalue()
    assert torznab_admin.main(["test", "prowlarr", "9", str(app.port)], registry=registry, out=out, err=err) == 1
