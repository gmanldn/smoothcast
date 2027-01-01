"""#9462: the host's Stremio addons are the magnet search."""
import hashlib
import json
import threading
from types import SimpleNamespace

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
    # Isolate the addon protocol contract from the built-in publisher lane.
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", ())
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
    assert refused.value.magnet_coverage == {"webtorrent": "not_applicable", "addons": "not_configured"}
    lookup = lambda query: [{"kind": "film", "title": "Big Buck Bunny", "year": 2008}]  # noqa: E731
    payload = la.magnet_discovery_response(
        lambda: provider.search_magnets("big buck bunny", lambda: False),
        "big buck bunny", None, lookup, lambda: False)
    assert payload["magnet_coverage"] == refused.value.magnet_coverage


def test_addons_are_the_whole_magnet_search(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    streamed = []
    rows = provider.search_magnets("big buck bunny", lambda: False,
                                   on_source=lambda source, found: streamed.append((source, [r["id"] for r in found])))
    assert [(r["id"], r["source"], r["seed_provenance"]) for r in rows] == [(A, "Example Streams", "provider")]
    assert rows.complete is True and streamed == [("addons", [A])]
    assert la.magnet_search_response(rows)["magnet_coverage"] == {
        "webtorrent": "not_applicable", "addons": "searched"}
    assert la._MAGNET_CACHE.lookup(A)["title"] == "Big.Buck.Bunny.1080p.mkv"   # a queued job can show its title
    assert sa.hints_for(A) == {"trackers": ("https://addon-tracker.example.org/announce",), "file": 1}
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)   # the search slot was given back
    la._MAGNET_SEARCH_SLOT.release()


