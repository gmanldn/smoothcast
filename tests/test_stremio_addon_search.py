"""#9462: the host's Stremio addons are the magnet search."""
import hashlib
import json

import pytest

import link_acquisition as la
import magnet_cache
import magnet_sources
import stremio_addons as sa

A, B = "a" * 40, "b" * 40
STREAMS = "https://streams.example.org/manifest.json"
MANIFEST = json.dumps({"id": "org.example", "name": "Example Streams", "resources": ["stream"],
                       "types": ["movie", "series"], "idPrefixes": ["tt"]}).encode()


def _answers(url):
    if "/catalog/movie/" in url:
        return json.dumps({"metas": [{"id": "tt1254207", "name": "Big Buck Bunny", "releaseInfo": "2008"}]}).encode()
    if "/catalog/" in url:
        return b'{"metas": []}'
    return json.dumps({"streams": [
        {"infoHash": A, "title": "Big.Buck.Bunny.1080p.mkv\n\N{BUST IN SILHOUETTE} 40",
         "sources": ["tracker:https://addon-tracker.example.org/announce"], "fileIdx": 1}]}).encode()


@pytest.fixture
def provider(monkeypatch, tmp_path):
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    monkeypatch.setattr(sa.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda self, rows, policy, cancelled: None)
    asked = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **kwargs):
        asked.append(url)
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    sa.forget_hints()
    one = object.__new__(la.CommandProvider)
    one.launcher, one.search_curl, one.asked = "/bin/true", "/bin/true", asked
    return one


def _policy(monkeypatch, **changes):
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": [], **changes}
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: dict(policy))
    return policy


def test_with_only_cinemeta_installed_the_search_says_what_is_missing_and_asks_nothing(provider, monkeypatch):
    _policy(monkeypatch)
    with pytest.raises(la.LinkError) as refused:
        provider.search_magnets("big buck bunny", lambda: False)
    assert refused.value.status == 503 and refused.value.message == la.NO_STREAM_ADDON and provider.asked == []


def test_addons_are_the_whole_magnet_search(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    streamed = []
    rows = provider.search_magnets("big buck bunny", lambda: False,
                                   on_source=lambda source, found: streamed.append((source, [r["id"] for r in found])))
    assert [(r["id"], r["source"], r["seed_provenance"]) for r in rows] == [(A, "Example Streams", "provider")]
    assert rows.complete is True and streamed == [("addons", [A])]
    assert la._MAGNET_CACHE.lookup(A)["title"] == "Big.Buck.Bunny.1080p.mkv"   # a queued job can show its title
    assert sa.hints_for(A) == {"trackers": ("https://addon-tracker.example.org/announce",), "file": 1}
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)   # the search slot was given back
    la._MAGNET_SEARCH_SLOT.release()


