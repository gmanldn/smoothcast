"""The owner's Torznab settings: routes, key privacy, connection test, the section and its map.

Refs #9585, #9184. Every network answer here comes from a stand-in on this
machine; no real indexer is contacted.
"""
from __future__ import annotations

import http.server
import os
import re
import shutil
import subprocess
import threading

import pytest

import magnet_settings_guide as guide
import magnet_settings_view
import portal
import torznab_caps
import torznab_settings as ts
import torznab_settings_view
from test_portal import PIN, PortalRig, decode
from torznab_enrollment import MAX_ENDPOINTS, Registry
from torznab_transport import LocalEndpoint, RequestFailed

KEY = "Fixture" + "0123456789abcdef"
OTHER = "Another" + "fedcba9876543210"
CAPS = (b'<?xml version="1.0" encoding="UTF-8"?><caps><server title="Prowlarr" version="1.24.3"/>'
        b'<limits max="100" default="50"/><searching><search available="yes" supportedParams="q"/>'
        b'<tv-search available="yes" supportedParams="q,season,ep"/><movie-search available="no" supportedParams="q"/>'
        b'</searching><categories><category id="2000" name="Movies"><subcat id="2010" name="Foreign"/></category>'
        b'<category id="5000" name="TV"/></categories></caps>')
NO_TEXT = CAPS.replace(b'<search available="yes"', b'<search available="no"')
ERROR_100 = b'<?xml version="1.0"?><error code="100" description="Invalid API Key"/>'
ERROR_203 = b'<?xml version="1.0"?><error code="203" description="Function not available"/>'


@pytest.fixture
def indexer():
    """A stand-in indexer app on this machine. ``state`` chooses what indexer 3 answers."""
    state = {"body": CAPS, "paths": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["paths"].append(self.path)
            body, code = state["body"], 200
            if not self.path.startswith("/3/api?"):
                body, code = b"", 404
            elif "apikey=" + KEY not in self.path:
                body, code = b"", 401
            self.send_response(code)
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


@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path / "private-torznab" / "endpoints.json")


def body(action="enrol", service="prowlarr", indexer="3", port=9696, **extra):
    return {"action": action, "service": service, "indexer": indexer, "port": port, **extra}


# ---------------------------------------------------------------- capabilities

def test_capability_detail_reads_server_limits_modes_and_categories():
    detail = torznab_caps.describe(CAPS)
    assert detail == {"kind": "caps", "server": "Prowlarr", "version": "1.24.3", "limit_max": 100,
                      "limit_default": 50, "text_search": True, "category_count": 2,
                      "modes": [{"mode": "search", "params": ["q"]},
                                {"mode": "tv-search", "params": ["ep", "q", "season"]}],
                      "categories": [{"id": 2000, "name": "Movies", "subs": 1}, {"id": 5000, "name": "TV", "subs": 0}]}
    assert torznab_caps.parse(CAPS).supports("search", "q")          # the original reader is unchanged


def test_capability_detail_reports_a_torznab_error_reply_by_number_only():
    assert torznab_caps.describe(ERROR_100) == {"kind": "error", "code": 100}
    assert torznab_caps.describe(b'<error code="x" description="y"/>') == {"kind": "error", "code": 0}
    with pytest.raises(ValueError):
        torznab_caps.parse(ERROR_100)                                 # still not a capability document


def test_capability_detail_bounds_and_cleans_what_an_indexer_says():
    many = b"".join(b'<category id="%d" name="C"/>' % n for n in range(1000, 1300))
    noisy = (b'<caps><server title="  A\tvery   ' + b"long " * 40 + b'name\n" version="9"/>'
             b'<limits max="99999999" default="-1"/><searching><search available="yes" supportedParams="q"/></searching>'
             b'<categories><category id="abc" name="skipped"/>' + many + b'</categories></caps>')
    detail = torznab_caps.describe(noisy)
    assert len(detail["server"]) == 60 and "\t" not in detail["server"] and "\n" not in detail["server"]
    assert detail["limit_max"] is None and detail["limit_default"] is None      # absurd numbers are not relayed
    assert len(detail["categories"]) == torznab_caps.MAX_CATEGORIES and detail["category_count"] == 301
    assert all(type(row["id"]) is int for row in detail["categories"])