def test_a_repeat_search_is_answered_from_memory_until_the_addons_change(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    first = provider.search_magnets("big buck bunny", lambda: False)
    calls = len(provider.asked)
    cached = provider.search_magnets("Big  Buck BUNNY", lambda: False)
    assert cached == first and len(provider.asked) == calls
    assert cached.coverage == {"webtorrent": "not_applicable", "addons": "cached"}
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


@pytest.mark.parametrize("status", [429, 502, 503, 504])
@pytest.mark.parametrize("stage", ["/catalog/", "/stream/"])
def test_an_unavailable_addon_never_costs_the_rows_already_shown(provider, monkeypatch, status, stage):
    """#9443: the real lane, with every reply at one stage refused the way the fetch reports it."""
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    provider.search_magnets("big buck bunny", lambda: False)

    def fetch(launcher, curl, url, *args, **kwargs):
        if stage in url:
            raise la.LinkError(status, "unavailable")
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    streamed = []
    kept = provider.search_magnets("big buck bunny", lambda: False, on_source=lambda source, found: streamed.append(source))
    assert streamed == ["retained"]
    assert [r["id"] for r in kept] == [A] and kept.complete is False
    assert "did not answer" in la.magnet_search_response(kept)["discovery_error"]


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
    assert rows.coverage == {"webtorrent": "not_applicable", "addons": "partial"}
    calls = len(provider.asked)
    provider.search_magnets("big buck bunny", lambda: False)
    assert len(provider.asked) > calls   # asked again rather than replayed


def test_the_result_limit_covers_addon_rows(provider, monkeypatch):
    _policy(monkeypatch, result_limit=1)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    monkeypatch.setattr(la, "_https_fetch", lambda launcher, curl, url, *a, **k: _answers(url) if "/catalog/" in url
                        else json.dumps({"streams": [{"infoHash": A, "title": "x"}, {"infoHash": B, "title": "y"}]}).encode())
    assert len(provider.search_magnets("big buck bunny", lambda: False)) == 1


@pytest.mark.parametrize("cap, shown", [(50, [[A], [B]]), (1, [[A]])])
def test_each_addon_s_rows_are_shown_as_it_answers_not_after_the_slowest(provider, monkeypatch, cap, shown):
    _policy(monkeypatch, result_limit=cap)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    sa.Registry().install("https://slow.example.org/manifest.json", sa.parse_manifest(MANIFEST))
    first_shown, slow_done = threading.Event(), threading.Event()

    def fetch(launcher, curl, url, *args, **kwargs):
        if "slow.example.org" not in url or "/stream/" not in url:
            return _answers(url)
        first_shown.wait(5)   # bounded, so a search that waits for everyone fails rather than hangs
        slow_done.set()
        return json.dumps({"streams": [{"infoHash": A, "title": "again"}, {"infoHash": B, "title": "slow"}]}).encode()

    monkeypatch.setattr(la, "_https_fetch", fetch)
    events = []

    def on_source(source, found):
        events.append(([row["id"] for row in found], slow_done.is_set(), threading.get_ident()))
        first_shown.set()

    rows = provider.search_magnets("big buck bunny", lambda: False, on_source=on_source)
    assert [ids for ids, _, _ in events] == shown
    assert events[0][1] is False   # shown while the slow addon was still answering
    assert {thread for _, _, thread in events} == {threading.get_ident()}   # relayed to the request's thread
    assert len(rows) == min(cap, 2) and rows.complete is True


def test_silent_addons_are_an_error_not_an_empty_answer(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    monkeypatch.setattr(la, "_https_fetch", lambda *a, **k: (_ for _ in ()).throw(la.LinkError(502, "down")))
    with pytest.raises(la.LinkError) as failed:
        provider.search_magnets("big buck bunny", lambda: False)
    assert failed.value.status == 502
    assert failed.value.magnet_coverage == {"webtorrent": "not_applicable", "addons": "incomplete"}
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
    assert busy.value.magnet_coverage == {"webtorrent": "not_applicable", "addons": "not_searched"}


def _youtube_process(monkeypatch, returncode=0, while_running=lambda: None):
    """A stand-in yt-dlp that calls *while_running* while its search is still in flight."""
    def launch(_command, **kwargs):
        polls = []

        def poll():
            polls.append(1)
            if len(polls) == 1:
                while_running()
                return None
            return returncode

        kwargs["stdout"].write(b'{"id":"abcdefghijk","title":"Example"}\n')
        kwargs["stdout"].flush()
        return SimpleNamespace(poll=poll, returncode=returncode)

    monkeypatch.setattr(la.subprocess, "Popen", launch)


def _youtube():
    return la._youtube_search_command("/not/run", "/not/run", "example", lambda: False)


def test_a_magnet_search_is_accepted_while_a_video_search_runs(provider, monkeypatch):
    """#7379: one busy source never refuses the other."""
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    found = []

    def search():
        with pytest.raises(la.LinkError) as same_source:
            _youtube()
        assert same_source.value.status == 429
        found.extend(provider.search_magnets("big buck bunny", lambda: False))

    _youtube_process(monkeypatch, while_running=search)
    assert _youtube()[0]["id"] == "abcdefghijk"
    assert found and found[0]["id"] == A


def test_a_video_search_is_accepted_while_a_magnet_search_runs(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    _youtube_process(monkeypatch)
    answer, found, first = la._https_fetch, [], iter([True])

    def fetch(*args, **kwargs):
        if next(first, False):      # the addon lanes ask from several threads
            assert not la._MAGNET_SEARCH_SLOT.acquire(blocking=False), "the magnet search holds its slot"
            found.extend(_youtube())
        return answer(*args, **kwargs)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    assert provider.search_magnets("big buck bunny", lambda: False)
    assert found and found[0]["id"] == "abcdefghijk"


def test_a_failed_video_search_gives_its_slot_back(monkeypatch):
    _youtube_process(monkeypatch, returncode=1)
    for _attempt in range(2):   # the second would be told 429 if the first kept the slot
        with pytest.raises(la.LinkError) as failed:
            _youtube()
        assert failed.value.status == 502
    _youtube_process(monkeypatch)
    assert _youtube()[0]["id"] == "abcdefghijk"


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


def _show(url):
    if "/catalog/series/" in url:
        return json.dumps({"metas": [{"id": "tt0000001", "name": "Example Show", "releaseInfo": "2019-"}]}).encode()
    if "/catalog/" in url:
        return b'{"metas": []}'
    if "/meta/series/tt0000001.json" in url:
        return json.dumps({"meta": {"name": "Example Show", "videos": [
            {"season": 0, "episode": 1, "name": "Behind the scenes", "released": "2019-05-01T00:00:00.000Z"},
            {"season": 2, "number": 1, "name": "Return", "firstAired": "2021-01-01T00:00:00.000Z"},
            {"season": 1, "episode": 2, "name": "Second", "released": "2019-01-08T00:00:00.000Z"},
            {"season": 1, "episode": 1, "name": "Pilot", "released": "2019-01-01T00:00:00.000Z"},
            {"season": 3, "episode": 1, "name": "Not out yet", "released": "2999-01-01T00:00:00.000Z"},
            {"season": "1", "episode": 9}, {"season": 1, "episode": True}, "junk"]}}).encode()
    return json.dumps({"streams": [{"infoHash": A, "title": "Example.Show.1080p.mkv"}]}).encode()


def test_a_show_search_offers_its_released_seasons_and_episodes(provider, monkeypatch):
    _policy(monkeypatch)
    monkeypatch.setattr(la, "_https_fetch", lambda launcher, curl, url, *args, **kwargs: provider.asked.append(url) or _show(url))
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    rows = provider.search_magnets("example show", lambda: False)
    guide = la.magnet_search_response(rows, "example show")["episode_guide"]
    assert guide == {"title": "Example Show", "season": 1, "episode": 1, "seasons": [
        {"season": 1, "episodes": [[1, "Pilot"], [2, "Second"]]},
        {"season": 2, "episodes": [[1, "Return"]]},
        {"season": 0, "episodes": [[1, "Behind the scenes"]]}]}
    # The picker's own search names the episode, asks for that one, and reuses the list.
    provider.asked.clear()
    rows = provider.search_magnets("Example Show S02E01", lambda: False)
    assert any("/stream/series/tt0000001%3A2%3A1.json" in url for url in provider.asked)
    assert not any("/meta/" in url for url in provider.asked)
    guide = la.magnet_search_response(rows, "Example Show S02E01")["episode_guide"]
    assert (guide["season"], guide["episode"]) == (2, 1)


def test_a_film_search_has_no_episode_picker_and_a_failed_list_fails_nothing(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    rows = provider.search_magnets("big buck bunny", lambda: False)
    assert "episode_guide" not in la.magnet_search_response(rows, "big buck bunny")
    assert not any("/meta/" in url for url in provider.asked)

    def broken(launcher, curl, url, *args, **kwargs):
        if "/meta/" in url:
            raise la.LinkError(502, "no answer")
        return _show(url)

    monkeypatch.setattr(la, "_https_fetch", broken)
    rows = provider.search_magnets("example show", lambda: False)
    assert [row["id"] for row in rows] == [A] and rows.complete is True
    assert "episode_guide" not in la.magnet_search_response(rows, "example show")


@pytest.mark.parametrize("raw", [b"[]", b"{", b"null", b'{"meta": 3}'])
def test_an_unreadable_episode_list_is_refused(raw):
    with pytest.raises(ValueError):
        sa.parse_episodes(raw)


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
        "url": STREAMS, "ok": True, "message": (
            "Example Streams passed the manifest check. It says it lists torrents. No search was run.")}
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
    assert "this addon's manifest answers right now. It does not run a search." in script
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


def test_malformed_stream_envelope_is_incomplete_and_not_cached_as_success(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    sa.Registry().install("https://broken.example.org/manifest.json", sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "broken.example.org" in url:
            return b'{"error":"temporarily unavailable"}'
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    rows = provider.search_magnets("big buck bunny", lambda: False)
    assert [row["id"] for row in rows] == [A]
    assert rows.complete is False and la.magnet_search_response(rows)["incomplete"] is True
    calls = len(provider.asked)
    provider.search_magnets("big buck bunny", lambda: False)
    assert len(provider.asked) > calls


def test_refreshing_manifest_at_same_url_invalidates_previous_search(provider, monkeypatch):
    _policy(monkeypatch)
    reg = sa.Registry()
    reg.install(STREAMS, sa.parse_manifest(MANIFEST))
    first = provider.search_magnets("big buck bunny", lambda: False)
    assert first[0]["source"] == "Example Streams"
    calls = len(provider.asked)
    refreshed = json.dumps({**json.loads(MANIFEST), "name": "Updated Streams", "version": "2"}).encode()
    result = sa.change({"action": "test", "url": STREAMS}, lambda url: refreshed, reg)
    assert result["ok"]
    second = provider.search_magnets("big buck bunny", lambda: False)
    assert len(provider.asked) > calls
    assert second[0]["source"] == "Updated Streams"
    calls = len(provider.asked)
    assert provider.search_magnets("Big Buck Bunny", lambda: False) == second
    assert len(provider.asked) == calls


@pytest.mark.parametrize("worker_result, expected", [
    (None, ([], False)),
    (([], True), ([], True)),
    (([], False), ([], False)),
    (([{"id": A}], True), ([{"id": A}], True)),
])
def test_addon_lane_handles_missing_worker_result_and_cancels_scope(
        provider, monkeypatch, worker_result, expected):
    from concurrent.futures import Future
    from types import SimpleNamespace

    future = Future()
    future.set_result(worker_result)
    cancelled = []
    scope = SimpleNamespace(cancel=lambda: cancelled.append(True))
    runtime = SimpleNamespace(scope=lambda **kwargs: scope,
                              submit=lambda *args: future)
    monkeypatch.setattr(la.task_runtime, "shared", lambda: runtime)
    events = []
    join = provider._addon_lane(
        "Big Buck Bunny", [{"manifest": {"stream": {"types": ["movie"]}}}],
        lambda: False, lambda source, rows: events.append((source, rows)), 10)
    assert join() == expected
    assert join() == expected
    assert cancelled == [True]
    assert events == ([("addons", expected[0])] if expected[0] else [])


def test_addon_lane_cancels_scope_if_join_raises(provider, monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace

    future = Future()
    future.set_exception(RuntimeError("fixture future failure"))
    cancelled = []
    scope = SimpleNamespace(cancel=lambda: cancelled.append(True))
    runtime = SimpleNamespace(scope=lambda **kwargs: scope,
                              submit=lambda *args: future)
    monkeypatch.setattr(la.task_runtime, "shared", lambda: runtime)
    join = provider._addon_lane(
        "Big Buck Bunny", [{"manifest": {"stream": {"types": ["movie"]}}}],
        lambda: False, None, 10)
    with pytest.raises(RuntimeError, match="fixture future failure"):
        join()
    assert cancelled == [True]


def test_complete_empty_addon_reply_is_checked_not_failed(provider, monkeypatch):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    monkeypatch.setattr(la, "_https_fetch", lambda *a, **k: b'{"metas":[]}')
    rows = provider.search_magnets("fixture title", lambda: False)
    assert rows == [] and rows.complete
    payload = la.magnet_search_response(rows)
    assert "incomplete" not in payload
    assert payload["magnet_coverage"] == {"webtorrent": "not_applicable", "addons": "not_applicable"}   # no title, so no addon was asked (#10463)


LOOKUP = {"id": "org.names", "name": "Example Names", "resources": ["catalog"], "types": ["movie"],
          "catalogs": [{"type": "movie", "id": "top", "extraSupported": ["search"]}]}
NAMES = "https://names.example.org/manifest.json"
DOWN = "https://down.example.org/manifest.json"


def _streams_for(**changes):
    return {**json.loads(MANIFEST), **changes}


@pytest.mark.parametrize("installed, empty, catalogue, stream, state", [
    # Nothing can look a title up: no request of either kind is possible.
    ({STREAMS: _streams_for()}, "", 0, 0, "no_title_lookup"),
    # The catalogue answered and knows no such title, as for a novel.
    ({NAMES: LOOKUP, STREAMS: _streams_for()}, "/catalog/", 1, 0, "not_applicable"),
    # The title is known, but no torrent-listing addon serves its type or its id.
    ({NAMES: LOOKUP, STREAMS: _streams_for(types=["series"])}, "", 1, 0, "no_torrent_lookup"),
    ({NAMES: LOOKUP, STREAMS: _streams_for(idPrefixes=["kitsu:"])}, "", 1, 0, "no_torrent_lookup"),
    # Asked, and answered with no torrents.
    ({NAMES: LOOKUP, STREAMS: _streams_for()}, "/stream/", 1, 1, "no_torrents"),
    ({NAMES: LOOKUP, STREAMS: _streams_for()}, "", 1, 1, "searched"),
], ids=["no-catalogue", "no-title", "wrong-type", "wrong-prefix", "no-torrents", "found"])
def test_addon_coverage_says_how_far_the_search_really_got(
        provider, monkeypatch, installed, empty, catalogue, stream, state):
    """#10463: "checked" needs a stream request that was sent and answered."""
    _policy(monkeypatch)
    monkeypatch.setattr(sa.Registry, "active", lambda self: [
        {"url": url, "on": True, "manifest": sa.parse_manifest(json.dumps(manifest).encode())}
        for url, manifest in installed.items()])

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if empty and empty in url:
            return b'{"metas": [], "streams": []}'
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    rows = provider.search_magnets("big buck bunny", lambda: False)
    assert (sum("/catalog/" in url for url in provider.asked),
            sum("/stream/" in url for url in provider.asked)) == (catalogue, stream)
    assert [row["id"] for row in rows] == ([A] if state == "searched" else []) and rows.complete is True
    payload = la.magnet_search_response(rows)
    assert payload["magnet_coverage"] == {"webtorrent": "not_applicable", "addons": state}
    assert "example.org" not in json.dumps(payload["magnet_coverage"])


def test_one_empty_answer_and_one_failure_is_partial_not_silence(provider, monkeypatch):
    """#10463: two addons were asked; one answered, so "your addons did not answer" would be untrue."""
    _policy(monkeypatch)
    for url in (STREAMS, DOWN):
        sa.Registry().install(url, sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "down.example.org" in url:
            raise la.LinkError(502, "down")
        return b'{"streams": []}' if "/stream/" in url else _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    with pytest.raises(la.LinkError) as failed:
        provider.search_magnets("big buck bunny", lambda: False)
    assert sum("/stream/" in url for url in provider.asked) == 2
    assert failed.value.magnet_coverage == {"webtorrent": "not_applicable", "addons": "partial"}
    assert failed.value.message == "Some of your addons did not answer. Try again shortly."


def test_a_title_lookup_that_answered_is_not_reported_as_silence(provider, monkeypatch):
    """#10463: one catalogue answered with no match and one failed, so no torrent list was asked for."""
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "/catalog/series/" in url:
            raise la.LinkError(502, "down")
        return b'{"metas": []}'

    monkeypatch.setattr(la, "_https_fetch", fetch)
    with pytest.raises(la.LinkError) as failed:
        provider.search_magnets("fixture title", lambda: False)
    assert len(provider.asked) == 2 and not any("/stream/" in url for url in provider.asked)
    assert failed.value.magnet_coverage == {"webtorrent": "not_applicable", "addons": "partial"}
    assert failed.value.message == "Some of your addons did not answer. Try again shortly."
    assert failed.value.addon_attempts == {"addons": 2, "title_lookups": 2, "title_answers": 1,
                                           "torrent_lookups": 0, "torrent_answers": 0}


def test_a_repeat_search_keeps_the_addon_coverage_it_was_found_with(provider, monkeypatch):
    """#10463: open-film rows from memory do not turn an addon that was never asked into a cached answer."""
    _policy(monkeypatch)
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", (("Big Buck Bunny", "big-buck-bunny", B),))
    monkeypatch.setattr(la.CommandProvider, "_publisher_results", lambda self, *args: (
        [{"id": B, "title": "Big Buck Bunny", "kind": "film", "source": "Fixture publisher"}], True))
    monkeypatch.setattr(la, "_https_fetch",
                        lambda launcher, curl, url, *a, **k: provider.asked.append(url) or b'{"metas": []}')
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    first = provider.search_magnets("big buck bunny", lambda: False)
    assert first.coverage == {"webtorrent": "searched", "addons": "not_applicable"}
    calls = len(provider.asked)
    again = provider.search_magnets("big buck bunny", lambda: False)
    assert again == first and len(provider.asked) == calls and not any("/stream/" in url for url in provider.asked)
    assert again.coverage == {"webtorrent": "cached", "addons": "not_applicable"}


@pytest.mark.parametrize("down, titles, lists", [((), (1, 1), (2, 2)), (("down",), (1, 1), (2, 1)),
                                                 (("names",), (1, 0), (0, 0))], ids=["all", "one-list-down", "names-down"])
def test_only_the_host_is_told_how_many_addon_requests_were_answered(provider, monkeypatch, down, titles, lists):
    """#10463: counts of this search's requests, with no address, name or query in them."""
    _policy(monkeypatch)
    monkeypatch.setattr(sa.Registry, "active", lambda self: [
        {"url": url, "on": True, "manifest": sa.parse_manifest(json.dumps(manifest).encode())}
        for url, manifest in ((NAMES, LOOKUP), (STREAMS, _streams_for()), (DOWN, _streams_for()))])

    def fetch(launcher, curl, url, *args, **kwargs):
        if any(f"//{name}." in url for name in down):
            raise la.LinkError(502, "down")
        return b'{"streams": []}' if "/stream/" in url else _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    lookup = lambda query: [{"kind": "film", "title": "Big Buck Bunny", "year": 2008}]  # noqa: E731

    def reply(**options):
        return la.magnet_discovery_response(lambda: provider.search_magnets("big buck bunny", lambda: False),
                                            "big buck bunny", None, lookup, lambda: False, **options)

    assert "addon_attempts" not in reply()   # the default reply is a guest's
    assert reply(host=True)["addon_attempts"] == {
        "addons": 3, "title_lookups": titles[0], "title_answers": titles[1],
        "torrent_lookups": lists[0], "torrent_answers": lists[1]}


@pytest.mark.parametrize("query, known, lists, state", [
    ("fixture title", False, (0, 0), "not_applicable"),
    ("big buck bunny", True, (2, 2), "searched"),
    # How Find itself writes a film it identified on the TV: the year is not part of the name.
    ("Big Buck Bunny (2008)", True, (2, 2), "searched"),
], ids=["unknown-title", "plain-title", "title-with-year"])
def test_a_titles_addon_and_two_stream_addons_ask_for_torrents_once_the_title_is_known(
        provider, monkeypatch, query, known, lists, state):
    """#10463: 3 addons on, titles 2/2, lists 0/0 means the catalogue named nothing, not that the addons clash."""
    _policy(monkeypatch)
    for url, types in ((STREAMS, ["movie", "series", "anime"]), (DOWN, ["movie", "series"])):
        sa.Registry().install(url, sa.parse_manifest(json.dumps(
            _streams_for(types=types, idPrefixes=["tt", "kitsu"])).encode()))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "/catalog/" in url and not url.lower().endswith("/search=big%20buck%20bunny.json"):
            return b'{"metas": []}'
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    rows = provider.search_magnets(query, lambda: False)
    assert bool(rows) is known and rows.complete is True and rows.coverage["addons"] == state
    assert rows.addon_attempts == {"addons": 3, "title_lookups": 2, "title_answers": 2,
                                   "torrent_lookups": lists[0], "torrent_answers": lists[1]}
    assert sum("/stream/" in url for url in provider.asked) == lists[0]


@pytest.mark.parametrize("query, work, rank", [
    ("big buck bunny", "Big Buck Bunny (2008)", 1),
    ("Big Buck Bunny (2008)", "Big Buck Bunny (2008)", 1),
    ("big buck bunny 2008", "Big Buck Bunny (2008)", 1),
    ("Big Buck Bunny (2008)", "Big Buck Bunny", 1),
    ("tt1254207", "tt1254207", 1),
    ("Blade Runner 2049", "Blade Runner 2049 (2017)", 1),
    ("matrix", "The Matrix (1999)", 1),
    ("matrix", "The Matrix Reloaded (2003)", 0),
    # The catalogue's first answer, followed though it names something else.
    ("big buck bunny", "Bunny Hop (1999)", 0),
    ("Blade Runner 2049", "Blade Runner (1982)", 0),
    ("Blade Runner", "Blade Runner 2049 (2017)", 0),
    ("big buck bunny", None, 0),
])
def test_an_addon_release_is_a_possible_match_when_its_work_is_the_title_searched(query, work, rank):
    """#10463: a release name never equals the title, so right films were filed as a different title."""
    row = {"id": A, "title": "Some.Release.2008.1080p.BluRay.x264-GRP.mkv", "kind": "film", "addon": True, "work": work}
    assert la.magnet_search_response([row], query)["title_matches"] == {A: rank}
    assert la.magnet_search_response([{**row, "addon": False}], query)["title_matches"] == {A: 0}


@pytest.mark.parametrize("query, films", [
    ("Big Buck Bunny (2008)", ["Big Buck Bunny"]), ("sintel 2010", ["Sintel"]),
    ("the tears of steel", ["Tears of Steel"]), ("tears of steal", ["Tears of Steel"]),
    ("bunny", ["Big Buck Bunny"]), ("cosmos laundromat", ["Cosmos Laundromat"]),
    ("the", []), ("of", []), ("the of", []), ("2008", []), ("(2008)", []), ("the 2010", []), ("...", []),
    ("steel 1997", []), ("steal", []), ("man of steel", []), ("sintel trailer", []),
    ("Blade Runner 2049", []), ("1917", []),
])
def test_open_films_are_found_by_ordinary_queries_and_not_by_unrelated_ones(query, films):
    found = la._publisher_matches(query)
    assert [entry[0] for entry in found] == films
    rows = [{"id": digest, "title": title, "kind": "film"} for title, _slug, digest in la._WEBTORRENT_FILMS]
    ranks = la.magnet_search_response(rows, query)["title_matches"]   # found films must not be filed as another title
    assert {row["title"] for row in rows if ranks[row["id"]]} == set(films)


@pytest.mark.parametrize("edition_first", [True, False])
def test_release_year_and_literal_title_digits_have_separate_cache_entries(provider, monkeypatch, edition_first):
    """#10620: an edition selector changes the catalogue request even with identical tokens."""
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "/catalog/movie/" in url and url.endswith("%202008.json"):
            return b'{"metas":[{"id":"tt7654321","name":"Big Buck Bunny 2008"}]}'
        if "/stream/movie/tt7654321.json" in url:
            return json.dumps({"streams": [{"infoHash": B, "title": "Literal title"}]}).encode()
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    queries = [("Big Buck Bunny (2008)", A), ("Big Buck Bunny 2008", B)]
    if not edition_first:
        queries.reverse()
    for text, expected in queries:
        rows = provider.search_magnets(text, lambda: False)
        assert [row["id"] for row in rows] == [expected]
        assert rows.coverage["addons"] == "searched"
    calls = len(provider.asked)
    for text, expected in queries:
        rows = provider.search_magnets(text.upper().replace(" ", "  "), lambda: False)
        assert [row["id"] for row in rows] == [expected]
        assert rows.coverage["addons"] == "cached"
    assert len(provider.asked) == calls

@pytest.mark.parametrize("first, second", [("TT1254207", "tt1254207"), ("tt1254207", "Tt1254207")])
def test_imdb_case_variants_share_only_canonical_stream_results(provider, monkeypatch, first, second):
    _policy(monkeypatch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))

    def fetch(launcher, curl, url, *args, **kwargs):
        provider.asked.append(url)
        if "/catalog/" in url:
            return b'{"metas": []}'
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    found = provider.search_magnets(first, lambda: False)
    assert [r["id"] for r in found] == [A]
    assert found.coverage["addons"] == "searched"
    assert any("/stream/movie/tt1254207.json" in url for url in provider.asked)
    assert not any("/catalog/" in url for url in provider.asked)
    calls = len(provider.asked)
    again = provider.search_magnets(second, lambda: False)
    assert again == found and again.coverage["addons"] == "cached"
    assert len(provider.asked) == calls
