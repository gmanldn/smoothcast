"""#8932: TMDB posters and synopses under failure, abuse and secrecy. Offline fake TMDB only."""
from __future__ import annotations

import json
import logging
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import find_film_tmdb
import find_watch
import portal_catalogue_art
import portal_find_watch
import task_runtime
from test_portal import PIN, PortalRig, decode

KEY = "feedfacecafebeef0123456789abcdef"
FILM = {"kind": "film", "title": "Alien", "year": 1979, "match_rank": 2}
ROW = {"title": "Alien", "release_date": "1979-05-25", "poster_path": "/abc_1.jpg", "overview": "A crew wakes."}


class Tmdb:
    """Records every request; ``reply`` is bytes, a results list, or an exception."""

    def __init__(self, reply=(ROW,)):
        self.urls, self.reply = [], reply

    def __call__(self, url, timeout=None, max_bytes=None):
        self.urls.append(url)
        if isinstance(self.reply, BaseException):
            raise type(self.reply)("failed: " + url)  # a real transport error can quote the key
        if isinstance(self.reply, (bytes, str)):
            return self.reply
        return json.dumps({"results": list(self.reply)}).encode()


@pytest.fixture
def runtime():
    found = task_runtime.Runtime()
    yield found
    found.shutdown(0.5)


def _service(tmp_path, runtime, get, **kwargs):
    service = find_watch.WatchService(tmp_path / "tmdb.json", http_get=get, runtime=runtime, **kwargs)
    service.set_key(KEY)
    return service


@pytest.mark.parametrize("reply", [
    b"", b"<html>too busy</html>", b"[]", b"null", b"\xff\xfe", b"[" * 100000,
    b"x" * (256 * 1024 + 1), TimeoutError(), OSError(), ValueError(), RuntimeError()])
def test_a_provider_fault_changes_nothing_and_is_not_asked_again_at_once(tmp_path, runtime, reply):
    get = Tmdb(reply)
    service = _service(tmp_path, runtime, get)
    assert service.film_details([FILM]) == [FILM]
    assert service.film_details([FILM]) == [FILM]
    assert len(get.urls) == 1


@pytest.mark.parametrize("reply", [
    b"{}", b'{"results": null}', b'{"results": {"a": 1}}', b'{"status_code": 7}',
    [None, 1, "x", [], {}], [{"title": None, "release_date": None}], [{**ROW, "release_date": ""}]])
def test_a_well_formed_but_useless_reply_fills_nothing(tmp_path, runtime, reply):
    assert _service(tmp_path, runtime, Tmdb(reply)).film_details([FILM]) == [FILM]


@pytest.mark.parametrize("path", [
    None, 5, "", "abc.jpg", "//evil.example/a.jpg", "/../secret.jpg", "/a/b.jpg", "/a.png", "/a.svg",
    "/a.jpg?api_key=1", "/a.jpg#x", "/%2e%2e.jpg", "/" + "a" * 161 + ".jpg", "https://evil.example/a.jpg"])
def test_an_unexpected_poster_path_keeps_the_synopsis_but_no_picture(tmp_path, runtime, path):
    work = _service(tmp_path, runtime, Tmdb([{**ROW, "poster_path": path}])).film_details([FILM])[0]
    poster = work.get("poster_url")
    assert poster is None or poster.startswith("https://image.tmdb.org/t/p/w500/") and ".." not in poster
    if path != "/a.jpg?api_key=1" and path != "/a.jpg#x":
        assert poster is None
    assert work["description"] == "A crew wakes."


@pytest.mark.parametrize("url", [
    "http://image.tmdb.org/t/p/w500/a.jpg", "https://image.tmdb.org:443/t/p/w500/a.jpg",
    "https://u@image.tmdb.org/t/p/w500/a.jpg", "https://image.tmdb.org.evil.example/t/p/w500/a.jpg",
    "https://image.tmdb.org/t/p/w500/a.jpg#x", "https://image.tmdb.org/t/p/w501/a.jpg",
    "https://image.tmdb.org/t/p/w500/a%2fb.jpg", "https://image.tmdb.org/t/p/w500/a.jpg/..",
    "https://api.themoviedb.org/t/p/w500/a.jpg", "file:///t/p/w500/a.jpg", None, 7, b"x"])
