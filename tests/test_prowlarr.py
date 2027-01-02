"""#10479: connecting a Prowlarr by the address in the browser and its API key."""
import http.server
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

import indexers as ix
import prowlarr
import torznab
from test_indexers import A, feed, hashed, names_port, provider, registry, rig, status  # noqa: F401 - fixtures

KEY = "5e11a7c0de5e11a7c0de5e11a7c0de42"   # not the example the page prints
SITE_SECRET = "site-password-sentinel"


def site(ident, name="Site", **changes):
    """One row of ``GET /api/v1/indexer``, shaped like IndexerResource in Prowlarr's openapi.json."""
    return {"id": ident, "name": f"{name} {ident}", "enable": True, "supportsSearch": True, "protocol": "torrent",
            "privacy": "public", "fields": [{"name": "password", "value": SITE_SECRET}],
            "capabilities": {"limitsMax": 100, "searchParams": ["q"], "tvSearchParams": ["q", "season", "ep", "imdbId"],
                             "movieSearchParams": ["q", "imdbId"],
                             "categories": [{"id": 2000, "name": "Movies", "subCategories": []}, {"id": 5000, "name": "TV"}]},
            **changes}


@pytest.fixture
def app():
    """A synthetic Prowlarr on loopback: the key only in ``X-Api-Key``, sites as JSON, ``/{id}/api`` as Torznab."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            server, url = self.server, urlsplit(self.path)
            server.seen.append((url.path, parse_qs(url.query), self.headers.get("X-Api-Key")))
            if not url.path.startswith(server.base):
                return status(307, Location=server.base + self.path)(self)
            if self.headers.get("X-Api-Key") != KEY and "apikey" not in parse_qs(url.query):
                return status(401)(self)
            path = url.path[len(server.base):]
            answer = server.answers.get(path)
            if answer is None and path == "/api/v1/indexer":
                answer = json.dumps(server.sites).encode()
            if answer is None:
                return status(404)(self)
            if callable(answer):
                return answer(self)
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_):
            pass

    one = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    one.daemon_threads = True
    one.base, one.sites, one.answers, one.seen = "", [site(1), site(2)], {}, []
    thread = threading.Thread(target=one.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    one.url = f"http://127.0.0.1:{one.server_port}"
    yield one
    one.shutdown()
    one.server_close()
    thread.join(2)


def connect(address, key=KEY, **extra):
    return ix.change({"action": "save", "kind": "prowlarr", "address": address, "key": key, **extra})


def test_one_site_saved_on_its_own_is_not_asked_a_second_time(app, registry):   # noqa: F811
    """The same site, as "another app" and through its Prowlarr, known by the key, port and path."""
    connect(app.url)
    [whole] = ix.Registry().read()
    first = whole.sites[0]
    alone = ix.replace(whole, id="a" * len(whole.id), kind="other", sites=(ix.replace(first, id=0),),
                       address=torznab.parse_address(f"http://127.0.0.1:{app.server_port}/{first.id}"))
    asked = lambda *entries: [(one.entry.kind, one.site.name) for one in ix.targets(list(entries))]   # noqa: E731
    assert asked(alone, whole) == asked(whole)
    ix.Registry().edit(lambda _now: [alone, whole])
    assert "already searches this site" in ix.snapshot()["indexers"][0]["state"]
    unticked = ix.replace(whole, sites=(ix.replace(first, on=False), *whole.sites[1:]))
    assert asked(alone, unticked)[0] == ("other", first.name)          # not ticked there, so still asked here
    assert asked(ix.replace(alone, key="another"), whole)[0][0] == "other"


# ---------------------------------------------------------------- the link a person has

@pytest.mark.parametrize("typed,base,only", [
    ("http://localhost:9696", "http://localhost:9696", None), ("http://localhost:9696/", "http://localhost:9696", None),
    (" http://192.168.1.20:9696/settings/general ", "http://192.168.1.20:9696", None),
    ("http://localhost:9696/indexers/stats", "http://localhost:9696", None),
    ("http://localhost:9696/login?returnUrl=%2F", "http://localhost:9696", None),
    ("http://nas/prowlarr/", "http://nas/prowlarr", None), ("http://nas/prowlarr/system/status#x", "http://nas/prowlarr", None),
    ("localhost:9696", "http://localhost:9696", None), ("192.168.1.20:9696/search", "http://192.168.1.20:9696", None),
    ("prowlarr.example.org", "https://prowlarr.example.org", None), ("[::1]:9696", "http://[::1]:9696", None),
    ("http://localhost:9696/7/api", "http://localhost:9696", 7), ("http://nas/prowlarr/12/api", "http://nas/prowlarr", 12),
    ("http://localhost:9696/7", "http://localhost:9696", 7),
])
def test_any_address_the_browser_shows_is_understood(typed, base, only):
    address, found = prowlarr.parse_link(typed)
    assert (address.text, found) == (base, only)


@pytest.mark.parametrize("typed,words", [
    ("", "Paste the address you see"), (None, "Paste the address you see"), (KEY, "looks like the API key"),
    (f"http://localhost:9696/1/api?apikey={KEY}", "has the API key in it"),
    ("http://prowlarr.example.org", "must start with https://"), ("ftp://localhost", "starting with http://"),
    ("http://169.254.169.254", "cannot be used"), ("http://8.8.8.8:9696", "must start with https://"),
])
def test_a_wrong_address_says_what_to_do_and_never_repeats_the_text(typed, words):
    with pytest.raises(ValueError) as refused:
        prowlarr.parse_link(typed)
    assert words in str(refused.value) and KEY not in str(refused.value)


# ---------------------------------------------------------------- connecting

def test_one_address_and_key_find_every_torrent_site(app, registry):   # noqa: F811
    app.sites = [site(1), site(2), site(3, protocol="usenet"), site(4, enable=False)]
    done = connect(app.url + "/settings/general")
    assert done["ok"] and done["message"] == ("Prowlarr is connected. 2 torrent sites found, and all of them are ticked. "
                                              "1 Usenet site was left out.")
    assert app.seen == [("/api/v1/indexer", {}, KEY)]                 # one request, with the key in the header only
    [entry] = registry.read()
    assert (entry.name, entry.address.text) == ("Prowlarr", app.url)
    assert [(one.id, one.name, one.on) for one in entry.sites] == [(1, "Site 1", True), (2, "Site 2", True)]
    assert SITE_SECRET not in registry.path.read_text()
    shown = ix.snapshot()
    assert shown["in_use"] == 2 and shown["indexers"][0]["state"] == "Connected. 2 of 2 sites are searched."
    assert KEY not in json.dumps([shown, done]) and SITE_SECRET not in json.dumps([shown, done])


def test_a_pasted_torznab_url_connects_its_prowlarr_with_that_site_ticked(app, registry):   # noqa: F811
    done = connect(app.url + "/2/api")
    assert done["ok"] and "the one in the address you pasted is ticked" in done["message"]
    assert [(one.id, one.on) for one in registry.read()[0].sites] == [(1, False), (2, True)]
    refused = connect(app.url.replace("127.0.0.1", "localhost") + "/9/api")
    assert not refused["ok"] and "not a torrent site that is switched on" in refused["message"]


def test_a_url_base_works_and_a_missing_one_is_explained(app, registry):   # noqa: F811
    app.base = "/prowlarr"
    missing = connect(app.url)
    assert not missing["ok"] and "such as /prowlarr" in missing["message"] and len(app.seen) == 1   # never followed
    assert connect(app.url + "/prowlarr/")["ok"]


@pytest.mark.parametrize("sites,words", [
    ([], "no sites have been added"), ([site(1, protocol="usenet")], "only has Usenet sites"),
    ([site(1, enable=False), site(2, protocol="usenet")], "switched off there"),
    ([site(1, capabilities={"searchParams": ["q"], "categories": [{"id": 6000}]})], "none of its sites can be searched"),
    ([site(1, supportsSearch=False)], "none of its sites can be searched"),
])
def test_a_prowlarr_with_nothing_to_search_says_what_to_add(app, registry, sites, words):   # noqa: F811
    app.sites = sites
    done = connect(app.url)
    assert not done["ok"] and words in done["message"] and "In Prowlarr, open Indexers" in done["message"]
    assert done["message"].endswith("Nothing was saved.") and registry.read() == []


@pytest.mark.parametrize("answer,words", [
    (status(404), "it is not Prowlarr"), (b"<html>router</html>", "it is not Prowlarr"), (b"{}", "it is not Prowlarr"),
    (b'[{"id": "1"}]', "it is not Prowlarr"), (b"[" * 100_000, "it is not Prowlarr"),
    (status(302, Location="http://example.org/"), "Part of the address is missing"),
    (status(500), "Prowlarr answered with a fault of its own"), (status(429), "Prowlarr asked for a pause"),
])
def test_something_else_at_the_address_is_explained(app, registry, answer, words):   # noqa: F811
    app.answers["/api/v1/indexer"] = answer
    done = connect(app.url)
    assert not done["ok"] and words in done["message"] and registry.read() == []


def test_a_wrong_key_a_missing_key_and_a_swapped_box_are_told_apart(app, registry):   # noqa: F811
    wrong = connect(app.url, "f" * 32)
    assert not wrong["ok"] and "did not accept the API key" in wrong["message"] and "Settings, then General" in wrong["message"]
    for key, words in (("", "Paste the API key too"), (app.url, "looks like an address, not the API key")):
        with pytest.raises(ValueError, match=words):
            connect(app.url, key)
    assert len(app.seen) == 1 and registry.read() == []


@pytest.mark.parametrize("address,words", [
    ("http://localhost:9", "If Prowlarr runs on another computer, localhost does not reach it"),
    ("http://127.0.0.1:9", "If Prowlarr runs on another computer"),
    ("http://192.168.1.20:9696", "Check that the computer Prowlarr runs on is switched on"),
])
def test_nothing_running_there_is_explained_for_this_computer_and_for_another(registry, monkeypatch, address, words):   # noqa: F811
    def nobody(*_args, **_kwargs):
        raise torznab.Fault("connect")
    monkeypatch.setattr(torznab, "_connect", nobody)
    done = connect(address)
    assert not done["ok"] and words in done["message"] and "ends in :9696" in done["message"]


def test_the_list_answer_is_bounded(app, registry, monkeypatch):   # noqa: F811
    monkeypatch.setattr(prowlarr, "MAX_LIST_BYTES", 1000)
    app.answers["/api/v1/indexer"] = b"[" + b" " * 5000 + b"]"
    assert not connect(app.url)["ok"] and registry.read() == []


# ---------------------------------------------------------------- several, and the limit

def test_several_prowlarrs_are_separate_entries_with_their_own_names(app, registry):   # noqa: F811
    connect(app.url)
    assert connect(app.url.replace("127.0.0.1", "localhost"))["ok"]
    assert [one.name for one in registry.read()] == ["Prowlarr", "Prowlarr 2"]
    with pytest.raises(ValueError, match="already connected"):
        connect(app.url + "/history")


def test_at_most_sixteen_sites_are_ticked_and_asked_and_the_host_chooses_which(app, registry, provider):   # noqa: F811
    app.sites = [site(n) for n in range(1, 41)]
    done = connect(app.url)
    assert "40 torrent sites found, and 16 of them are ticked. SmoothCast asks at most 16 sites" in done["message"]
    [entry] = registry.read()
    with pytest.raises(ValueError, match="That would be 17 sites"):
        ix.change({"action": "sites", "id": entry.id, "sites": list(range(1, 18))})
    ix.change({"action": "sites", "id": entry.id, "sites": [40]})
    assert [one.site.id for one in ix.targets(registry.read())] == [40]
    ix.change({"action": "sites", "id": entry.id, "sites": list(range(1, 17))})
    app.seen.clear()
    for n in range(1, 41):
        app.answers[f"/{n}/api"] = feed()
    found = provider.search_magnets("big buck bunny", lambda: False)
    assert len(app.seen) == 16 == found.indexer_report["asked"] == found.indexer_report["answered"]
    second = connect(app.url.replace("127.0.0.1", "localhost"))      # no room is left: saved, and it says so
    assert second["ok"] and "none is ticked" in second["message"] and ix.snapshot()["in_use"] == 16


def test_switching_one_back_on_never_passes_the_limit(app, registry):   # noqa: F811
    app.sites = [site(n) for n in range(1, 17)]
    first = connect(app.url)["id"]
    ix.change({"action": "switch", "id": first, "on": False})
    connect(app.url.replace("127.0.0.1", "localhost"))
    with pytest.raises(ValueError, match="That would be 32 sites"):
        ix.change({"action": "switch", "id": first, "on": True})


def test_test_finds_new_sites_and_keeps_the_choices_already_made(app, registry):   # noqa: F811
    ident = connect(app.url)["id"]
    ix.change({"action": "sites", "id": ident, "sites": [2]})
    app.sites = [site(2, "Renamed"), site(1), site(3)]
    tested = ix.change({"action": "test", "id": ident})
    assert tested["message"] == "Prowlarr answered. 3 torrent sites found, 2 ticked."
    assert {one.id: one.on for one in registry.read()[0].sites} == {1: False, 2: True, 3: True}
    app.sites = []
    lost = ix.change({"action": "test", "id": ident})
    assert not lost["ok"] and "no sites have been added" in lost["message"] and len(registry.read()[0].sites) == 3


# ---------------------------------------------------------------- searching

def test_each_ticked_site_is_asked_with_the_key_in_the_header_and_reported(app, registry, provider):   # noqa: F811
    connect(app.url)
    app.seen.clear()
    app.answers["/1/api"], app.answers["/2/api"] = feed(("Big Buck Bunny", hashed(A))), status(500)
    found = provider.search_magnets("big buck bunny", lambda: False)
    assert [row["id"] for row in found] == [A] and found.coverage["indexers"] == "partial"
    assert found.indexer_report == {"enabled": 2, "asked": 2, "answered": 1, "failed": 1, "resting": 0}
    assert sorted(path for path, _, _ in app.seen) == ["/1/api", "/2/api"]
    assert all(key == KEY and "apikey" not in query for _, query, key in app.seen)
    row = ix.snapshot()["indexers"][0]
    assert [one["note"][:7] for one in row["sites"]] == ["", "Resting"] and "1 site did not answer" in row["state"]
    app.seen.clear()                                            # the failed site rests; the good one is asked again
    again = provider.search_magnets("big buck bunny again", lambda: False)
    assert [path for path, _, _ in app.seen] == ["/1/api"] and again.indexer_report["resting"] == 1


def test_an_unwanted_kind_leaves_out_sites_that_only_offer_it(app, registry):   # noqa: F811
    tv = {"searchParams": ["q"], "categories": [{"id": 5000}]}
    app.sites = [site(1), site(2, capabilities=tv)]
    ident = connect(app.url)["id"]
    ix.change({"action": "categories", "id": ident, "categories": [2000]})
    assert [(one.site.id, one.categories) for one in ix.targets(registry.read())] == [(1, [2000])]
    shown = ix.snapshot()                                       # and the page says which one is not asked
    assert shown["in_use"] == 1 and shown["indexers"][0]["state"] == "Connected. 1 of 2 sites are searched."
    assert [one["note"] for one in shown["indexers"][0]["sites"]] == ["", "Not searched: it has none of the kinds you ticked."]


def test_a_result_with_only_a_file_is_read_from_the_same_prowlarr_when_picked(app, registry, provider):   # noqa: F811
    import torrent_intake
    from test_indexers import torrent_file
    connect(app.url)
    link = f"{app.url}/1/download?apikey={KEY}&amp;link=x"
    app.answers["/1/api"] = feed(("Film", f'<enclosure url="{link}" type="application/x-bittorrent"/>'))
    app.answers["/2/api"], app.answers["/1/download"] = feed(), torrent_file()
    [row] = provider.search_magnets("film", lambda: False)
    assert row["source"] == "Indexer" and KEY not in json.dumps(row)
    assert torrent_intake.listed(row["id"]) == torrent_intake.inspect_file(torrent_file())["url"]


@pytest.mark.parametrize("answer", [status(500), status(401), status(302, Location="http://example.org/"), b"<broken", None])
def test_the_header_key_never_reaches_a_log_a_message_or_output(app, registry, provider, answer, caplog, capsys):   # noqa: F811
    import logging

    import link_acquisition as la
    caplog.set_level(logging.DEBUG)
    ident = connect(app.url)["id"]
    app.answers["/1/api"] = app.answers["/2/api"] = answer or feed(("Big Buck Bunny", hashed(A)))
    try:
        said = [list(provider.search_magnets("big buck bunny", lambda: False))]
    except la.LinkError as refused:
        said = [refused.message, refused.magnet_coverage]
    app.answers["/api/v1/indexer"] = answer
    said.append(ix.change({"action": "test", "id": ident}))
    output = capsys.readouterr()
    everything = json.dumps(said, default=str) + caplog.text + output.out + output.err
    assert KEY not in everything and str(app.server_port) not in everything and SITE_SECRET not in everything


def test_a_new_address_needs_the_key_again(app, registry):   # noqa: F811
    ident = connect(app.url)["id"]
    seen = len(app.seen)
    with pytest.raises(ValueError, match="enter the API key again"):
        connect("http://127.0.0.1:9", "", id=ident)
    assert len(app.seen) == seen
    assert connect(app.url, "", id=ident, name="Study")["ok"] and registry.read()[0].name == "Study"


def test_a_guest_reply_never_names_the_prowlarr_or_its_sites(app, registry, rig):   # noqa: F811
    from test_portal import PIN, decode
    connect(app.url, name="Private Name")
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    with_guest = {"cookie": f"sc_portal_session={token}", "csrf": csrf, "origin": f"http://{rig.host}"}
    body = {"indexer": {"action": "save", "kind": "prowlarr", "address": app.url, "key": KEY}}
    assert rig.request("POST", "/api/settings/magnets", body, **with_guest)[0] == 403
    for route in ("/api/find/links", "/api/status"):
        shown = json.dumps(decode(rig.request("GET", route, cookie=with_guest["cookie"])[1]))
        assert not any(one in shown for one in (KEY, "Private Name", "Site 1")) and not names_port(shown, app.server_port)


# ---------------------------------------------------------------- the page

def test_every_instruction_is_in_view_and_not_only_in_a_placeholder():
    """Connecting one elsewhere is one folded part (#10779). Nothing inside it is folded again."""
    import indexers_view
    import prowlarr_local
    html = indexers_view.SECTION_HTML
    assert "placeholder=" not in html and html.count("<details") == 1
    first, elsewhere = html.split("<details", 1)
    assert "Prowlarr is on another computer, or you use Jackett</summary>" in elsewhere
    assert 'id="prowlarrStep"' in first and 'id="indexerForm"' in elsewhere and 'id="indexerStatus"' in first
    assert "SmoothCast works without it" in prowlarr_local._missing().step
    for words in ("Search with Prowlarr", "192.168.1.20:9696",
                  "open Settings, then General", "a1b2c3d4e5f60718293a4b5c6d7e8f90", "Add another Prowlarr"):
        assert words in html
    assert html.index("Open Prowlarr in your browser") < html.index("Copy the address") < html.index("copy the <strong>API Key") \
        < html.index("Press <strong>Test and save")


def test_the_note_on_the_address_matches_where_it_is():
    import shutil
    import subprocess

    import indexers_view
    import js_slice
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    here, home = "Prowlarr is on this computer, so the key never leaves it.", (
        "This is fine on your own home network. The key is sent without encryption, so do not use it on a shared or public network.")
    wanted = {
        **dict.fromkeys(["http://localhost:9696", "localhost:9696/settings", "http://127.0.0.1:9696", "127.255.0.9", "http://[::1]:9696"], here),
        **dict.fromkeys(["http://192.168.1.20:9696", "10.0.0.5:9696", "http://172.16.0.1", "http://172.31.0.1", "http://nas:9696",
                         "http://nas.lan:9696", "http://[fd00::5]:9696"], home),
        **dict.fromkeys(["http://localhost.example.org", "http://127.0.0.1.example.org", "http://172.32.0.1", "http://192.169.0.1", "loc", ""], ""),
        "https://prowlarr.example.org": "This address uses https, so the key is encrypted on its way."}
    tailscale = ["http://100.64.0.0:9696", "100.127.255.255", "http://nas.tail1.ts.net:9696", "http://[fd7a:115c:a1e0::1]:9696"]
    source = js_slice.functions(indexers_view.SCRIPT, "indexerWhere") + (
        f"console.log(JSON.stringify({json.dumps([*wanted, *tailscale, 'http://100.63.255.255', 'http://100.128.0.0'])}"
        ".map(one=>indexerWhere(one,'Prowlarr'))))")
    ran = subprocess.run(["node", "-"], input=source, text=True, capture_output=True, timeout=10)
    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout)
    assert dict(zip(wanted, said)) == wanted
    assert all(one.startswith("This is a Tailscale address") for one in said[len(wanted):-2]) and said[-2:] == ["", ""]