@pytest.mark.parametrize("raw", [b"", b"<rss/>", b"<caps>", b'<!DOCTYPE x><caps/>', b"x" * (torznab_caps.MAX_BYTES + 1),
                                 b"<caps><searching/><searching/></caps>"])
def test_capability_detail_refuses_what_the_reader_refuses(raw):
    with pytest.raises(ValueError):
        torznab_caps.describe(raw)


# ------------------------------------------------------------------- transport

def test_a_failed_request_says_where_it_stopped_and_nothing_else(indexer):
    with pytest.raises(RequestFailed) as wrong_key:
        LocalEndpoint("prowlarr", "3", indexer["port"], OTHER).fetch({"t": "caps"}, 4096, lambda: False, 1e12)
    assert (wrong_key.value.stage, wrong_key.value.status) == ("status", 401)
    with pytest.raises(RequestFailed) as wrong_indexer:
        LocalEndpoint("prowlarr", "8", indexer["port"], KEY).fetch({"t": "caps"}, 4096, lambda: False, 1e12)
    assert (wrong_indexer.value.stage, wrong_indexer.value.status) == ("status", 404)
    for error in (wrong_key.value, wrong_indexer.value):
        assert isinstance(error, OSError) and str(error) == "Local Torznab request failed"
        assert OTHER not in repr(error) and KEY not in repr(error) and error.__cause__ is None


def test_a_request_to_a_closed_port_stops_at_connect(indexer):
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    with pytest.raises(RequestFailed) as failure:
        LocalEndpoint("jackett", "fixture", closed, KEY).fetch({"t": "caps"}, 4096, lambda: False, 1e12)
    assert failure.value.stage == "connect" and failure.value.status == 0


# ------------------------------------------------------------- saving, no network