def test_the_poster_fetcher_refuses_other_addresses(url):
    assert portal_catalogue_art.image_url(url) is None


@pytest.mark.parametrize("overview,expected", [
    (None, None), (7, None), ("", None), ("x" * 16001, None),
    ("see http://evil.example/a?b=1 \x00\x1b[31m\nnow", "see [31m now"), ("y" * 4000, "y" * 500)])
def test_the_synopsis_is_bounded_plain_text(tmp_path, runtime, overview, expected):
    work = _service(tmp_path, runtime, Tmdb([{**ROW, "overview": overview}])).film_details([FILM])[0]
    assert work.get("description") == expected


def test_only_dated_films_are_looked_up_and_no_more_than_eight(tmp_path, runtime):
    get = Tmdb([])
    service = _service(tmp_path, runtime, get)
    unusable = [{"kind": "music", "title": "Alien", "year": 1979}, {"kind": "film", "title": "Alien"},
                {"kind": "film", "title": "Alien", "year": True}, {"kind": "film", "title": "", "year": 1979},
                {"kind": "film", "title": 4, "year": 1979}, None, "Alien"]
    assert service.film_details(unusable[:-2]) == unusable[:-2]
    assert get.urls == []
    service.film_details([{**FILM, "title": f"Alien {n}"} for n in range(20)])
    assert len(get.urls) == find_film_tmdb.MAX_FILMS


def test_the_request_never_opts_in_to_adult_titles(tmp_path, runtime):
    get = Tmdb()
    _service(tmp_path, runtime, get).film_details([FILM])
    assert parse_qs(urlsplit(get.urls[0]).query).get("include_adult", ["false"]) == ["false"]


def test_a_slow_reply_never_holds_the_search_and_is_shared_then_cached(tmp_path, runtime):
    release, get = threading.Event(), Tmdb()

    def slow(url, **kwargs):
        release.wait(10)
        return get(url, **kwargs)

    films = find_film_tmdb.FilmDetails()
    assert films.enrich([FILM], KEY, slow, runtime, budget=0.05) == [FILM]
    assert films.enrich([FILM], KEY, slow, runtime, budget=0.05) == [FILM]
    release.set()
    assert films.enrich([FILM], KEY, slow, runtime, budget=5)[0]["description"] == "A crew wakes."
    assert len(get.urls) == 1


def test_removing_the_key_stops_requests_and_a_new_key_is_asked_afresh(tmp_path, runtime):
    get = Tmdb()
    service = _service(tmp_path, runtime, get)
    service.film_details([FILM])
    service.set_key("")
    assert service.film_details([FILM]) == [FILM] and len(get.urls) == 1
    service.set_key("b" * 32)
    service.film_details([FILM])
    assert parse_qs(urlsplit(get.urls[-1]).query)["api_key"] == ["b" * 32] and len(get.urls) == 2


def test_a_damaged_key_file_means_off(tmp_path, runtime):
    get = Tmdb()
    service = _service(tmp_path, runtime, get)
    for damaged in ('{"api_key": 5}', '{"api_key": "../../etc"}', "[]"):
        (tmp_path / "tmdb.json").write_text(damaged, encoding="utf-8")
        assert not portal_find_watch.available(SimpleNamespace(find_watch=service))
    assert get.urls == []


def test_poster_receipts_expire_and_are_bounded():
    now = [0.0]
    receipts = find_film_tmdb.Receipts(clock=lambda: now[0])
    token = receipts.issue("me", "u")
    assert receipts.url_for("me", token) == "u" and receipts.url_for("you", token) is None
    now[0] = find_film_tmdb.ART_TTL + 1
    assert receipts.url_for("me", token) is None
    first = receipts.issue("me", "u0")
    for number in range(1, find_film_tmdb.MAX_RECEIPTS + 1):
        receipts.issue("me", f"u{number}")
    assert receipts.url_for("me", first) is None


class Magnets:
    """The read-only discovery provider the search route needs; it finds no downloads."""

    kinds, tools, probe, launcher = frozenset({"magnet"}), {"magnet": "fixture"}, None, None

    def search_available(self):
        return False

    def magnet_search_available(self):
        return True

    def search_magnets(self, value, cancelled, on_source=None):
        return []


