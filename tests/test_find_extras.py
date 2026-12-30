"""List searches and the daily source check (#9139). Fakes only: no network."""
from __future__ import annotations

import js_slice
import json
import shutil
import subprocess
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import find_extras
import find_extras_view
import link_acquisition
import magnet_sources
import stremio_addons


def _sparql(*titles):
    return json.dumps({"results": {"bindings": [
        {"filmLabel": {"value": t}, "first": {"value": "2026-11-04T00:00:00Z"}} for t in titles]}}).encode()


def _compare(ahead):
    return json.dumps({"ahead_by": ahead, "commits": [{"sha": "a" * 40}] * ahead,
                       "files": [{"filename": "getShows.py"}]}).encode()


def test_switches_default_on_persist_and_refuse_junk(tmp_path):
    features = find_extras.Features(tmp_path / "f.json")
    assert set(features.read()) == set(find_extras.FEATURES) and all(features.read().values())
    stores = dict(policy=magnet_sources.Policy(tmp_path / "p.json"), features=features)
    magnet_sources.save_settings({**magnet_sources.DEFAULT_POLICY, "find_features": {"seasons": False}}, **stores)
    assert features.read()["seasons"] is False and features.read()["health"] is True
    for bad in ({"unknown": True}, {"health": 1}, []):
        with pytest.raises(ValueError):
            magnet_sources.save_settings({**magnet_sources.DEFAULT_POLICY, "find_features": bad}, **stores)


def test_daily_pass_records_status_releases_and_new_commit_and_keeps_last_good(tmp_path, monkeypatch):
    path, asked = tmp_path / "daily.json", []
    monkeypatch.setattr(find_extras.paths, "state_dir", lambda: tmp_path)

    def fetch(url, limit):
        asked.append(url)
        if "query.wikidata.org" in url:
            return _sparql("A Film", "Q123")
        if "api.github.com" in url:
            return _compare(1)
        if "www.wikidata.org" in url:
            raise OSError("down")
        if url == find_extras.TRACKER_FEEDS[0]:
            return b"udp://a.example.org:6969/announce\n"
        return b"{}"

    # An addon address may carry a key: the check asks only its fixed hosts, never an addon.
    stremio_addons.Registry().install("https://private.example.org/key/manifest.json", stremio_addons.parse_manifest(
        json.dumps({"id": "x", "name": "Mine", "resources": ["stream"], "types": ["movie"]}).encode()))

    find_extras.run(fetch, path=path, clock=lambda: 1_798_000_000)
    seen = find_extras.snapshot(path)
    assert seen["releases"] == [{"title": "A Film", "date": "2026-11-04"}]
    assert seen["upstream"] == {"commit": "a" * 12, "files": ["getShows.py"]}
    assert seen["sources"]["Wikidata"] is False and seen["sources"]["Wikidata new releases"] is True
    assert {urlsplit(u).hostname for u in asked} == {"www.wikidata.org", "query.wikidata.org", "api.github.com", "raw.githubusercontent.com"}
    query = parse_qs(urlsplit(find_extras.releases_url(1_798_000_000)).query)["query"][0]
    assert "wd:Q11424" in query and "LIMIT 40" in query

    find_extras.run(lambda url, limit: b"x" * (limit + 1), path=path, clock=lambda: 1_798_090_000)
    later = find_extras.snapshot(path)
    assert later["releases"] == seen["releases"] and later["upstream"] == seen["upstream"]
    assert not any(later["sources"].values())
    assert seen["upstream_trackers"] == later["upstream_trackers"] == ["udp://a.example.org:6969/announce"]
    assert later["tracker_checked"] == seen["tracker_checked"] == 1_798_000_000


def test_nothing_new_upstream_clears_the_notice():
    assert find_extras.parse_upstream(_compare(0)) is None


def test_check_runs_at_most_daily_and_only_while_switched_on(tmp_path, monkeypatch):
    monkeypatch.setattr(find_extras.paths, "state_dir", lambda: tmp_path)
    runs = []

    class Runtime:
        def scope(self, **_kw):
            return None

        def submit(self, _lane, _scope, work):
            from concurrent.futures import Future
            runs.append(work)
            done = Future()
            done.set_result(None)
            return done

    monkeypatch.setattr(find_extras.task_runtime, "shared", Runtime)
    path, clock = tmp_path / "daily.json", [1_798_000_000.0]
    start = lambda: find_extras.refresh_in_background(None, path=path, clock=lambda: clock[0])  # noqa: E731
    assert start() and not start()
    clock[0] += find_extras.DAY
    find_extras.Features().save({"health": False, "new_releases": False})
    assert not start()
    find_extras.Features().save({"health": True})
    assert start() and len(runs) == 2


