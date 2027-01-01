"""#10479: the host's own indexers: the private list, resting, searching, and who sees what."""
import http.server
import json
import logging
import os
import re
import stat
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import indexers as ix
import link_acquisition as la
import magnet_cache
import magnet_sources
import stremio_addons as sa
from torznab import Fault

KEY = "sentinel-key-0123456789"
A, B = "a" * 40, "b" * 40
CAPS = ('<caps><server title="Prowlarr"/><limits max="100"/><searching><search available="yes" supportedParams="q"/>'
        '<tv-search available="yes" supportedParams="q,season,ep"/></searching><categories>'
        '<category id="2000"/><category id="5000"/><category id="4000"/></categories></caps>').encode()


def feed(*items) -> bytes:
    rows = "".join(f"<item><title>{title}</title>{rest}</item>" for title, rest in items)
    return ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>' + rows + "</channel></rss>").encode()


def hashed(digest, seeders=5):
    return (f'<size>700</size><torznab:attr name="infohash" value="{digest}"/>'
            f'<torznab:attr name="seeders" value="{seeders}"/>')


@pytest.fixture
def app():
    """A synthetic Prowlarr on loopback: ``answers[t]`` is bytes, or a function given the handler."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            kind = parse_qs(url.query).get("t", [url.path])[0]
            self.server.seen.append((kind, parse_qs(url.query)))
            answer = self.server.answers.get(kind, b"")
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
    one.answers, one.seen = {"caps": CAPS, "search": feed(("Big Buck Bunny", hashed(A)))}, []
    thread = threading.Thread(target=one.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    one.url = f"http://127.0.0.1:{one.server_port}/1/api"
    yield one
    one.shutdown()
    one.server_close()
    thread.join(2)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(ix.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(ix, "HEALTH", ix.Health())
    return ix.Registry()


def names_port(text, port):
    """Whether it gives the port away. Its digits inside a longer number, such as a timestamp, do not count."""
    return re.search(rf"(?<![0-9a-f.]){port}(?![0-9a-f])", text) is not None


def connect(app, name="My Prowlarr", **extra):
    return ix.change({"action": "save", "kind": "other", "name": name, "address": app.url, "key": KEY, **extra})


def status(code, **headers):
    def reply(handler):
        handler.send_response(code)
        for name, value in headers.items():
            handler.send_header(name.replace("_", "-"), value)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
    return reply


# ---------------------------------------------------------------- the private list

def test_test_and_save_asks_the_indexer_first_and_keeps_what_it_offers(app, registry):
    done = connect(app)
    assert done["ok"] and done["saved"] and done["message"] == "Prowlarr answered, so it is saved."
    [entry] = registry.read()
    assert (entry.name, entry.key, entry.on, entry.asked_categories) == ("My Prowlarr", KEY, True, [2000, 5000])
    assert app.seen == [("caps", {"t": ["caps"], "apikey": [KEY]})]
    [shown] = ix.snapshot()["indexers"]
    assert shown["has_key"] and shown["state"] == "On. It answered last time."
    assert KEY not in json.dumps([done, ix.snapshot()]) + repr(entry)


@pytest.mark.skipif(os.name == "nt", reason="owner-only modes are a POSIX promise")
def test_the_list_is_readable_by_its_owner_only_and_refused_otherwise(app, registry):
    connect(app)
    assert stat.S_IMODE(registry.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(registry.path.parent.stat().st_mode) == 0o700
    registry.path.chmod(0o644)
    with pytest.raises(OSError) as refused:
        registry.read()
    assert KEY not in str(refused.value)
    assert ix.snapshot()["indexers"] == [] and "could not be read" in ix.snapshot()["problem"]
    registry.path.chmod(0o600)
    moved = registry.path.with_name("elsewhere.json")
    registry.path.rename(moved)
    registry.path.symlink_to(moved)
    with pytest.raises(OSError):
        registry.read()


@pytest.mark.parametrize("damage", [
    b"{", b"[]", b'{"schema": 2, "indexers": []}', b"\xff", b"[" * 5000,
    b'{"schema": 1, "indexers": [{"id": "x"}]}', b'{"schema": 1, "indexers": 5}',
])
def test_a_damaged_list_is_a_fault_and_never_an_empty_list(registry, damage):
    assert registry.read() == []
    registry.edit(lambda entries: entries)
    registry.path.write_bytes(damage)
    with pytest.raises(OSError):
        registry.read()


@pytest.mark.parametrize("answer,words", [
    (b'<error code="100" description="private words"/>', "did not accept the API key"),
    (status(401), "did not accept the API key"), (status(302, Location="http://example.org/"), "never follows"),
    (b"<html>sign in</html>", "not a torrent site"), (status(500), "fault of its own"),
])
def test_nothing_is_saved_unless_the_indexer_answered(app, registry, answer, words):
    app.answers["caps"] = answer
    done = connect(app)
    assert not done["ok"] and not done["saved"] and words in done["message"] and done["message"].endswith("Nothing was saved.")
    assert "private words" not in done["message"] and KEY not in done["message"]
    assert registry.read() == []


def test_a_saved_key_is_never_sent_to_a_new_place(app, registry):
    ident = connect(app)["id"]
    before = len(app.seen)
    with pytest.raises(ValueError, match="enter the API key again"):
        ix.change({"action": "save", "kind": "other", "id": ident, "name": "x", "address": "http://127.0.0.1:9/1/api", "key": ""})
    assert len(app.seen) == before
    renamed = ix.change({"action": "save", "kind": "other", "id": ident, "name": "Renamed", "address": app.url, "key": ""})
    [entry] = registry.read()
    assert renamed["ok"] and (entry.id, entry.name, entry.key) == (ident, "Renamed", KEY)


def test_switch_categories_test_and_remove(app, registry):
    ident = connect(app)["id"]
    ix.change({"action": "categories", "id": ident, "categories": [2000]})
    assert registry.read()[0].asked_categories == [2000]
    ix.change({"action": "switch", "id": ident, "on": False})
    assert registry.active() == [] and ix.snapshot()["indexers"][0]["state"] == "Off. Kept, but not searched."
    app.answers["caps"] = status(503)
    tested = ix.change({"action": "test", "id": ident})
    assert not tested["ok"] and "asked for a pause" in tested["message"]
    ix.change({"action": "remove", "id": ident})
    assert registry.read() == [] and KEY not in registry.path.read_text()


@pytest.mark.parametrize("body", [
    None, {}, {"action": "drop"}, {"action": "test"}, {"action": "test", "id": "0" * 16}, {"action": "remove", "id": 5},
    {"action": "save", "kind": "other", "name": "", "address": "http://localhost:1", "key": ""},
    {"action": "save", "kind": "other", "name": "x", "address": "http://example.org/", "key": KEY},
    {"action": "save", "kind": "other", "name": "x", "address": "http://localhost:1", "key": "two words"},
    {"action": "save", "kind": "other", "name": "x", "address": "http://localhost:1", "key": KEY, "on": True},
])
def test_an_action_that_makes_no_sense_is_refused(registry, body):
    with pytest.raises(ValueError) as refused:
        ix.change(body)
    assert KEY not in str(refused.value) and registry.read() == []


# ---------------------------------------------------------------- resting

class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_a_long_retry_after_survives_a_later_shorter_failure():   # 9927
    clock = Clock()
    health = ix.Health(clock)
    first, second = health.begin("a", 5), health.begin("a", 5)
    health.finish(first, Fault("busy", 600))
    health.finish(second, Fault("status"))
    assert health.view("a") == ("status", 600)
    clock.now += 599
    assert health.begin("a", 5) is None
    clock.now += 2
    assert health.begin("a", 5) is not None


def test_an_older_success_does_not_end_a_rest_a_newer_request_earned():   # 9931
    clock = Clock()
    health = ix.Health(clock)
    older = health.begin("a", 5)
    clock.now += 1
    newer = health.begin("a", 5)
    clock.now += 1
    health.finish(newer, Fault("status"))
    health.finish(older)
    assert health.view("a")[1] > 0 and health.begin("a", 5) is None


def test_overlapping_outcomes_never_leave_a_half_updated_state():   # 9931
    health = ix.Health()
    begin = threading.Barrier(8)

    def work():
        begin.wait()
        for _ in range(200):
            request = health.begin("a", 5, anyway=True)
            health.finish(request, Fault("status", 100))
    threads = [threading.Thread(target=work) for _ in range(8)]
    [one.start() for one in threads]
    [one.join(10) for one in threads]
    last, rest = health.view("a")
    assert last == "status" and 100 <= rest <= ix.MAX_BACKOFF
    assert not health._states["a"].running and health._states["a"].failures == 8


def test_an_indexer_that_hangs_past_the_limit_is_rested_by_the_waiting_search(registry, app, monkeypatch):   # 9771
    connect(app)
    entries, release, asked = registry.active(), threading.Event(), []

    def stuck(*_args, **_kwargs):
        asked.append(1)
        release.wait(20)
        raise Fault("slow")

    monkeypatch.setattr(ix.torznab, "ask", stuck)
    monkeypatch.setattr(ix, "MIN_OVERRUN_SECONDS", 0.05)
    try:
        began = time.monotonic()
        found = ix.Search("bunny", entries, lambda: False, began + 0.3).finish()
        assert time.monotonic() - began < 2.0
        assert found.coverage == "incomplete" and found.report == {
            "enabled": 1, "asked": 1, "answered": 0, "failed": 1, "resting": 0}
        again = ix.Search("bunny", entries, lambda: False, time.monotonic() + 0.3).finish()
        assert again.coverage == "resting" and again.report["resting"] == 1 and len(asked) == 1
    finally:
        release.set()


def test_two_overruns_rest_an_indexer_and_a_late_answer_does_not_undo_it():
    clock = Clock()
    health = ix.Health(clock)
    for _ in range(ix.OVERRUN_LIMIT):
        request = health.begin("a", 5, anyway=True)
        health.expire(request)
        health.finish(request)          # the late answer
    assert health.view("a") == ("slow", ix.BACKOFF)


# ---------------------------------------------------------------- searching

@pytest.fixture
def provider(monkeypatch, registry):
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    policy = {**magnet_sources.DEFAULT_POLICY, "trackers": []}
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: dict(policy))

    def fetch(*_args, **_kwargs):
        raise AssertionError("an indexer must never be asked through the internet worker")

    monkeypatch.setattr(la, "_https_fetch", fetch)
    sa.forget_hints()
    one = object.__new__(la.CommandProvider)
    one.launcher, one.search_curl = "/bin/true", "/bin/true"
    return one


def test_an_indexer_alone_makes_find_work_and_reports_what_it_did(app, provider):
    connect(app)
    streamed = []
    found = provider.search_magnets("big buck bunny", lambda: False, lambda source, rows: streamed.append((source, rows)))
    assert [row["id"] for row in found] == [A]
    assert found.coverage == {"webtorrent": "not_applicable", "addons": "not_configured", "indexers": "searched"}
    assert found.indexer_report == {"enabled": 1, "asked": 1, "answered": 1, "failed": 0, "resting": 0}
    assert [(source, [row["id"] for row in rows]) for source, rows in streamed] == [("indexers", [A])]
    row = found[0]
    assert (row["source"], row["indexer"], row["reported_seeders"], row["seeders"]) == ("Indexer", True, 5, None)
    assert app.seen[-1] == ("search", {"t": ["search"], "q": ["big buck bunny"], "limit": ["100"],
                                       "cat": ["2000,5000"], "apikey": [KEY]})
    again = provider.search_magnets("big buck bunny", lambda: False)
    assert again.coverage["indexers"] == "cached" and len(app.seen) == 2


def test_an_episode_is_asked_for_as_one(app, provider):
    connect(app)
    app.answers["tvsearch"] = feed(("Show S01E02", hashed(B)))
    found = provider.search_magnets("show s01e02", lambda: False)
    assert [row["id"] for row in found] == [B]
    assert app.seen[-1][1]["season"] == ["1"] and app.seen[-1][1]["ep"] == ["2"]


def test_no_results_and_no_answer_are_told_apart(app, provider):
    connect(app)
    app.answers["search"] = feed()
    empty = provider.search_magnets("nothing here", lambda: False)
    assert list(empty) == [] and empty.complete and empty.coverage["indexers"] == "no_torrents"
    app.answers["search"] = status(500)
    with pytest.raises(la.LinkError) as refused:
        provider.search_magnets("another title", lambda: False)
    assert refused.value.message == "Your indexers did not answer. Try again shortly."
    assert refused.value.magnet_coverage["indexers"] == "incomplete"
    with pytest.raises(la.LinkError) as resting:
        provider.search_magnets("a third title", lambda: False)
    assert "resting" in resting.value.message and resting.value.magnet_coverage["indexers"] == "resting"


def test_an_indexer_is_not_blamed_for_a_lookup_it_does_not_offer(app, provider):
    connect(app)
    found = provider.search_magnets("tt1254207", lambda: False)
    assert found.coverage["indexers"] == "no_title_lookup" and len(app.seen) == 1


def test_a_changed_indexer_is_not_answered_from_the_older_answer(app, provider):
    ident = connect(app)["id"]
    provider.search_magnets("big buck bunny", lambda: False)
    ix.change({"action": "categories", "id": ident, "categories": [2000]})
    asked = len(app.seen)
    provider.search_magnets("big buck bunny", lambda: False)
    assert len(app.seen) == asked + 1


def test_an_unreadable_list_does_not_stop_the_other_sources(registry, provider):
    registry.edit(lambda entries: entries)
    registry.path.write_bytes(b"{")
    with pytest.raises(la.LinkError) as refused:
        provider.search_magnets("big buck bunny", lambda: False)
    assert refused.value.status == 503 and "indexers" not in refused.value.magnet_coverage


def torrent_file(name=b"Film.mkv") -> bytes:
    info = (b"d6:lengthi5000000e4:name%d:%s12:piece lengthi16384e6:pieces6120:" % (len(name), name)) + b"p" * 6120 + b"e"
    return b"d4:info" + info + b"e"


def test_a_result_with_only_a_torrent_file_is_read_when_picked_and_checked_like_an_upload(app, provider):
    import torrent_intake
    connect(app)
    link = f"http://127.0.0.1:{app.server_port}/1/download?apikey={KEY}&amp;link=x"
    app.answers["search"] = feed(("Film", f'<enclosure url="{link}" type="application/x-bittorrent"/>'))
    [row] = provider.search_magnets("film", lambda: False)
    assert ix.TICKET.match(row["id"]) and KEY not in json.dumps(row)
    app.answers["/1/download"] = torrent_file()
    expected = torrent_intake.inspect_file(torrent_file())["url"]
    assert torrent_intake.listed(row["id"]) == expected == torrent_intake.listed(row["id"])
    assert [kind for kind, _ in app.seen].count("/1/download") == 1   # a repeated pick is the same torrent
    app.answers["search"] = feed(("Program", f'<guid>2</guid><enclosure url="{link}2" type="application/x-bittorrent"/>'))
    [other] = provider.search_magnets("program", lambda: False)
    app.answers["/1/download"] = torrent_file(b"setup.exe")
    with pytest.raises(la.LinkError):
        torrent_intake.listed(other["id"])
    app.answers["/1/download"] = status(302, Location="http://example.org/")
    with pytest.raises(la.LinkError) as refused:
        torrent_intake.listed(other["id"])
    assert KEY not in refused.value.message and "example.org" not in refused.value.message
    with pytest.raises(la.LinkError) as gone:
        torrent_intake.listed("file-" + "0" * 40)
    assert gone.value.status == 410


def test_a_result_without_an_infohash_is_never_measured_as_if_it_had_one(provider, monkeypatch):
    asked = []
    monkeypatch.setattr(la.tracker_book.Book, "owner_ranked", lambda *_a, **_k: ["https://tracker.example.org/announce"])
    monkeypatch.setattr(la.tracker_probe, "seeders_many", lambda _f, _r, ids: asked.extend(ids) or {A: 3})
    rows = [{"id": A, "seeders": None}, {"id": "file-" + B, "seeders": None}]
    provider._measure_seeds(rows, {"trackers": []}, lambda: False)
    assert asked == [A]


# ---------------------------------------------------------------- who sees what

@pytest.fixture
def rig():
    from test_portal import PortalRig
    value = PortalRig()
    yield value
    value.server.shutdown()
    value.server.server_close()


def test_only_the_host_reaches_indexer_settings_and_no_reply_holds_the_key(rig, app, registry):
    from test_portal import PIN, decode
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host, guest = f"sc_portal_session={host_token}", f"sc_portal_session={guest_token}"
    origin, path = f"http://{rig.host}", "/api/settings/magnets"
    save = {"indexer": {"action": "save", "kind": "other", "name": "Mine", "address": app.url, "key": KEY}}
    for body in (save, {"indexer": {"action": "test", "id": "0" * 16}}, {"test_dht": True}):
        assert rig.request("POST", path, body, cookie=guest, csrf=guest_csrf, origin=origin)[0] == 403
    assert rig.request("GET", path, cookie=guest)[0] == 403
    assert rig.request("POST", path, save, cookie=host, origin=origin)[0] == 403                       # no CSRF token
    assert rig.request("POST", path, save, cookie=host, csrf=host_csrf, origin="http://evil.example")[0] == 403
    assert app.seen == [] and registry.read() == []
    code, raw, _ = rig.request("POST", path, save, cookie=host, csrf=host_csrf, origin=origin)
    body = decode(raw)
    assert code == 200 and body["indexer_test"]["saved"] and body["indexers"]["indexers"][0]["name"] == "Mine"
    assert body["policy"] == magnet_sources.Policy().read()    # nothing else was saved
    replies = [raw, rig.request("GET", path, cookie=host)[1]]
    bad = {"indexer": {"action": "save", "kind": "other", "name": "x", "address": app.url + "?apikey=" + KEY, "key": KEY}}
    code, raw, _ = rig.request("POST", path, bad, cookie=host, csrf=host_csrf, origin=origin)
    assert code == 400
    replies.append(raw)
    assert all(KEY not in str(decode(one)) for one in replies)
    for route in ("/api/find/links", "/api/status"):
        shown = json.dumps(decode(rig.request("GET", route, cookie=guest)[1]))
        assert KEY not in shown and not names_port(shown, app.server_port) and "Mine" not in shown


def test_a_guest_searches_and_picks_a_torrent_only_result_through_the_real_routes(rig, app, provider, tmp_path):
    from test_link_acquisition import FakeProvider
    from test_portal import PIN, decode
    connect(app, name="Private Name")
    link = f"http://127.0.0.1:{app.server_port}/1/download?apikey={KEY}"
    app.answers["search"] = feed(("Night Film 1968", f'<size>700</size><enclosure url="{link}" type="application/x-bittorrent"/>'))
    app.answers["/1/download"] = torrent_file()
    downloads = FakeProvider()                      # accepts a download and holds it
    downloads.magnet_search_available = lambda: True
    downloads.search_magnets = provider.search_magnets
    jobs = la.LinkJobs(tmp_path / "jobs", downloads, lambda owner, path: None, rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
        with_guest = {"cookie": f"sc_portal_session={token}", "csrf": csrf, "origin": f"http://{rig.host}"}
        code, raw, _ = rig.request("POST", "/api/search/magnets", {"q": "night film"}, **with_guest)
        body = decode(raw)
        assert code == 200, body
        assert body["results"], body
        [row] = body["results"]
        assert (row["title"], row["size"], row["source"]) == ("Night Film 1968", 700, "Indexer")
        assert body["magnet_coverage"]["indexers"] == "searched" and "indexer_report" not in body
        assert not any(secret in json.dumps(body) for secret in (*SECRETS, str(app.server_port)))
        pick = {"url": row["id"], "request_id": "pick-1"}
        code, raw, _ = rig.request("POST", "/api/link-jobs", pick, **with_guest)
        assert code == 202, decode(raw)
        again = decode(rig.request("POST", "/api/link-jobs", pick, **with_guest)[1])
        assert again["id"] == decode(raw)["id"]                       # a repeated request is the same download
        [job] = jobs.snapshot()
        assert "Night Film 1968" in job["title"] and KEY not in json.dumps(job)
        code, raw, _ = rig.request("POST", "/api/link-jobs", {"url": "file-" + "0" * 40, "request_id": "pick-2"}, **with_guest)
        assert code == 410 and "Search again" in decode(raw)["error"]
    finally:
        downloads.resume.set()
        jobs.close()


@pytest.mark.parametrize("allowed", [True, False], ids=["host-allows-magnets", "host-switched-magnets-off"])
def test_a_picked_torrent_file_waits_for_a_worker_exactly_as_a_magnet_does(rig, app, provider, tmp_path, allowed):
    """Without a ready worker the pick is one waiting row (#10581); switched off, the indexer is not asked."""
    from test_link_blocked_rows import Provider
    from test_portal import PIN, decode
    connect(app)
    link = f"http://127.0.0.1:{app.server_port}/1/download?apikey={KEY}"
    app.answers["search"] = feed(("Night Film 1968", f'<size>700</size><enclosure url="{link}" type="application/x-bittorrent"/>'))
    app.answers["/1/download"] = torrent_file()
    [row] = provider.search_magnets("night film", lambda: False)
    downloads = Provider(kinds=("magnet",) if allowed else ())
    jobs = la.LinkJobs(tmp_path / "jobs", downloads, lambda owner, path: None, rig.server.session_key_active)
    rig.server.link_jobs = jobs
    try:
        token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
        code, raw, _ = rig.request("POST", "/api/link-jobs", {"url": row["id"], "request_id": "pick-1"},
                                   cookie=f"sc_portal_session={token}", csrf=csrf, origin=f"http://{rig.host}")
        fetched = [kind for kind, _ in app.seen].count("/1/download")
        assert downloads.calls == []
        if allowed:
            assert code == 202 and decode(raw)["message"] == "Saved in Up Next. " + la.BLOCKED_MESSAGE
            [job] = jobs.snapshot()
            assert job["stage"] == "blocked" and "Night Film 1968" in job["title"] and fetched == 1
        else:
            assert code == 503 and jobs.snapshot() == [] and fetched == 0
    finally:
        jobs.close()


def test_a_year_in_brackets_is_another_answer_to_remember_than_a_year_in_the_title(app, provider):
    """The cached answer is kept per edition (#10620) with an indexer connected too."""
    connect(app)
    for text in ("Big Buck Bunny (2008)", "Big Buck Bunny (1999)", "Big Buck Bunny 2008", "Big Buck Bunny (2008)"):
        provider.search_magnets(text, lambda: False)
    assert [kind for kind, _ in app.seen].count("search") == 3


@pytest.mark.parametrize("kept", [False, True], ids=["nothing-held", "earlier-rows-held"])
def test_only_the_host_is_told_how_many_torrent_sites_were_asked(app, provider, kept):
    """The count says how many sites the host has, so it follows the addon counts' rule (#10463)."""
    connect(app)

    def reply(host, on_source=None):
        return la.magnet_discovery_response(
            lambda: provider.search_magnets("big buck bunny", lambda: False, on_source), "big buck bunny", None,
            lambda _query: [{"kind": "film", "title": "Big Buck Bunny", "year": 2008}], lambda: False, host=host)

    if kept:
        assert reply(True)["indexer_report"] == {"enabled": 1, "asked": 1, "answered": 1, "failed": 0, "resting": 0}
        assert "indexer_report" not in reply(False)
    for host in (True, False):   # a refresh that fails says so too, with or without earlier rows
        ix.HEALTH.forget(ix.Registry().read()[0].id)
        app.answers["search"] = status(500)
        body = reply(host, lambda _source, _rows: None)
        assert bool(body["results"]) is kept and body["magnet_coverage"]["indexers"] == "incomplete"
        assert body.get("indexer_report") == (
            {"enabled": 1, "asked": 1, "answered": 0, "failed": 1, "resting": 0} if host else None)


STREAMS = "https://streams.example.org/manifest.json"


@pytest.fixture
def addon(provider, monkeypatch):
    """A torrent-listing addon beside the indexer; ``state["down"]`` makes it fail."""
    from test_stremio_addon_search import MANIFEST, _answers
    state = {"down": False}

    def fetch(_launcher, _curl, url, *_args, **_kwargs):
        if state["down"]:
            raise la.LinkError(502, "down")
        return _answers(url)

    monkeypatch.setattr(la, "_https_fetch", fetch)
    sa.Registry().install(STREAMS, sa.parse_manifest(MANIFEST))
    return state


def test_an_addon_and_an_indexer_answer_together(app, provider, addon):
    connect(app)
    app.answers["search"] = feed(("Big Buck Bunny", hashed(A, 900)), ("Big Buck Bunny 720p", hashed(B, 3)),
                                 ("Big Buck Bunny 480p", f'<torznab:attr name="infohash" value="{"c" * 40}"/>'))
    found = provider.search_magnets("big buck bunny", lambda: False)
    assert sorted(row["id"] for row in found) == [A, B, "c" * 40]
    [shared] = [row for row in found if row["id"] == A]
    assert "indexer" not in shared and shared["reported_seeders"] == 40       # the addon named it first
    assert found.complete and found.coverage["addons"] == found.coverage["indexers"] == "searched"


def test_one_failing_source_never_discards_the_other(app, provider, addon):
    connect(app)
    app.answers["search"] = status(500)
    found = provider.search_magnets("big buck bunny", lambda: False)
    assert [row["id"] for row in found] == [A] and not found.complete
    assert (found.coverage["addons"], found.coverage["indexers"]) == ("searched", "incomplete")
    ix.HEALTH.forget(ix.Registry().read()[0].id)
    app.answers["search"], addon["down"] = feed(("Big Buck Bunny 720p", hashed(B))), True
    found = provider.search_magnets("big buck bunny 720p", lambda: False)
    assert [row["id"] for row in found] == [B] and not found.complete
    assert (found.coverage["addons"], found.coverage["indexers"]) == ("incomplete", "searched")


SECRETS = (KEY, "Private Name")


@pytest.mark.parametrize("answer", [
    feed(("Big Buck Bunny", hashed(A))), feed(("Film", '<enclosure url="http://127.0.0.1:1/x?apikey=%s"/>' % KEY)),
    status(500), status(401), status(429, Retry_After="60"), status(302, Location=f"http://example.org/?apikey={KEY}"),
    f'<error code="900" description="{KEY}"/>'.encode(), b"<broken",
])
def test_no_reply_log_or_error_ever_holds_the_key_or_the_address(app, provider, answer, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    connect(app, name="Private Name")
    app.answers["search"] = answer
    said = []
    try:
        payload = la.magnet_discovery_response(
            lambda: provider.search_magnets("big buck bunny", lambda: False, lambda source, rows: said.append((source, rows))),
            "big buck bunny", None, lambda query: [], lambda: False)
    except la.LinkError as exc:   # what the page is sent when nothing at all came back
        payload = {"error": exc.message, "magnet_coverage": exc.magnet_coverage}
    output = capsys.readouterr()
    everything = json.dumps([payload, said], default=str) + caplog.text + output.out + output.err
    for secret in (*SECRETS, app.url, f"127.0.0.1:{app.server_port}"):
        assert secret not in everything
    assert payload["magnet_coverage"]["indexers"] in {"searched", "no_torrents", "incomplete"}


def test_no_export_holds_the_key_the_name_or_the_address(app, rig, registry, tmp_path):
    import diagnose_bundle
    from test_portal import PIN, decode
    connect(app, name="Private Name")
    bundles = [diagnose_bundle.write_bundle(tmp_path, tmp_path / "out" / "diag.json").read_text(),
               diagnose_bundle.write_default(tmp_path, tmp_path / "home").read_text()]
    token, _, _ = rig.server.login("127.0.0.1", PIN, "Host")
    code, raw, _ = rig.request("GET", "/api/export", cookie=f"sc_portal_session={token}")
    assert code == 200
    bundles.append(json.dumps(decode(raw)))
    for bundle in bundles:
        assert not any(secret in bundle for secret in (*SECRETS, f"127.0.0.1:{app.server_port}"))


# ---------------------------------------------------------------- the page

def test_the_page_sets_indexer_text_as_text_and_names_the_two_groups():
    import indexers_view
    import magnet_settings_view
    panel, script = magnet_settings_view.panel_html(), indexers_view.SCRIPT
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "outerHTML" not in script
    assert panel.index("Where results come from") < panel.index('id="indexerSection"') < panel.index('id="addonSection"') \
        < panel.index("How downloads find people") < panel.index('id="magnetSettingTrackers"') < panel.index('id="dhtTest"')
    assert 'id="indexerKey" type="password"' in panel and "Usenet" in panel and "needs none of it" in panel


def test_find_labels_indexer_rows_and_coverage():
    import shutil
    import subprocess
    import js_slice
    from portal_page_js import JS
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = JS.index("  const seedRank=result=>{")
    source = JS[start:JS.index("  function expireSeeds(", start)] + js_slice.functions(JS, "magnetCoverageNote")
    checks = r"""
const assert=require("node:assert/strict");
const seedSeen=new Map(),SEED_FRESH_MS=900000;function scheduleSeedExpiry(){}
assert.equal(seedText({id:"a",seeders:null,seed_provenance:"provider",reported_seeders:5,indexer:true}),"5 seeds (reported by indexer)");
const report={enabled:3,asked:2,answered:1,failed:1,resting:1};
assert.equal(magnetCoverageNote({addons:"searched",indexers:"partial"},report),"Addons: checked · Indexers: 1 of 3 answered, 1 failed, 1 resting");
assert.equal(magnetCoverageNote({indexers:"searched"},report),"Indexers: checked");
assert.equal(magnetCoverageNote({indexers:"resting"},report),"Indexers: resting after a fault, not asked");
assert.equal(magnetCoverageNote({indexers:"partial"}),"Indexers: partial");
"""
    ran = subprocess.run(["node", "-"], input=source + checks, text=True, capture_output=True, timeout=10)
    assert ran.returncode == 0, ran.stderr


def test_find_sends_a_torrent_only_row_by_name_and_offers_no_magnet_to_copy():
    from portal_page_js import JS
    assert JS.count('/^(?:file-)?[a-f0-9]{40}$/.test(result.id)') == 2
    assert 'if(!result.id.startsWith("file-")){actions.append(copy);info.append(link)}' in JS
    assert '{...(result.id.startsWith("file-")?{url:result.id}:{url:"magnet:?xt=urn:btih:"+result.id}),' in JS


def dht_socket(reply):
    class Socket:
        sent = b""

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def settimeout(self, _seconds):
            pass

        def connect(self, where):
            assert where == ("93.184.216.34", 6881)

        def send(self, data):
            Socket.sent = data

        def recv(self, _most):
            if reply is None:
                raise TimeoutError
            return reply(Socket.sent)
    return lambda *_args: Socket()


@pytest.mark.parametrize("address,reply,ok", [
    ("93.184.216.34", lambda sent: b"d1:rd2:id20:" + b"n" * 20 + b"e1:t2:" + sent[sent.index(b"1:t2:") + 5:][:2] + b"1:y1:re", True),
    ("93.184.216.34", lambda _sent: b"d1:rde1:t2:??1:y1:re", False), ("93.184.216.34", lambda _sent: b"nonsense", False),
    ("93.184.216.34", None, False), ("192.168.1.1", None, False),
])
def test_the_dht_test_believes_only_a_matching_answer(address, reply, ok):
    import tracker_probe
    done = tracker_probe.dht_check(resolver=lambda *_a, **_k: [(0, 0, 0, "", (address, 6881))], make=dht_socket(reply))
    assert done["ok"] is ok and done["message"]