@pytest.fixture
def room(tmp_path, runtime):
    rig = PortalRig()
    server = rig.server
    server.link_readiness_provider = Magnets()
    server.title_lookup_enabled = lambda: True
    server.find_lookup = lambda name: [{"kind": "film", "title": "Alien", "year": 1979}]
    rig.get = Tmdb()
    server.find_watch = find_watch.WatchService(tmp_path / "tmdb.json", http_get=rig.get, runtime=runtime)
    yield rig
    rig.close()


def _call(rig, method, path, session, body=None):
    token, csrf, _ = session
    status, raw, _ = rig.request(method, path, body, cookie=f"sc_portal_session={token}", csrf=csrf,
                                 origin=f"http://{rig.host}")
    return status, raw.decode("utf-8", "replace")


def _host(rig):
    return rig.server.login("127.0.0.1", PIN, "Host")


@pytest.mark.parametrize("reply", [(ROW,), OSError(), ValueError(), b"garbage"])
def test_the_key_never_reaches_a_response_or_a_log(room, caplog, capfd, reply):
    caplog.set_level(logging.DEBUG)
    room.get.reply = reply
    session, seen = _host(room), []
    seen.append(_call(room, "POST", "/api/settings/tmdb", session, {"key": KEY}))
    seen.append(_call(room, "GET", "/api/settings/tmdb", session))
    seen.append(_call(room, "POST", "/api/search/magnets/stream", session, {"q": "Alien"}))
    seen.append(_call(room, "POST", "/api/search/magnets", session, {"q": "Alien"}))
    seen.append(_call(room, "POST", "/api/find/watch", session, {"q": "Alien 1979", "kind": "film"}))
    assert [status for status, _ in seen] == [200] * 5, seen
    assert room.get.urls, "the fake TMDB was never asked"
    out = capfd.readouterr()
    for text in [body for _, body in seen] + [caplog.text, out.out, out.err]:
        assert KEY not in text and "api_key=" not in text and "image.tmdb.org" not in text
    assert ("A crew wakes." in seen[2][1]) is (reply == (ROW,))


@pytest.mark.parametrize("key,allowed", [("", True), (KEY, False)])
def test_no_key_or_lookup_off_means_the_search_route_asks_tmdb_nothing(room, key, allowed):
    room.server.title_lookup_enabled = lambda: allowed
    room.server.find_watch.set_key(key)
    status, body = _call(room, "POST", "/api/search/magnets/stream", _host(room), {"q": "Alien"})
    assert status == 200 and "event: final" in body and '"poster"' not in body
    assert room.get.urls == []


def test_a_guest_cannot_read_or_change_the_key(room):
    session = room.server.create_session("Guest")
    assert _call(room, "GET", "/api/settings/tmdb", session)[0] == 403
    assert _call(room, "POST", "/api/settings/tmdb", session, {"key": KEY})[0] == 403
    assert not room.server.find_watch.configured()


@pytest.mark.parametrize("bad", ["short", "a" * 65, KEY + "&x=1", "../" + KEY, None, 5, [KEY]])
def test_a_badly_shaped_key_is_refused_without_being_echoed(room, bad):
    status, body = _call(room, "POST", "/api/settings/tmdb", _host(room), {"key": bad})
    assert status == 400 and KEY not in body
    assert not room.server.find_watch.configured()


def test_the_poster_route_refuses_unknown_signed_out_and_failed_artwork(room, monkeypatch):
    room.server.find_watch.set_key(KEY)
    session = _host(room)
    _, body = _call(room, "POST", "/api/search/magnets", session, {"q": "Alien"})
    path = decode(body.encode())["works"][0]["poster"]
    replies = [None, SimpleNamespace(data=b"img", mime="image/jpeg")]
    monkeypatch.setattr(portal_catalogue_art, "candidate_art", lambda *a: replies.pop(0))
    assert _call(room, "GET", path[:-32] + "0" * 32, session)[0] == 404
    assert _call(room, "GET", path, session)[0] == 404  # a failed fetch is not remembered
    assert _call(room, "GET", path, session) == (200, "img")
    room.server.revoke_all()
    assert _call(room, "GET", path, session)[0] in (401, 403)