def test_a_repeat_search_is_answered_from_memory_until_the_addons_change(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    first = provider.search_magnets("big buck bunny", lambda: False)
    calls = len(provider.asked)
    assert provider.search_magnets("Big  Buck BUNNY", lambda: False) == first and len(provider.asked) == calls
    sa.Registry().install("https://other.example.org/manifest.json", sa.parse_manifest(MANIFEST))
    provider.search_magnets("big buck bunny", lambda: False)
    assert len(provider.asked) > calls   # a new addon is a new question


def test_a_streamed_search_shows_what_is_held_then_asks_again_and_keeps_it_if_the_addons_fail(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    provider.search_magnets("big buck bunny", lambda: False)
    calls, streamed = len(provider.asked), []
    provider.search_magnets("big buck bunny", lambda: False, on_source=lambda source, found: streamed.append(source))
    assert streamed == ["retained", "addons"] and len(provider.asked) > calls
    monkeypatch.setattr(la, "_https_fetch", lambda *a, **k: (_ for _ in ()).throw(la.LinkError(502, "down")))
    kept = provider.search_magnets("big buck bunny", lambda: False, on_source=lambda source, found: None)
    assert [r["id"] for r in kept] == [A]


def test_one_silent_addon_leaves_the_answer_marked_incomplete_and_not_replayed(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    sa.Registry().install("https://down.example.org/manifest.json", sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "down.example.org" in url:
            raise la.LinkError(502, "down")
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    rows = provider.search_magnets("big buck bunny", lambda: False)
    assert [r["id"] for r in rows] == [A] and rows.complete is False
    assert la.magnet_search_response(rows)["incomplete"] is True
    calls = len(provider.asked)
    provider.search_magnets("big buck bunny", lambda: False)
    assert len(provider.asked) > calls   # asked again rather than replayed


def test_the_result_limit_covers_addon_rows(provider, monkeypatch):
    _policy(monkeypatch, result_limit=1)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    monkeypatch.setattr(la, "_https_fetch", lambda launcher, curl, url, *a, **k: _answers(url) if "/catalog/" in url
                        else json.dumps({"streams": [{"infoHash": A, "title": "x"}, {"infoHash": B, "title": "y"}]}).encode())
    assert len(provider.search_magnets("big buck bunny", lambda: False)) == 1


def test_silent_addons_are_an_error_not_an_empty_answer(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    monkeypatch.setattr(la, "_https_fetch", lambda *a, **k: (_ for _ in ()).throw(la.LinkError(502, "down")))
    with pytest.raises(la.LinkError) as failed:
        provider.search_magnets("big buck bunny", lambda: False)
    assert failed.value.status == 502
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    la._MAGNET_SEARCH_SLOT.release()


def test_a_second_search_while_one_runs_is_told_to_wait(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    try:
        with pytest.raises(la.LinkError) as busy:
            provider.search_magnets("big buck bunny", lambda: False)
    finally:
        la._MAGNET_SEARCH_SLOT.release()
    assert busy.value.status == 429 and provider.asked == []


def test_a_revoked_guest_gets_no_addon_rows(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    with pytest.raises(la.LinkError) as gone:
        provider.search_magnets("big buck bunny", lambda: True)
    assert gone.value.status == 403 and provider.asked == []


def test_an_addon_outage_still_shows_the_identified_work(provider, monkeypatch):
    def down():
        raise la.LinkError(502, "Your addons did not answer. Try again shortly.")

    lookup = lambda query: [{"kind": "film", "title": "Big Buck Bunny", "year": 2008}]  # noqa: E731
    payload = la.magnet_discovery_response(down, "big buck bunny", None, lookup, lambda: False)
    assert payload["results"] == [] and payload["discovery_error"].startswith("Your addons did not answer")
    with pytest.raises(la.LinkError):   # nothing identified either: the error is the answer
        la.magnet_discovery_response(down, "zzzz qqqq", None, lambda query: [], lambda: False)


def test_installing_reads_the_manifest_through_the_qualified_curl(provider, monkeypatch):
    monkeypatch.setattr(la.CommandProvider, "_read_only_verified", lambda self, name, tool: True)
    monkeypatch.setattr(la, "_https_fetch", lambda launcher, curl, url, limit, *a, **k: MANIFEST
                        if (url, limit) == (STREAMS, sa.MAX_MANIFEST_BYTES) else b"")
    assert provider.addon_manifest(STREAMS) == MANIFEST
    monkeypatch.setattr(la, "_https_fetch", lambda *a, **k: (_ for _ in ()).throw(la.LinkError(502, "Archive down")))
    with pytest.raises(la.LinkError, match="addon address did not answer"):
        provider.addon_manifest(STREAMS)
    monkeypatch.setattr(la.CommandProvider, "_read_only_verified", lambda self, name, tool: False)
    with pytest.raises(OSError):
        provider.addon_manifest(STREAMS)


def _bencode(value):
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(map(_bencode, value)) + b"e"
    return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in sorted(value.items())) + b"e"


def test_an_addon_file_number_picks_that_episode_only_when_it_is_playable_media():
    info = _bencode({b"name": b"Pack", b"piece length": 16384, b"pieces": b"\0" * 20, b"files": [
        {b"length": 300, b"path": [b"E01.mkv"]}, {b"length": 200, b"path": [b"E02.mkv"]},
        {b"length": 50, b"path": [b"notes.txt"]}]})
    data, digest = b"d4:info" + info + b"e", hashlib.sha1(info).hexdigest()
    assert la.inspect_torrent(data, digest).relative.name == "E01.mkv"            # largest, as before
    assert la.inspect_torrent(data, digest, prefer=1).relative.name == "E02.mkv"
    assert la.inspect_torrent(data, digest, prefer=2).relative.name == "E01.mkv"  # not media: hint ignored
    assert la.inspect_torrent(data, digest, prefer=9).relative.name == "E01.mkv"


# ---- the settings route and the panel -------------------------------------------------

@pytest.fixture
def rig():
    from test_portal import PortalRig
    value = PortalRig()
    yield value
    value.server.shutdown()
    value.server.server_close()


def test_the_host_installs_and_removes_an_addon_and_guests_never_see_addresses(rig, tmp_path, monkeypatch):
    import portal
    from test_portal import PIN, decode
    monkeypatch.setattr(portal.magnet_sources.paths, "state_dir", lambda: tmp_path)
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host, guest, origin, path = (f"sc_portal_session={host_token}", f"sc_portal_session={guest_token}",
                                 f"http://{rig.host}", "/api/settings/magnets")
    fetched = []

    class Provider:
        def refresh_daily(self):
            pass

        def addon_manifest(self, url):
            fetched.append(url)
            if "down" in url:
                raise la.LinkError(502, "That addon address did not answer. Check the link and try again.")
            return MANIFEST

    rig.server.link_readiness_provider = Provider()
    install = {"addon": {"action": "install", "url": "stremio://streams.example.org/manifest.json"}}
    status, _, _ = rig.request("POST", path, install, cookie=guest, csrf=guest_csrf, origin=origin)
    assert status == 403 and fetched == []
    status, body, _ = rig.request("GET", path, cookie=host)
    assert status == 200 and [a["name"] for a in decode(body)["addons"]["addons"]] == ["Cinemeta"]
    status, body, _ = rig.request("POST", path, install, cookie=host, csrf=host_csrf, origin=origin)
    listed = decode(body)["addons"]["addons"]
    assert status == 200 and fetched == [STREAMS]
    assert [(a["name"], a["streams"], a["on"]) for a in listed] == [("Cinemeta", False, True), ("Example Streams", True, True)]
    assert decode(body)["policy"] == portal.magnet_sources.DEFAULT_POLICY   # an addon action saves nothing else
    for bad, code in (({"action": "install", "url": "https://down.example.org/manifest.json"}, 502),
                      ({"action": "install", "url": "http://plain.example.org/manifest.json"}, 400),
                      ({"action": "switch", "url": STREAMS}, 400)):
        status, body, _ = rig.request("POST", path, {"addon": bad}, cookie=host, csrf=host_csrf, origin=origin)
        assert status == code and decode(body)["error"]
    status, body, _ = rig.request("POST", path, {"addon": {"action": "test", "url": STREAMS}},
                                  cookie=host, csrf=host_csrf, origin=origin)
    assert status == 200 and decode(body)["addon_test"] == {
        "url": STREAMS, "ok": True, "message": "Example Streams answered. It lists torrents."}
    status, _, _ = rig.request("POST", path, {"addon": {"action": "test", "url": STREAMS}},
                               cookie=guest, csrf=guest_csrf, origin=origin)
    assert status == 403
    status, body, _ = rig.request("GET", "/api/find/links", cookie=guest)
    assert status == 200 and "streams.example.org" not in json.dumps(decode(body)) and "addons" not in decode(body)
    status, body, _ = rig.request("POST", path, {"addon": {"action": "remove", "url": STREAMS}},
                                  cookie=host, csrf=host_csrf, origin=origin)
    assert status == 200 and [a["name"] for a in decode(body)["addons"]["addons"]] == ["Cinemeta"]


def test_addons_lead_the_magnet_settings_panel_and_paint_from_the_settings_reply():
    import magnet_settings_view
    panel, script = magnet_settings_view.panel_html(), magnet_settings_view.settings_script()
    assert panel.index('id="addonSection"') < panel.index('<form id="magnetSettingsForm"')
    for gone in ("torznab", "magnetGuide", "magnetLink", "magnetSettingArchive", "magnetSettingHarvested"):
        assert gone not in panel and gone not in script
    for needed in ('id="addonUrl"', 'id="addonAdd"', 'id="addonRows"', 'id="addonStatus"'):
        assert panel.count(needed) == 1
    assert "paintAddons(data.addons)" in script and '{addon:change}' in script


def test_an_addon_seed_figure_is_shown_labelled_and_never_ranks_as_measured():
    import shutil
    import subprocess
    from portal_page_js import JS
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = JS.index("  const seedRank=result=>{")
    helpers = JS[start:JS.index("  function expireSeeds(", start)]
    checks = r"""
const assert=require("node:assert/strict");
const seedSeen=new Map(),SEED_FRESH_MS=900000;function scheduleSeedExpiry(){}
globalThis.performance={now:()=>0};
assert.equal(seedText({id:"m",seeders:7,seed_provenance:"observed",seeders_observed_at:10,seed_clock:11,reported_seeders:99}),
  "7 seeds (tracker-reported)");   // a measured count always wins
const addon={id:"a",seeders:null,seed_provenance:"provider",reported_seeders:1234};
assert.equal(seedText(addon),(1234).toLocaleString()+" seeds (reported by addon)");
assert.equal(seedRank(addon),-1);
assert.equal(seedText({id:"b",seeders:null,seed_provenance:"unknown"}),"Seeds not measured");
assert.equal(seedText({id:"c",reported_seeders:-1}),"Seeds not measured");
assert.equal(seedText({id:"d",reported_seeders:"9"}),"Seeds not measured");
"""
    ran = subprocess.run(["node", "-"], input=helpers + checks, text=True, capture_output=True, timeout=10)
    assert ran.returncode == 0, ran.stderr


def test_the_host_is_offered_the_way_to_addons_when_none_lists_torrents():
    from portal_page_js import JS
    assert 'startsWith("No addon that lists torrents is installed")' in JS and la.NO_STREAM_ADDON.startswith(
        "No addon that lists torrents is installed")
    assert 'link.href="#addonSection";link.textContent="Open Addons settings"' in JS
    assert "lastRoom?.can_rename===true&&" in JS[JS.index("function addonHint("):JS.index("function paintMagnetSummary(")]
