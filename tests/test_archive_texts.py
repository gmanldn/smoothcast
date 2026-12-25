"""#7985: reviewed Internet Archive books are copy-only magnets in the Find fan-out.

The books lane shares the qualified Archive origin, licence proof and torrent
authentication with the media lanes; it keeps its own health, toggle and bounds
and never offers a document to the download worker or the queue.
"""
from __future__ import annotations

import hashlib
import json
import time
from urllib.parse import parse_qsl, urlsplit

import pytest

import link_acquisition as acquisition
import magnet_catalogue
import magnet_sources

LICENCE = "https://creativecommons.org/publicdomain/zero/1.0/"


def _encode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_encode(item) for item in value) + b"e"
    return b"d" + b"".join(_encode(k) + _encode(v) for k, v in sorted(value.items())) + b"e"


def _book_torrent(files=None):
    files = files if files is not None else [
        {b"length": 4, b"path": [b"meta.xml"]},
        {b"length": 3, b"path": [b"book.txt"]},
        {b"length": 64, b"path": [b"book.pdf"]},
        {b"length": 128, b"path": [b"book.epub"]},
    ]
    total = sum(item[b"length"] for item in files)
    info = {b"name": b"green-book", b"files": files, b"piece length": 16,
            b"pieces": b"x" * (20 * ((total + 15) // 16))}
    return _encode({b"announce": b"http://127.0.0.1/admin", b"info": info}), hashlib.sha1(_encode(info)).hexdigest()


def _search_reply(rows, total=None):
    return json.dumps({"response": {"numFound": len(rows) if total is None else total, "docs": rows}}).encode()


def _search_row(identifier="green_book", title="The Green Book", **overrides):
    row = {"identifier": identifier, "title": title, "licenseurl": LICENCE, "mediatype": "texts",
           "downloads": 12, "creator": "A Writer", "subject": "gardening", "description": "An open book"}
    row.update(overrides)
    return row


def _lane(monkeypatch, *, text="green book", rows=None, torrent=None, total=None, on_fetch=None):
    torrent = _book_torrent()[0] if torrent is None else torrent
    rows = [_search_row()] if rows is None else rows
    calls = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **kwargs):
        calls.append(url)
        if on_fetch is not None:
            reply = on_fetch(url)
            if reply is not None:
                return reply
        return _search_reply(rows, total) if "advancedsearch" in url else torrent

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_texts_search_results("launcher", "curl", text, lambda: False,
                                                        time.monotonic() + 20.0)
    return calls, results


def test_books_lane_returns_a_copy_only_magnet_from_authenticated_metadata(monkeypatch):
    _, digest = _book_torrent()
    calls, results = _lane(monkeypatch)
    assert len(results) == 1
    row = results[0]
    assert row["id"] == digest and row["kind"] == "book" and row["discovery_only"] is True
    assert row["format"] == "EPUB" and row["size"] == 128
    assert row["source"] == "Internet Archive books" and row["archive_id"] == "green_book"
    assert row["seeders"] is None and row["seed_provenance"] == "unknown"
    # One title match: the wider fields are left to the continuation passes (#9521).
    assert results.partial_sources == ("archive_texts",) and results.unavailable_sources == ()
    query = dict(parse_qsl(urlsplit(calls[0]).query))["q"]
    assert "mediatype:texts" in query and "licenseurl:*" in query
    assert "access-restricted-item:true" in query and "collection:loggedin" in query
    assert calls[1].endswith("/download/green_book/green_book_archive.torrent")


def test_books_lane_requires_a_recognised_licence_before_any_torrent_fetch(monkeypatch):
    calls, results = _lane(monkeypatch, rows=[_search_row(licenseurl="https://example.org/terms")])
    assert results == [] and calls  # wider listings are allowed, torrent reads are not
    assert all(url.startswith("https://archive.org/advancedsearch.php?") for url in calls)


def test_books_lane_skips_a_torrent_without_a_supported_document(monkeypatch):
    torrent, _ = _book_torrent([{b"length": 4, b"path": [b"meta.xml"]},
                                {b"length": 8, b"path": [b"cover.jpg"]}])
    calls, results = _lane(monkeypatch, torrent=torrent)
    assert results == [] and len(calls) == 2


def test_books_lane_skips_unsafe_paths_and_malformed_metadata(monkeypatch):
    unsafe, _ = _book_torrent([{b"length": 64, b"path": [b"..", b"escape.pdf"]}])
    _, results = _lane(monkeypatch, torrent=unsafe)
    assert results == []
    _, results = _lane(monkeypatch, torrent=b"not a torrent")
    assert results == []


def test_books_lane_reports_partial_coverage_and_keeps_verified_rows(monkeypatch):
    torrent, _ = _book_torrent()
    rows = [_search_row(identifier="green_book"), _search_row(identifier="blue_book", title="The Blue Book")]

    def fetch(launcher, curl, url, limit, cancelled, deadline, **kwargs):
        if "advancedsearch" in url:
            return _search_reply(rows, total=2)
        if "blue_book" in url:
            raise acquisition.LinkError(502, "book item unavailable")
        return torrent

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_texts_search_results("launcher", "curl", "green book", lambda: False,
                                                        time.monotonic() + 20.0)
    assert [row["archive_id"] for row in results] == ["green_book"]
    assert results.partial_sources == ("archive_texts",)


def test_books_lane_marks_a_failed_later_page_as_partial(monkeypatch):
    torrent, _ = _book_torrent()

    def fetch(launcher, curl, url, limit, cancelled, deadline, **kwargs):
        if "page=2" in url:
            raise acquisition.LinkError(502, "book page unavailable")
        if "advancedsearch" in url:
            return _search_reply([_search_row()], total=100)
        return torrent

    monkeypatch.setattr(acquisition, "_archive_fetch", fetch)
    results = acquisition._archive_texts_search_results("launcher", "curl", "green book", lambda: False,
                                                        time.monotonic() + 20.0)
    assert len(results) == 1 and results.partial_sources == ("archive_texts",)


def test_command_fans_books_out_beside_media_with_independent_failure_coverage(monkeypatch):
    book = {"id": "c" * 40, "title": "The Green Book", "kind": "book", "discovery_only": True}
    observations = {}

    def film_lane_down(*_):
        raise acquisition.LinkError(503, "film lane down")

    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [])
    monkeypatch.setattr(acquisition, "_archive_search_results", film_lane_down)
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", lambda *_: [book])
    results = acquisition._archive_search_command(
        "launcher", "curl", "The Green Book", lambda: False,
        observe=lambda provider, rows: observations.update({provider: list(rows)}))
    assert results == [book] and results.unavailable_sources == ("archive",)
    assert observations == {"archive_texts": [book]}
    assert {"archive", "archive_texts", "webtorrent"} <= set(magnet_sources.ORIGINS)


def test_books_lane_respects_the_host_toggle(monkeypatch):
    calls = []

    def books(*args):
        calls.append(args)
        return []

    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(acquisition, "_webtorrent_results", lambda *_: [])
    monkeypatch.setattr(acquisition, "_archive_search_results", lambda *_: [])
    monkeypatch.setattr(acquisition, "_archive_texts_search_results", books)
    policy = {**magnet_sources.DEFAULT_POLICY, "archive_texts": False}
    assert acquisition._archive_search_command("launcher", "curl", "Sintel", lambda: False, policy=policy) == []
    assert calls == []
    policy["archive_texts"] = True
    acquisition._archive_search_command("launcher", "curl", "Sintel", lambda: False, policy=policy)
    assert calls


def test_books_toggle_validates_and_migrates_existing_owner_policy(tmp_path):
    assert magnet_sources.DEFAULT_POLICY["archive_texts"] is True
    with pytest.raises(ValueError):
        magnet_sources.validate_policy({**magnet_sources.DEFAULT_POLICY, "archive_texts": "yes"})
    settings = magnet_sources.Policy(tmp_path / "policy.json")
    stored = {"archive": False, "webtorrent": True, "dht": True, "result_limit": 3,
              "trackers": ["https://tracker.example.org/announce"]}
    assert settings.store.write(stored)
    read = magnet_sources.Policy(tmp_path / "policy.json").read()
    assert read["archive_texts"] is True and read["archive"] is False
    assert read["result_limit"] == 3 and read["trackers"] == ["https://tracker.example.org/announce"]
    assert settings.store.write({"archive": False})
    assert magnet_sources.Policy(tmp_path / "policy.json").read() == magnet_sources.DEFAULT_POLICY


def test_retained_book_observations_come_back_as_copy_only_cached_rows(tmp_path, monkeypatch):
    assert "archive_texts" in magnet_catalogue._PROVIDERS
    row = {"id": "a" * 40, "title": "The Green Book", "license": LICENCE, "size": 128,
           "kind": "book", "archive_id": "green_book"}
    catalogue = magnet_catalogue.Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    assert catalogue.observe("archive_texts", [row]) == 1
    found = catalogue.search("green book", providers=("archive_texts",))
    assert [item["source"] for item in found] == ["Cached Internet Archive books"]
    assert found[0]["kind"] == "book" and found[0]["seeders"] is None
    assert found[0]["archive_id"] == "green_book"
    monkeypatch.setattr(magnet_catalogue.paths, "state_dir", lambda: tmp_path)
    magnet_catalogue.Catalogue(tmp_path / "magnet-catalogue" / "catalogue.sqlite").observe("archive_texts", [row])
    on = {**magnet_sources.DEFAULT_POLICY, "archive": False, "webtorrent": False, "archive_texts": True}
    assert [item["id"] for item in magnet_catalogue.cached_results("green book", on)] == ["a" * 40]
    assert magnet_catalogue.cached_results("green book", {**on, "archive_texts": False}) == []


def test_document_selection_prefers_epub_and_widens_the_file_bound_only_for_books():
    raw, digest = _book_torrent()
    relative, size = acquisition.inspect_document(raw, digest)
    assert relative.name == "book.epub" and size == 128
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(raw, digest)  # no playable media in the same item
    many = [{b"length": 4, b"path": [f"page{i}.xml".encode()]} for i in range(acquisition.MAX_FILES)]
    many.append({b"length": 64, b"path": [b"book.pdf"]})
    wide, wide_digest = _book_torrent(many)
    relative, size = acquisition.inspect_document(wide, wide_digest)
    assert relative.name == "book.pdf" and size == 64
    with pytest.raises(acquisition.LinkError):
        acquisition.inspect_torrent(wide, wide_digest)  # the playback scan keeps MAX_FILES


def test_host_settings_toggle_books_separately():
    import magnet_settings_view as view
    panel = view.panel_html()
    assert 'id="magnetSettingBooks"' in panel and "Internet Archive books" in panel
    script = view.settings_script()
    assert '$("magnetSettingBooks").checked=policy.archive_texts;' in script
    assert 'archive_texts:$("magnetSettingBooks").checked' in script
    assert '["archive_texts","magnetHealthBooks"]' in script