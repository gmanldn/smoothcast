"""Opt-in unverified Torznab results (Refs #9754); fake indexer, no live endpoints."""
import http.server
import json
import threading

import pytest

import portal
import torznab_search
import torznab_settings
from test_portal import PIN, PortalRig, decode
from torznab_enrollment import Enrollment, Registry
from torznab_transport import LocalEndpoint

KEY = "k" * 32
CAPS = (b'<caps><searching><search available="yes" supportedParams="q"/></searching>'
        b'<categories><category id="2000" name="Movies"/><category id="6000" name="XXX"/></categories></caps>')


def item(digit, title, category="2000", extra=""):
    attr = f'<torznab:attr name="category" value="{category}"/>' if category else ""
    return (f'<item><title>{title}</title><size>1048576</size>'
            f'<guid>http://127.0.0.1/dl?apikey={KEY}</guid><link>http://127.0.0.1/dl?apikey={KEY}</link>'
            f'<torznab:attr name="infohash" value="{digit * 40}"/>'
            f'<torznab:attr name="magneturl" value="magnet:?apikey={KEY}"/>'
            f'<torznab:attr name="seeders" value="7"/>{attr}{extra}</item>')


def feed(*items):
    return ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            + "".join(items) + "</channel></rss>").encode()


@pytest.fixture(autouse=True)
def fresh_memory():
    torznab_search._recent.clear()
    torznab_search._cooling.clear()
    yield
    torznab_search._recent.clear()
    torznab_search._cooling.clear()


@pytest.fixture
def indexer():
    state = {"caps": CAPS, "feed": feed(item("a", "Home video")), "paths": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["paths"].append(self.path)
            body = state["caps"] if "t=caps" in self.path else state["feed"]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state["port"] = server.server_address[1]
    yield state
    server.shutdown()
    server.server_close()
    thread.join(5)


def enrolled(path, port):
    registry = Registry(path / "private-torznab" / "endpoints.json")
    registry.replace((Enrollment(LocalEndpoint("prowlarr", "3", port, KEY), True),))
    return registry


def search(registry, q="home video"):
    return torznab_settings.unverified_results({"action": "search", "q": q}, registry)


def test_off_by_default_contacts_nothing(tmp_path, indexer):
    registry = enrolled(tmp_path, indexer["port"])
    assert torznab_settings.snapshot(registry)["show_unverified"] is False
    assert search(registry) == {"enabled": False, "unverified": [], "complete": True}
    assert indexer["paths"] == []


@pytest.mark.parametrize("content", [b"", b"[]", b'{"show_unverified": 1.5}', b"not json"])
def test_an_odd_switch_file_reads_as_off(tmp_path, indexer, content):
    registry = enrolled(tmp_path, indexer["port"])
    registry.set_show_unverified(True)
    registry.path.with_name("show-unverified.json").write_bytes(content)
    assert registry.show_unverified() is False


def test_on_lists_marked_rows_without_links_or_keys(tmp_path, indexer):
    registry = enrolled(tmp_path, indexer["port"])
    torznab_settings.set_unverified({"action": "unverified", "enabled": True}, registry)
    reply = search(registry)
    assert reply["unverified"] == [{"id": "a" * 40, "title": "Home video", "size": 1048576,
                                    "seeders": 7, "unverified": True}]
    assert KEY not in json.dumps(reply)
    assert len(indexer["paths"]) == 2 and "cat=2000" in indexer["paths"][1]
    assert search(registry) == reply and len(indexer["paths"]) == 2   # politeness: reused


def test_only_media_categories_are_listed_and_text_is_bounded(tmp_path, indexer):
    registry = enrolled(tmp_path, indexer["port"])
    registry.set_show_unverified(True)
    refused = [item("1", "adult", "6000"), item("2", "software", "4000"), item("3", "game", "1000"),
               item("4", "none", ""), item("5", "own label only", "100001"),
               item("6", "mixed", "2000", '<torznab:attr name="category" value="6010"/>')]
    indexer["feed"] = feed(*refused, item("b", "\u202e" + "x" * 500))
    assert [(r["id"], r["title"]) for r in search(registry)["unverified"]] == [("b" * 40, "x" * 200)]
    many = feed(*(item("c", "t").replace("c" * 40, f"{n:040x}") for n in range(80)))
    indexer["feed"] = many
    assert len(search(registry, "another search")["unverified"]) == torznab_search.MAX_UNVERIFIED


def test_an_indexer_without_media_categories_is_not_searched(tmp_path, indexer):
    registry = enrolled(tmp_path, indexer["port"])
    registry.set_show_unverified(True)
    indexer["caps"] = CAPS.replace(b'<category id="2000" name="Movies"/>', b"")
    assert search(registry) == {"enabled": True, "unverified": [], "complete": False}
    assert len(indexer["paths"]) == 1


def test_a_failing_indexer_is_left_alone(tmp_path, indexer):
    registry = enrolled(tmp_path, indexer["port"])
    registry.set_show_unverified(True)
    indexer["feed"] = b"<not a feed"
    assert search(registry)["complete"] is False
    asked = len(indexer["paths"])
    assert search(registry)["complete"] is False and len(indexer["paths"]) == asked


def test_guests_can_neither_turn_it_on_nor_read_rows(tmp_path, monkeypatch, indexer):
    import torznab_enrollment
    monkeypatch.setattr(torznab_enrollment.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(portal.magnet_sources.paths, "state_dir", lambda: tmp_path)
    registry = enrolled(tmp_path, indexer["port"])
    rig = PortalRig()
    try:
        host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")

        def post(body, token, csrf):
            return rig.request("POST", "/api/settings/torznab", body, cookie=f"sc_portal_session={token}",
                               csrf=csrf, origin=f"http://{rig.host}")

        turn_on = {"action": "unverified", "enabled": True}
        assert post(turn_on, guest_token, guest_csrf)[0] == 403 and not registry.show_unverified()
        assert post(turn_on, host_token, host_csrf)[0] == 200 and registry.show_unverified()
        query = {"action": "search", "q": "home video"}
        assert len(decode(post(query, host_token, host_csrf)[1])["unverified"]) == 1
        refused = post(query, guest_token, guest_csrf)
        assert refused[0] == 403 and b"Home video" not in refused[1]
    finally:
        rig.server.shutdown()
        rig.server.server_close()