def test_connect_change_key_switch_and_remove_never_touch_the_network(registry, indexer, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a settings change contacted the indexer")
    monkeypatch.setattr(LocalEndpoint, "fetch", refuse)
    port = indexer["port"]
    assert ts.snapshot(registry) == {"available": True, "endpoints": [], "limit": MAX_ENDPOINTS,
                                     "ports": {"prowlarr": 9696, "jackett": 9117}}
    saved = ts.apply(body(port=port, api_key=f"  {KEY}\n"), registry)          # pasted with stray spaces
    assert saved["endpoints"] == [{"service": "prowlarr", "indexer": "3", "port": port, "enabled": False}]
    assert registry.active() == ()                                           # off until a test passes
    assert ts.apply(body("enable", port=port), registry)["endpoints"][0]["enabled"] is True
    assert registry.active()[0].api_key == KEY
    assert ts.apply(body("disable", port=port), registry)["endpoints"][0]["enabled"] is False
    assert registry.read()[0].endpoint.api_key == KEY                           # a switch never touches the key
    assert ts.apply(body("enable", port=port), registry)["endpoints"][0]["enabled"] is True
    ts.apply(body("rotate", port=port, api_key=OTHER), registry)
    assert registry.active()[0].api_key == OTHER
    ts.apply(body(service="jackett", indexer="internetarchive", port=9117, api_key=KEY), registry)
    assert [row["service"] for row in ts.snapshot(registry)["endpoints"]] == ["prowlarr", "jackett"]
    assert ts.apply(body("remove", port=port), registry)["endpoints"] == [
        {"service": "jackett", "indexer": "internetarchive", "port": 9117, "enabled": False}]
    assert indexer["paths"] == []


def test_nothing_the_page_is_given_ever_holds_a_key(registry):
    ts.apply(body(api_key=KEY), registry)
    assert KEY not in repr(ts.snapshot(registry)) and "api_key" not in repr(ts.snapshot(registry))
    assert KEY not in repr(ts.apply(body("rotate", api_key=OTHER), registry))
    assert OTHER not in repr(ts.check(body("test"), registry, seconds=0.5))


@pytest.mark.parametrize("change,words", [
    ({"service": "bitmagnet"}, "Choose Prowlarr, Jackett or another Torznab app"),
    ({"port": 80}, "1024 to 65535"), ({"port": "9696"}, "1024 to 65535"), ({"port": True}, "1024 to 65535"),
    ({"indexer": "abc"}, "For Prowlarr, give the indexer's number"), ({"indexer": "0"}, "For Prowlarr"),
    ({"indexer": ""}, "For Prowlarr"), ({"indexer": None}, "For Prowlarr"),
    ({"service": "jackett", "indexer": "all"}, "combined \"all\" feed is not accepted"),
    ({"service": "jackett", "indexer": "../x"}, "For Jackett, give the indexer's short name"),
    ({"service": "jackett", "indexer": "Upper"}, "For Jackett"),
    ({"api_key": "too-short"}, "16 to 128 letters and digits"), ({"api_key": "has space " + KEY}, "16 to 128"),
    ({"api_key": None}, "16 to 128"), ({"api_key": KEY + "\r\nX: y"}, "16 to 128"),
    ({"action": "explode"}, "Choose what to do"), ({"action": "test"}, "Choose what to do"),
    ({"url": "elsewhere.example"}, "a field this setting does not take"),
])
def test_each_wrong_field_is_named_in_plain_words_and_nothing_is_saved(registry, change, words):
    request = {**body(api_key=KEY), **change}
    with pytest.raises(ValueError, match=re.escape(words)) as refusal:
        ts.apply(request, registry)
    typed = request.get("api_key")
    assert not isinstance(typed, str) or typed not in str(refusal.value)       # a mistyped key is never echoed
    assert registry.read() == ()


def test_duplicates_unknown_rows_and_the_ninth_indexer_are_refused_with_the_next_step(registry):
    for number in range(1, MAX_ENDPOINTS + 1):
        ts.apply(body(indexer=str(number), api_key=KEY), registry)
    with pytest.raises(ValueError, match="already connected. Use Change key"):
        ts.apply(body(indexer="1", api_key=OTHER), registry)
    with pytest.raises(ValueError, match="up to 8 indexers. Remove one first"):
        ts.apply(body(indexer="99", api_key=KEY), registry)
    for action in ("rotate", "enable", "disable", "remove"):
        with pytest.raises(ValueError, match="no longer in the list"):
            ts.apply(body(action, indexer="77", api_key=KEY), registry)
    assert len(registry.read()) == MAX_ENDPOINTS and registry.read()[0].endpoint.api_key == KEY


def test_an_unsafe_private_list_is_reported_not_treated_as_empty(registry):
    registry.path.parent.mkdir(mode=0o700)
    registry.path.write_text("{not json")
    registry.path.chmod(0o600)
    shown = ts.snapshot(registry)
    assert shown["available"] is False and shown["endpoints"] == [] and "could not be read safely" in shown["problem"]
    with pytest.raises(OSError):
        ts.check(body("test"), registry)


# -------------------------------------------------------------- connection test

def test_connection_test_reports_what_the_indexer_offers(registry, indexer):
    ts.apply(body(port=indexer["port"], api_key=KEY), registry)
    result = ts.check(body("test", port=indexer["port"]), registry)
    assert result["ok"] is True and result["state"] == "reachable" and "ready" in result["message"]
    assert result["detail"]["server"] == "Prowlarr" and result["detail"]["category_count"] == 2
    assert len(indexer["paths"]) == 1 and indexer["paths"][0].startswith("/3/api?t=caps&")   # one question, no search


@pytest.mark.parametrize("setup,state,words", [
    (dict(key=OTHER), "key_refused", "refused the saved key. Use Change key"),
    (dict(reply=ERROR_100), "key_refused", "refused the saved key"),
    (dict(reply=ERROR_203), "refused", "Torznab error 203"),
    (dict(indexer="8"), "wrong_indexer", "no indexer at this address"),
    (dict(reply=b"<html>hello</html>"), "not_torznab", "not with a Torznab capability reply"),
    (dict(reply=NO_TEXT), "no_text_search", "does not offer plain text search"),
])
def test_connection_test_names_each_way_it_can_fail(registry, indexer, setup, state, words):
    indexer["body"] = setup.get("reply", CAPS)
    number = setup.get("indexer", "3")
    ts.apply(body(indexer=number, port=indexer["port"], api_key=setup.get("key", KEY)), registry)
    result = ts.check(body("test", indexer=number, port=indexer["port"]), registry)
    assert result["ok"] is False and result["state"] == state and words in result["message"]
    assert KEY not in repr(result) and OTHER not in repr(result)
    assert "Invalid API Key" not in repr(result)                    # the indexer's own words are not relayed


def test_connection_test_on_a_closed_port_and_on_an_unknown_indexer(registry):
    ts.apply(body(port=1024, api_key=KEY), registry)
    result = ts.check(body("test", port=1024), registry, seconds=1.0)
    assert result["state"] == "unreachable" and "Nothing answered on port 1024 of this computer" in result["message"]
    with pytest.raises(ValueError, match="no longer in the list"):
        ts.check(body("test", indexer="5"), registry)


def test_connection_test_tests_a_switched_off_indexer_too(registry, indexer):
    ts.apply(body(port=indexer["port"], api_key=KEY), registry)
    ts.apply(body("disable", port=indexer["port"]), registry)
    assert ts.check(body("test", port=indexer["port"]), registry)["ok"] is True


# ----------------------------------------------------------------------- routes

@pytest.fixture
def rig(tmp_path, monkeypatch):
    import torznab_enrollment
    monkeypatch.setattr(torznab_enrollment.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(portal.magnet_sources.paths, "state_dir", lambda: tmp_path)
    made = PortalRig()
    yield made
    made.server.shutdown()
    made.server.server_close()


def test_the_routes_are_for_the_owner_only_and_never_return_a_key(rig, indexer, tmp_path):
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host, guest = f"sc_portal_session={host_token}", f"sc_portal_session={guest_token}"
    origin, path = f"http://{rig.host}", "/api/settings/torznab"
    port = indexer["port"]
    connect = body(port=port, api_key=KEY)
    replies = [rig.request("GET", path, cookie=guest), rig.request("GET", path),
               rig.request("POST", path, connect, cookie=guest, csrf=guest_csrf, origin=origin),
               rig.request("POST", path, connect, cookie=host, origin=origin),                 # no CSRF token
               rig.request("POST", path, connect, cookie=host, csrf=host_csrf, origin="http://elsewhere.example")]
    assert [reply[0] for reply in replies] == [403, 401, 403, 403, 403]
    assert decode(rig.request("GET", path, cookie=host)[1])["endpoints"] == [] and indexer["paths"] == []

    saved = rig.request("POST", path, connect, cookie=host, csrf=host_csrf, origin=origin)
    replies.append(saved)
    assert saved[0] == 200 and decode(saved[1])["endpoints"] == [
        {"service": "prowlarr", "indexer": "3", "port": port, "enabled": False}]
    assert indexer["paths"] == []                                                              # saving asked nothing
    tested = rig.request("POST", path, body("test", port=port), cookie=host, csrf=host_csrf, origin=origin)
    replies.append(tested)
    assert decode(tested[1])["test"]["state"] == "reachable" and len(indexer["paths"]) == 1
    for wrong, status in ((body(port=port, api_key="short"), 400), (body("rotate", indexer="9", port=port, api_key=OTHER), 400),
                          ({**connect, "note": OTHER}, 400), (body("test", indexer="9", port=port), 400)):
        replies.append(rig.request("POST", path, wrong, cookie=host, csrf=host_csrf, origin=origin))
        assert replies[-1][0] == status
    replies.append(rig.request("GET", path, cookie=host))
    replies.append(rig.request("GET", "/api/settings/magnets", cookie=host))
    for reply in replies:
        assert KEY.encode() not in reply[1] and OTHER.encode() not in reply[1] and b"api_key" not in reply[1]
    stored = tmp_path / "private-torznab" / "endpoints.json"
    if os.name == "posix":  # Windows reports 666 whatever is asked; the profile ACL protects it
        assert stored.stat().st_mode & 0o777 == 0o600 and stored.parent.stat().st_mode & 0o777 == 0o700


def test_the_api_document_lists_the_routes_as_owner_only_with_a_write_only_key():
    import api_spec
    assert api_spec.required_capability("/api/settings/torznab", "GET") == "room:host"
    assert api_spec.required_capability("/api/settings/torznab", "POST") == "room:host"
    schema = api_spec.SCHEMAS["TorznabSettings"]
    assert schema["additionalProperties"] is False and set(schema["properties"]["action"]["enum"]) == {*ts.ACTIONS, *ts.UNVERIFIED_ACTIONS}
    assert "never a key" in api_spec.dumps()


# ------------------------------------------------------------ the section and map

PANEL = magnet_settings_view.panel_html()
SECTION = torznab_settings_view.section_html()


def test_the_four_boxes_are_numbered_labelled_and_each_says_where_to_find_its_value():
    for control, label, facts in (
            ("torznabService", "1. App", ("Prowlarr", "Jackett")),
            ("torznabPort", "2. Port", ("9696", "9117", "Only this computer")),
            ("torznabIndexer", "3. Indexer number", ("just before /api", "Copy Torznab Feed", "follows /indexers/", "all is not accepted")),
            ("torznabKey", "4. API key", ("Settings, General, Security, API Key", "top right", "never shown again", "never sent to guests"))):
        help_id = re.search(rf'id="{control}"[^>]*aria-describedby="(\w+)"', SECTION).group(1)
        tip = re.search(rf'<span id="{help_id}" class="field-hint setting-tooltip" role="tooltip">(.*?)</span>', SECTION).group(1)
        assert tip.startswith("Why use it: ") and all(fact in tip for fact in facts), control
        assert f'<label class="host-setting" for="{control}"><strong' in SECTION and f">{label}</strong>" in SECTION


def test_the_key_box_is_write_only_and_the_section_says_what_the_indexer_may_do():
    key_box = re.search(r'<input id="torznabKey"[^>]*>', SECTION).group(0)
    assert 'type="password"' in key_box and 'autocomplete="off"' in key_box and "value=" not in key_box
    assert "do not add other titles" in SECTION and "searching never downloads anything" in SECTION
    assert "Only this computer is contacted" in SECTION and "its links are never followed" in SECTION
    assert "then ask the app straight away" in SECTION and "the indexer stays saved" in SECTION


def test_every_button_and_box_in_the_section_carries_a_why_tooltip():
    script = SECTION[SECTION.index("<script"):]
    markup = SECTION[:SECTION.index("<script")]
    for tag in re.findall(r"<(?:button|summary)[^>]*>", markup):
        assert 'title="Why use it: ' in tag, tag
    made = re.findall(r'button\("([^"]+)","([^"]+)"', script) + re.findall(r'button\(confirming===id\?"Confirm remove":"(Remove)","([^"]+)"', script)
    assert {name for name, _ in made} >= {"Test connection", "Change key", "Cancel", "Remove"}
    assert all(len(why) > 20 for _, why in made) and 'b.title="Why use it: "+why' in script
    assert 'e.enabled?"Turn off":"Turn on"' in script and "input.title=\"Why use it: " in script and 'save.title="Why use it: ' in script


def test_the_section_has_its_own_form_outside_the_magnet_form_and_no_outside_address():
    start, end = PANEL.index('<form id="magnetSettingsForm">'), PANEL.index("</form></section>")
    assert PANEL.index('<form id="torznabForm"') < start and PANEL.index('id="magnetGuide"') < PANEL.index('id="torznabSection"') < start
    assert "<form" not in PANEL[start + 10:end]                                   # still no nested form
    assert "http://" not in PANEL and "https://" not in SECTION and "//" not in re.sub(r"<script.*?</script>", "", SECTION, flags=re.S)


def test_the_map_names_every_part_with_purpose_use_and_what_it_is_not_for():
    names = [section.name for section in guide.SECTIONS]
    assert names == ["Your own indexer (Torznab)", "Torrent search links", "Trackers", "Lists and automatic search",
                     "Catalogues and peer discovery", "My trackers", "Order of use, as measured"]
    for section in guide.SECTIONS:
        assert section.tooltip.startswith("What it is for: ") and " Use it when: " in section.tooltip and " Not for: " in section.tooltip
        assert f'data-magnet-guide="{section.anchor}"' in PANEL and PANEL.count(f'id="{section.anchor}"') == 1
        target = re.search(rf'<h[56] id="{section.anchor}" tabindex="-1" title="([^"]+)">([^<]+)</h[56]>', PANEL)
        assert target and target.group(2) == section.name and target.group(1).startswith("What it is for: ")
    order = [PANEL.index(f'id="{section.anchor}"') for section in guide.SECTIONS]
    assert order == sorted(order)                                                 # the map reads in page order
    assert PANEL.count("<nav") == 0                                               # the page pins every nav to the top


def test_the_map_fails_loudly_if_a_section_heading_goes_missing_or_doubles():
    plain = "".join(section.heading for section in guide.SECTIONS)
    assert guide.decorate(plain).count('tabindex="-1"') == len(guide.SECTIONS) - 1   # the Torznab heading is the view's own
    with pytest.raises(ValueError, match="My trackers"):
        guide.decorate(plain.replace("<h6>My trackers</h6>", "<h6>Mine</h6>"))
    with pytest.raises(ValueError, match="Trackers"):
        guide.decorate(plain + "<h5>Trackers</h5>")


def test_existing_sections_and_their_controls_are_all_still_present():
    for kept in ("magnetSettingArchive", "magnetSettingWebtorrent", "magnetSettingBooks", "magnetSettingLimit",
                 "magnetSettingDht", "magnetSettingTrackers", "magnetTrackerTest", "magnetSettingHarvested",
                 "magnetListRows", "magnetManagedRows", "magnetSettingsSave", "magnetSettingsDefaults"):
        assert PANEL.count(f'id="{kept}"') == 1, kept
    for heading in ("Torrent search links", "Trackers", "Lists and automatic search", "Catalogues and peer discovery"):
        assert f">{heading}</h5>" in PANEL


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_page_script_parses_and_words_a_test_result(tmp_path):
    script = re.search(r'<script type="text/javascript">(.*?)</script>', SECTION, re.S).group(1)
    assert "innerHTML" not in script and "apikey=" not in script and "localStorage" not in script   # reads a pasted key, never writes one into an address
    words = script[script.index("function testWords"):script.index("function button")]
    harness = ('const MODES={"search":"text","tv-search":"TV","movie-search":"film","audio-search":"music","book-search":"book"};'
               + words + 'console.log(testWords({message:"Ready.",detail:{server:"Prowlarr",version:"1.2",'
               'modes:[{mode:"search"},{mode:"tv-search"},{mode:"odd"}],category_count:1,limit_max:100}}));'
               'console.log(testWords({message:"Refused."}))')
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.stdout.splitlines() == ["Ready. · Prowlarr 1.2 · Search types: text, TV, odd · 1 category · Up to 100 results a page",
                                       "Refused."] and out.stderr == ""
    whole = tmp_path / "section.js"
    whole.write_text(script, encoding="utf-8")
    assert subprocess.run(["node", "--check", str(whole)], capture_output=True, text=True, encoding="utf-8", timeout=30).stderr == ""


# ------------------------------------------------- other Torznab apps (Refs #9593)

@pytest.fixture
def other_app():
    """A stand-in for an app that publishes Torznab at /torznab/api, with or without a key."""
    state = {"key": "", "paths": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["paths"].append(self.path)
            ok = self.path.startswith("/torznab/api?") and (not state["key"] or "apikey=" + state["key"] in self.path)
            body = CAPS.replace(b"Prowlarr", b"bitmagnet") if ok else b""
            self.send_response(200 if ok else 401 if self.path.startswith("/torznab/api?") else 404)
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


def test_another_torznab_app_is_asked_at_its_name_then_api_with_or_without_a_key():
    keyless = LocalEndpoint("torznab", "torznab", 3333, "")
    assert keyless._target({"t": "caps"}) == "/torznab/api?t=caps"
    assert LocalEndpoint("torznab", "hydra_2", 5076, KEY)._target({"t": "caps"}) == f"/hydra_2/api?t=caps&apikey={KEY}"
    search = keyless._target({"t": "search", "q": "open film", "limit": "50", "offset": "0"})
    assert search == "/torznab/api?t=search&q=open+film&limit=50&offset=0" and "apikey" not in search


@pytest.mark.parametrize("service,indexer,key", [
    ("prowlarr", "3", ""), ("jackett", "fixture", ""),                 # only another app may be keyless
    ("torznab", "", ""), ("torznab", "a/b", ""), ("torznab", "../x", ""), ("torznab", "Upper", ""),
    ("torznab", "x?y=1", ""), ("torznab", "torznab", "short"), ("torznab", "torznab", "bad key " + KEY),
    ("torznab", "a" * 65, ""), ("newznab", "torznab", ""),
])
def test_another_torznab_app_still_fails_closed_on_anything_odd(service, indexer, key):
    with pytest.raises(ValueError, match="Invalid local Torznab enrollment"):
        LocalEndpoint(service, indexer, 3333, key)


def test_a_keyless_app_survives_a_restart_in_the_private_list(registry):
    ts.apply(body(service="torznab", indexer="torznab", port=3333, api_key=""), registry)
    ts.apply(body(service="torznab", indexer="hydra", port=5076, api_key=KEY), registry)
    again = Registry(registry.path).read()
    assert [(e.endpoint.service, e.endpoint.indexer, e.endpoint.port, e.endpoint.api_key) for e in again] == [
        ("torznab", "torznab", 3333, ""), ("torznab", "hydra", 5076, KEY)]
    assert ts.snapshot(registry)["endpoints"][0] == {"service": "torznab", "indexer": "torznab", "port": 3333, "enabled": False}
    ts.apply(body("rotate", service="torznab", indexer="hydra", port=5076, api_key=""), registry)   # the app dropped its key
    assert Registry(registry.path).read()[1].endpoint.api_key == ""


@pytest.mark.parametrize("change,words", [
    ({"indexer": "Tor Znab"}, "For another Torznab app, give the name that comes just before /api"),
    ({"indexer": ""}, "For another Torznab app"), ({"indexer": "a/b"}, "For another Torznab app"),
    ({"api_key": "short"}, "16 to 128 letters and digits"), ({"api_key": "   x  "}, "16 to 128"),
    ({"api_key": 5}, "16 to 128"),
])
def test_another_torznab_app_names_each_wrong_field(registry, change, words):
    with pytest.raises(ValueError, match=re.escape(words)):
        ts.apply({**body(service="torznab", indexer="torznab", port=3333, api_key=""), **change}, registry)
    assert registry.read() == ()


def test_prowlarr_and_jackett_still_need_a_key(registry):
    for service, indexer in (("prowlarr", "3"), ("jackett", "fixture")):
        for missing in ("", None):
            with pytest.raises(ValueError, match="16 to 128"):
                ts.apply(body(service=service, indexer=indexer, api_key=missing), registry)
    assert registry.read() == ()


def test_connection_test_of_a_keyless_app_and_of_one_that_wants_a_key(registry, other_app):
    port = other_app["port"]
    ts.apply(body(service="torznab", indexer="torznab", port=port, api_key=""), registry)
    result = ts.check(body("test", service="torznab", indexer="torznab", port=port), registry)
    assert result["ok"] is True and result["detail"]["server"] == "bitmagnet"
    assert other_app["paths"] == ["/torznab/api?t=caps"]                                # no key was invented
    other_app["key"] = KEY
    wanted = ts.check(body("test", service="torznab", indexer="torznab", port=port), registry)
    assert wanted["state"] == "key_refused" and "asked for a key and none is saved" in wanted["message"]
    ts.apply(body("rotate", service="torznab", indexer="torznab", port=port, api_key=KEY), registry)
    assert ts.check(body("test", service="torznab", indexer="torznab", port=port), registry)["ok"] is True
    ts.apply(body(service="torznab", indexer="elsewhere", port=port, api_key=""), registry)
    assert ts.check(body("test", service="torznab", indexer="elsewhere", port=port), registry)["state"] == "wrong_indexer"


def test_the_terminal_command_accepts_the_same_third_app(registry):
    import io
    import torznab_admin
    out, err = io.StringIO(), io.StringIO()
    assert torznab_admin.main(["enrol", "torznab", "torznab", "5076"], registry=registry,
                              read_key=lambda: KEY, out=out, err=err) == 0
    assert '"service": "torznab"' in out.getvalue() and KEY not in out.getvalue() + err.getvalue()
    assert registry.active()[0]._target({"t": "caps"}).startswith("/torznab/api?")


def test_the_api_document_lists_the_third_app():
    import api_spec
    assert api_spec.SCHEMAS["TorznabSettings"]["properties"]["service"]["enum"] == list(ts.SERVICES)


def test_the_section_offers_the_third_app_a_paste_box_and_one_connect_and_test_button():
    assert '<option value="torznab">Another Torznab app</option>' in SECTION
    box = re.search(r'<input id="torznabPaste"[^>]*>', SECTION).group(0)
    assert 'type="text"' in box and 'autocomplete="off"' in box and SECTION.index('id="torznabPaste"') < SECTION.index('id="torznabService"')
    tip = re.search(r'title="([^"]+)"', box).group(1)
    assert '<label for="torznabPaste"><strong>Quickest: paste the app\'s Torznab address</strong></label>' in SECTION
    for fact in ("Why use it: fills the four boxes", "copy its Torznab Url", "Copy Torznab Feed", "cleared at once",
                 "Nothing is saved or contacted until you press Connect and test"):
        assert fact in tip, fact
    assert ">Connect and test</button>" in SECTION and SECTION.count('<button type="submit"') == 1
    for hint in ("torznabPortHint", "torznabIndexerHint", "torznabKeyHint"):
        assert f'<small id="{hint}" class="field-hint"></small>' in SECTION
    for fact in ("NZBHydra2: 5076", "bitmagnet: 3333", "Running the app in Docker", "usually torznab",
                 "leave it empty only if the app has no key", "Publish the app's port to this computer"):
        assert fact in SECTION, fact


ADDRESSES = [
    ("localhost:9696/3/api", {"service": "prowlarr", "port": 9696, "indexer": "3"}),
    ("HTTP://127.0.0.1:9696/12/", {"service": "prowlarr", "port": 9696, "indexer": "12"}),
    ("http://[::1]:9696/7/api?t=caps", {"service": "prowlarr", "port": 9696, "indexer": "7"}),
    ("http://127.0.0.1:9117/api/v2.0/indexers/internetarchive/results/torznab/",
     {"service": "jackett", "port": 9117, "indexer": "internetarchive"}),
    ("http://localhost:9117/api/v2.0/indexers/Some-Name/results/torznab/api",
     {"service": "jackett", "port": 9117, "indexer": "some-name"}),
    ("localhost:3333/torznab", {"service": "torznab", "port": 3333, "indexer": "torznab"}),
    ("https://localhost:5076/torznab/api?apikey=" + KEY, {"service": "torznab", "port": 5076, "indexer": "torznab", "key": KEY}),
    ("localhost:9696/3/api?apikey=short", {"service": "prowlarr", "port": 9696, "indexer": "3", "note": "not usable"}),
    ("http://192.168.1.9:3333/torznab?apikey=" + KEY, {"problem": "names 192.168.1.9, which is not this computer"}),
    ("localhost:9117/api/v2.0/indexers/%E0%A4%A/results/torznab?apikey=" + KEY, {"problem": "name cannot be used"}),
    ("localhost:9117", {"service": "jackett", "port": 9117, "indexer": "", "note": "not one indexer's"}),
    ("localhost:4000", {"service": "", "port": 4000, "indexer": "", "note": "not one indexer's"}),
    ("http://localhost:9117/api/v2.0/indexers/all/results/torznab/", {"problem": "Jackett's combined feed"}),
    ("example.org/3/api", {"problem": "no port number"}),
    ("localhost:443/3/api", {"problem": "from 1024 to 65535"}),
    ("ftp://localhost:9696/3", {"problem": "not a web address"}),
    ("not an address at all", {"problem": "not an address"}),
    ("localhost:9696/a/b/c", {"problem": "does not look like a Torznab address"}),
    ("localhost:9696/3/api/extra", {"problem": "does not look like a Torznab address"}),
    ("   ", {"problem": ""}),
]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_address_reader_fills_the_boxes_or_says_what_is_wrong():
    import json
    script = re.search(r'<script type="text/javascript">(.*?)</script>', SECTION, re.S).group(1)
    reader = script[script.index("function readTorznabAddress"):script.index("function usePasted")]
    harness = reader + "\nconsole.log(JSON.stringify(" + json.dumps([a for a, _ in ADDRESSES]) + ".map(readTorznabAddress)))"
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.stderr == ""
    for (address, want), got in zip(ADDRESSES, json.loads(out.stdout), strict=True):
        if "problem" in want:
            assert want["problem"] in got.get("problem", "<filled>") and "service" not in got, address
            continue
        assert "problem" not in got, address
        assert (got["service"], got["port"], got["indexer"]) == (want["service"], want["port"], want["indexer"]), address
        assert got.get("key") == want.get("key"), address
        assert ("note" in want) == bool(got["notes"]) and want.get("note", "") in " ".join(got["notes"]), address
        if got["indexer"]:                                             # what the page fills in, the server accepts
            LocalEndpoint(got["service"], got["indexer"], got["port"], got.get("key") or KEY)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_paste_box_is_emptied_before_anything_can_fail():
    script = re.search(r'<script type="text/javascript">(.*?)</script>', SECTION, re.S).group(1)
    use = script[script.index("function usePasted"):script.index("function testWords")]
    harness = ('const paste={value:"x?apikey=secret"},pasteNote={dataset:{}};'
               'function readTorznabAddress(){throw new Error("boom")}' + use +
               'try{usePasted()}catch(e){}console.log(JSON.stringify(paste.value))')
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == '""' and out.stderr == ""