def test_list_parsing_covers_pasted_titles_csv_m3u_and_seasons():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = find_extras_view.script()
    pure = "const FIND_LIST_MAX=100;\n" + js_slice.functions(script, "parseFindList", "seasonTitles")
    checks = r"""
const assert=require("node:assert/strict");
assert.deepEqual(parseFindList("Nosferatu\n\n nosferatu \nMetropolis"),["Nosferatu","Metropolis"]);
assert.deepEqual(parseFindList('Date,Name,Year,Letterboxd URI\n2026-01-01,"Crouching Tiger, Hidden Dragon",2000,x'),["Crouching Tiger, Hidden Dragon"]);
assert.deepEqual(parseFindList("#EXTM3U\n#EXTINF:123,Artist - Song\n/music/a.mp3\n#EXT-X\n/music/Other Tune.mp3"),["Artist - Song","Other Tune"]);
assert.equal(parseFindList(Array.from({length:300},(_,i)=>"t"+i).join("\n")).length,100);
assert.deepEqual(seasonTitles(" Show ",2,2),["Show S02E01","Show S02E02"]);
assert.deepEqual(seasonTitles("Show",0,2),[]);
assert.deepEqual(seasonTitles("Show",1,99),[]);
"""
    subprocess.run(["node", "-"], input=pure + checks, text=True, check=True, timeout=20)


def test_daily_check_neither_starts_nor_fetches_once_access_is_removed(monkeypatch):
    """Room maintenance runs it too, behind the same fence as the tracker refresh (#8747)."""
    started, sent, active = [], [], [False]
    monkeypatch.setattr(find_extras, "refresh_in_background", started.append)
    monkeypatch.setattr(link_acquisition, "_https_fetch", lambda *a, **k: sent.append(a))
    provider = SimpleNamespace(_read_only_verified=lambda *a: True, launcher="launcher", search_curl="curl")
    refresh = link_acquisition.CommandProvider.refresh_daily
    refresh(provider, active=lambda: active[0])
    assert started == []
    active[0] = True
    refresh(provider, active=lambda: active[0])
    active[0] = False
    with pytest.raises(link_acquisition.LinkError):
        started[0]("https://archive.org/", 10)
    assert sent == []


def test_upstream_tracker_feed_mirror_order_and_validation():
    asked = []
    good = b"HTTPS://A.example.org:443/announce\n\nudp://b.example.org:6969/announce\nhttps://a.example.org/announce"

    def fetch(url, limit):
        asked.append((url, limit))
        if url == find_extras.TRACKER_FEEDS[0]:
            raise OSError("down")
        if url == find_extras.TRACKER_FEEDS[1]:
            return b"\xff"
        return good

    assert find_extras.fetch_tracker_feed(fetch) == [
        "https://a.example.org/announce", "udp://b.example.org:6969/announce"]
    assert asked == [(url, find_extras.TRACKER_MAX_BYTES) for url in find_extras.TRACKER_FEEDS]
    asked.clear()
    assert find_extras.fetch_tracker_feed(lambda url, limit: (asked.append(url), good)[1])
    assert asked == [find_extras.TRACKER_FEEDS[0]]
    assert find_extras.fetch_tracker_feed(lambda *_: b"") is None


@pytest.mark.parametrize("bad", [
    b"", b"\xff", b"<html>not a list</html>",
    b"https://127.0.0.1/announce", b"wss://a.example.org/announce",
    b"https://a.example.org/announce?key=123", b"x" * (find_extras.TRACKER_MAX_BYTES + 1),
])
def test_invalid_tracker_feed_is_refused(bad):
    with pytest.raises(ValueError):
        find_extras.parse_tracker_feed(bad)


def test_a_tracker_feed_of_valid_addresses_is_still_refused_when_too_large():
    line = b"https://a.example.org/announce\n"
    fits = line * (find_extras.TRACKER_MAX_BYTES // len(line))
    assert find_extras.parse_tracker_feed(fits) == ["https://a.example.org/announce"]
    with pytest.raises(ValueError, match="feed size"):
        find_extras.parse_tracker_feed(fits + line)


def test_tracker_cache_respects_daily_health_switch_and_does_not_change_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(find_extras.paths, "state_dir", lambda: tmp_path)
    policy = magnet_sources.Policy()
    before = policy.save({**magnet_sources.DEFAULT_POLICY, "trackers": ["https://mine.example.org/announce"]})
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return b"https://a.example.org/announce" if url in find_extras.TRACKER_FEEDS else b"{}"

    find_extras.run(fetch)
    assert find_extras.snapshot()["upstream_trackers"] == ["https://a.example.org/announce"]
    assert policy.read() == before
    assert "upstream_trackers" not in magnet_sources.shared_snapshot()["find_daily"]
    find_extras.Features().save({"health": False})
    asked.clear()
    find_extras.run(fetch)
    assert not set(asked).intersection(find_extras.TRACKER_FEEDS)
    assert policy.read() == before
