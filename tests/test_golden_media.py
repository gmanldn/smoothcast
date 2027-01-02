"""Golden media examples always produce a properly formed result (#9006).

Offline: recorded catalogue replies drive the real Find routes. The same
assertions run against the real public catalogues with
SMOOTHCAST_GOLDEN_LIVE=1 python3 tests/golden_media.py (a script, because test
processes are fenced off from the network).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import find_classify
import find_lookup
import golden_media as golden
import portal_catalogue_art
import portal_external_identify
import portal_find_watch
import portal_uploads
from test_find_regress_tmdb import Magnets
from test_portal import PIN, PortalRig


def test_book_description_hints_are_repeated_and_bounded():
    about = ("Private Detective Cormoran Strike meets Robin Ellacott. Strike discovers a cult. "
             "The Running Grave moves Strike and Robin's story forward. Praise for the Strike novels.")
    assert find_lookup._metadata_subject_terms(
        about, title="The Running Grave", creator="Robert Galbraith", maximum=1) == ["Strike"]
    assert find_lookup._metadata_subject_terms(
        "The Running Grave by Robert Galbraith", title="The Running Grave",
        creator="Robert Galbraith", maximum=1) == []


def test_book_to_show_relation_requires_exact_title_and_shared_catalogue_author():
    book = {"kind": "book", "provider": "Apple", "provider_id": 123,
            "title": "The Running Grave", "author": "Robert Galbraith",
            "query_match": True, "about": "The Running Grave is a Strike novel."}
    show = {"kind": "series", "provider": "TVmaze", "provider_id": 22390,
            "title": "Strike", "description": "Strike is based on novels by Robert Galbraith."}
    assert find_lookup._book_supports_show_alias(book, show, "Strike")
    assert not find_lookup._book_supports_show_alias(book, {**show, "title": "Strike!"}, "Strike")
    assert not find_lookup._book_supports_show_alias(
        book, {**show, "description": "Strike is based on novels by another author."}, "Strike")


class Provider(Magnets):
    """Discovery with no downloads, allowed to read the public catalogues."""

    def _read_only_verified(self, name, executable):
        return True


def _call(rig, path, session, body):
    token, csrf, _ = session
    status, raw, _ = rig.request("POST", path, body, cookie=f"sc_portal_session={token}",
                                 csrf=csrf, origin=f"http://{rig.host}")
    text = raw.decode("utf-8")
    assert status == 200, text
    return text


def _events(text):
    events = []
    for block in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines.get("data", "{}"))))
    return events


def _find(example, fetch, monkeypatch, *, lookups=True, tmdb=None, after=None):
    """What the page receives: the progressive stream, the plain reply and suggestions."""
    monkeypatch.setattr(portal_external_identify, "_fetcher", lambda *args: fetch)
    rig = PortalRig()
    try:
        rig.server.link_readiness_provider = Provider()
        rig.server.title_lookup_enabled = lambda: lookups
        if tmdb is not None:
            rig.server.find_watch = tmdb
        rig.server.find_suggest_fetch = fetch
        session = rig.server.login("127.0.0.1", PIN, "Host")
        body = {"q": example.query}
        events = _events(_call(rig, "/api/search/magnets/stream", session, body))
        plain = json.loads(_call(rig, "/api/search/magnets", session, body))
        suggestions = json.loads(_call(rig, "/api/find/suggest", session,
                                       {**body, "online": True}))["suggestions"]
        if after is not None:
            after(rig, session, plain)
    finally:
        rig.close()
    return events, plain, suggestions


def _check(example, events, plain, suggestions):
    names = [name for name, _ in events]
    assert names[-2:] == ["final", "done"] and "error" not in names, names
    final = events[-2][1]
    for payload in (final, plain, *(data for name, data in events if name == "works")):
        golden.assert_well_formed(
            example.query, payload.get("works", []),
            (identity for _kind, _title, identity in example.also))
    for name, data in events:
        if name == "works":  # published early: the final reply must not change them
            assert data["works"] == final["works"]
    for payload in (final, plain):
        assert payload["results"] == []
        golden.assert_expected(example, payload.get("works", []), payload["classification"])
    golden.assert_suggestions(example, suggestions)


@pytest.mark.parametrize("example", golden.EXAMPLES, ids=lambda e: e.query)
def test_golden_example_through_find(example, monkeypatch):
    replay = golden.Replay()
    events, plain, suggestions = _find(example, replay, monkeypatch)
    assert {urlsplit(url).netloc for url in replay.missing} <= set(example.refused), replay.missing
    for payload in (events[-2][1], plain):
        films = payload["metadata_coverage"]["film"] if example.refused else "searched"
        assert payload["metadata_coverage"] == {
            "film": films, **dict.fromkeys(("show", "music", "book"), "searched")}
    _check(example, events, plain, suggestions)


def _stub_pictures(monkeypatch):
    """Serve a drawn picture for any catalogue address and record which were asked."""
    asked = []

    def picture(url, *_):
        assert portal_catalogue_art.image_url(url) == url, url  # the real fetch would take it
        asked.append(url)
        return SimpleNamespace(data=golden.union_jack_png(), mime="image/png")

    monkeypatch.setattr(portal_catalogue_art, "candidate_art", picture)
    return asked


def _picture(rig, session, path):
    status, raw, _ = rig.request("GET", path, cookie=f"sc_portal_session={session[0]}")
    return status, raw


@pytest.mark.parametrize("example", [e for e in golden.EXAMPLES if e.artwork], ids=lambda e: e.query)
def test_golden_artwork_is_served_by_the_host_and_only_with_lookups_on(example, monkeypatch):
    asked = _stub_pictures(monkeypatch)

    def view(rig, session, plain):
        path = next(work["poster"] for work in plain["works"] if work["kind"] == example.kind)
        assert _picture(rig, session, path) == (200, golden.union_jack_png())
        assert [urlsplit(url).netloc.endswith("-ssl.mzstatic.com") for url in asked] == [True]
        rig.server.title_lookup_enabled = lambda: False  # switched off after the search
        assert _picture(rig, session, path)[0] == 404 and len(asked) == 1

    _find(example, golden.Replay(), monkeypatch, after=view)
    events, plain, _ = _find(example, golden.Replay(), monkeypatch, lookups=False)
    for payload in (plain, *(data for name, data in events if name in ("works", "final"))):
        text = json.dumps(payload)
        assert '"poster"' not in text and "art_url" not in text and "mzstatic" not in text


def test_golden_film_shows_its_poster_when_a_tmdb_key_is_saved(monkeypatch):
    """No keyless catalogue reply carries the Dogma film poster; TMDB (stubbed here) does."""
    address = "https://image.tmdb.org/t/p/w500/dogma.jpg"
    tmdb = SimpleNamespace(configured=lambda: True, search_films=lambda *args: [], film_details=lambda works: [
        {**work, "poster_url": address} if (work["kind"], work["title"], work.get("year"))
        == ("film", "Dogma", 1999) else work for work in works])
    asked = _stub_pictures(monkeypatch)

    def view(rig, session, plain):
        [film] = [w for w in plain["works"] if w["kind"] == "film" and w.get("year") == 1999
                  and w["title"] == "Dogma"]
        assert _picture(rig, session, film["poster"])[0] == 200 and asked == [address]

    _find(golden.EXAMPLES[0], golden.Replay(), monkeypatch, tmdb=tmdb, after=view)


def test_originals_lead_tributes_karaoke_and_later_covers():
    def song(title, artist, year, ident):
        return {"kind": "music", "title": title, "artist": artist, "year": year,
                "query_match": True, "provider": "Apple", "provider_id": ident}

    rows = [song("Song", "Famous Tribute", 1980, 1), song("Song (Karaoke Version)", "Backing", 1981, 2),
            song("Song", "Later Band", 2006, 3), song("Song (Radio Mix)", "Famous", 1997, 4),
            song("Song", "The Cover Girls", 1999, 5)]
    order = [w["artist"] for w in find_classify.matching_works("Song", rows)]
    assert order == ["The Cover Girls", "Later Band", "Famous", "Famous Tribute", "Backing"]
    asked = find_classify.matching_works("Song karaoke", rows)
    assert asked[0]["artist"] == "Backing"  # karaoke asked for, so it is not pushed down


def test_catalogue_pictures_are_bounded_and_only_from_fetchable_addresses():
    server = SimpleNamespace(title_lookup_enabled=lambda: True)
    art = "https://is1-ssl.mzstatic.com/image/thumb/Music/a/b/c.jpg/100x100bb.jpg"
    works = [{"kind": "music", "title": str(n), "art_url": art} for n in range(20)]
    works.append({"kind": "book", "title": "x", "art_url": "https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg"})
    shown = portal_find_watch.catalogue_art(server, "me", works)
    assert [("poster" in work) for work in shown] == [True] * 6 + [False] * 15
    assert not any("art_url" in work for work in shown)


def _upload_picture(rig, session, data):
    token, csrf, _ = session
    auth = {"cookie": f"sc_portal_session={token}", "csrf": csrf, "origin": f"http://{rig.host}"}

    def call(method, path, body=None, **extra):
        status, raw, _ = rig.request(method, path, body, **auth, **extra)
        assert status in (200, 201, 202), raw
        return json.loads(raw)

    upload = call("POST", "/api/uploads", {
        "name": golden.PICTURE_NAME, "size": len(data), "storage_only": True,
        "expected_sha256": hashlib.sha256(data).hexdigest()})
    call("PUT", f"/api/uploads/{upload['id']}", data, content_type="application/octet-stream",
         extra_headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"})
    receipt = call("POST", f"/api/uploads/{upload['id']}/complete", {"storage_only": True})
    assert receipt["receipt_saved"] is True
    return call


def test_shared_union_jack_appears_once_under_pictures_and_is_never_played(tmp_path):
    data = golden.union_jack_png()
    rig = PortalRig(uploads=portal_uploads.UploadManager(tmp_path / "uploads"))
    try:
        session = rig.server.login("127.0.0.1", PIN, "Host")
        call = _upload_picture(rig, session, data)
        pool = call("GET", "/api/pool?kind=pictures&q=union%20jack")
        assert pool["counts"] == {"video": 0, "music": 0, "pictures": 1, "other": 0}
        [item] = pool["items"]
        assert (item["title"], item["kind"], item["state"], item["size"]) == (
            golden.PICTURE_NAME, "pictures", "ready", len(data))
        assert golden.clean_text(item["title"]) and item["storage_only"] is True
        assert str(tmp_path) not in json.dumps(pool) and "://" not in json.dumps(pool["items"])
        for other in ("video", "music", "other"):
            assert call("GET", f"/api/pool?kind={other}")["items"] == []
        [stored] = (tmp_path / "uploads").glob("*.png")
        assert stored.read_bytes() == data
        token, csrf, _ = session
        status, _, _ = rig.request("POST", "/api/pool", {"action": "play", "id": item["id"]},
                                   cookie=f"sc_portal_session={token}", csrf=csrf,
                                   origin=f"http://{rig.host}")
        assert status == 422 and not [c for c in rig.calls if c[0] == "queue_add"]
    finally:
        rig.close()
