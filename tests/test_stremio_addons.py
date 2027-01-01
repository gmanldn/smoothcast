"""#9462: Stremio-protocol addons are a magnet source the host installs by link."""
import json

import pytest

import stremio_addons as sa

A, B, C = "a" * 40, "b" * 40, "c" * 40
STREAMS = "https://streams.example.org/cfg=1/manifest.json"
STREAM_MANIFEST = json.dumps({
    "id": "org.example.streams", "name": "Example Streams", "version": "1.2.0",
    "resources": [{"name": "stream", "types": ["movie", "series"], "idPrefixes": ["tt"]}],
    "types": ["movie", "series"], "catalogs": []}).encode()
CINEMETA_MANIFEST = json.dumps({
    "id": "com.linvo.cinemeta", "name": "Cinemeta", "version": "3.0.14",
    "resources": ["catalog", "meta", "addon_catalog"], "types": ["movie", "series"], "idPrefixes": ["tt"],
    "catalogs": [
        {"type": "movie", "id": "top", "extra": [{"name": "genre"}, {"name": "search"}, {"name": "skip"}]},
        {"type": "series", "id": "top", "extraSupported": ["search", "genre", "skip"]},
        {"type": "movie", "id": "year", "extra": [{"name": "genre", "isRequired": True}]},
        {"type": "series", "id": "calendar-videos", "extraSupported": ["search"], "extraRequired": ["calendarVideosIds"]},
    ]}).encode()


def registry(tmp_path):
    return sa.Registry(tmp_path / "stremio-addons.json")


def installed(tmp_path):
    reg = registry(tmp_path)
    reg.install(STREAMS, sa.parse_manifest(STREAM_MANIFEST))
    return reg


def metas(*rows):
    return json.dumps({"metas": [{"id": i, "type": t, "name": n, "releaseInfo": y} for i, t, n, y in rows]}).encode()


def streams(*rows):
    return json.dumps({"streams": list(rows)}).encode()


@pytest.mark.parametrize("pasted,expected", [
    ("https://streams.example.org/cfg=1/manifest.json", STREAMS),
    ("  stremio://Streams.Example.org/cfg=1/manifest.json ", STREAMS),
    ("STREMIO://streams.example.org/manifest.json", "https://streams.example.org/manifest.json"),
])
def test_an_install_link_becomes_one_https_manifest_address(pasted, expected):
    assert sa.transport(pasted) == expected


@pytest.mark.parametrize("pasted", [
    None, "", "http://streams.example.org/manifest.json", "https://streams.example.org/",
    "https://user:pw@streams.example.org/manifest.json", "https://streams.example.org/manifest.json?x=1",
    "https://streams.example.org/manifest.json#x", "https://streams.example.org:8443/manifest.json",
    "https://localhost/manifest.json", "https://127.0.0.1/manifest.json", "https://10.0.0.2/manifest.json",
    "https://nas.local/manifest.json", "https://streams.example.org/a b/manifest.json",
    "https://" + "a" * 2100 + ".example.org/manifest.json", "magnet:?xt=urn:btih:" + A])
def test_unusable_install_links_are_refused(pasted):
    with pytest.raises(ValueError):
        sa.transport(pasted)


def test_a_manifest_yields_only_title_search_catalogues_and_the_stream_scope():
    cinemeta = sa.parse_manifest(CINEMETA_MANIFEST)
    assert cinemeta["search"] == [["movie", "top"], ["series", "top"]] and cinemeta["stream"] is None
    streamer = sa.parse_manifest(STREAM_MANIFEST)
    assert streamer["stream"] == {"types": ["movie", "series"], "prefixes": ["tt"]} and streamer["search"] == []
    plain = sa.parse_manifest(json.dumps({"id": "x", "name": "Plain", "resources": ["stream"],
                                          "types": ["movie"]}).encode())
    assert plain["stream"] == {"types": ["movie"], "prefixes": []}


@pytest.mark.parametrize("raw", [
    b"", b"[]", b"\xff", b"{", json.dumps({"id": "x", "name": "N"}).encode(),
    json.dumps({"id": "x", "name": "", "resources": ["stream"]}).encode(),
    json.dumps({"id": "x", "name": "Meta only", "resources": ["meta"], "catalogs": []}).encode(),
    b" " * (sa.MAX_MANIFEST_BYTES + 1)])
def test_a_manifest_find_cannot_use_is_refused(raw):
    with pytest.raises(ValueError):
        sa.parse_manifest(raw)


def test_a_fresh_install_has_cinemeta_only_and_it_serves_no_streams(tmp_path):
    addons = registry(tmp_path).read()
    assert [a["url"] for a in addons] == [sa.CINEMETA] and addons[0]["on"] is True
    assert addons[0]["manifest"]["stream"] is None
    assert addons[0]["manifest"]["search"] == sa.parse_manifest(CINEMETA_MANIFEST)["search"]


def test_the_saved_list_is_authoritative_even_when_empty_and_a_damaged_file_falls_back(tmp_path):
    reg = registry(tmp_path)
    reg.remove(sa.CINEMETA)
    assert reg.read() == [] and registry(tmp_path).read() == []
    reg.store.write({"addons": [{"url": "http://bad", "on": True, "manifest": {}}]})
    assert [a["url"] for a in reg.read()] == [sa.CINEMETA]


def test_install_switch_remove_and_the_install_limit(tmp_path):
    reg = registry(tmp_path)
    seen = []

    def fetch(url):
        seen.append(url)
        return STREAM_MANIFEST

    sa.change({"action": "install", "url": "stremio://streams.example.org/cfg=1/manifest.json"}, fetch, reg)
    assert seen == [STREAMS] and [a["url"] for a in reg.read()] == [sa.CINEMETA, STREAMS]
    sa.change({"action": "install", "url": STREAMS}, fetch, reg)   # again: replaced, not doubled
    assert len(reg.read()) == 2
    sa.change({"action": "switch", "url": STREAMS, "on": False}, fetch, reg)
    assert [a["url"] for a in reg.active()] == [sa.CINEMETA]
    sa.change({"action": "remove", "url": STREAMS}, fetch, reg)
    assert [a["url"] for a in reg.read()] == [sa.CINEMETA]
    for bad in (None, {"action": "wipe", "url": STREAMS}, {"action": "switch", "url": STREAMS, "on": 1},
                {"action": "install", "url": "https://localhost/manifest.json"}):
        with pytest.raises(ValueError):
            sa.change(bad, fetch, reg)
    for n in range(sa.MAX_ADDONS - 1):
        reg.install(f"https://a{n}.example.org/manifest.json", sa.parse_manifest(STREAM_MANIFEST))
    with pytest.raises(ValueError, match="Remove an addon first"):
        reg.install("https://one-too-many.example.org/manifest.json", sa.parse_manifest(STREAM_MANIFEST))


def test_a_failed_manifest_fetch_installs_nothing(tmp_path):
    reg = registry(tmp_path)

    def fetch(url):
        raise OSError("down")

    with pytest.raises(OSError):
        sa.change({"action": "install", "url": STREAMS}, fetch, reg)
    with pytest.raises(ValueError):
        sa.change({"action": "install", "url": STREAMS}, lambda url: b"<html>", reg)
    assert [a["url"] for a in reg.read()] == [sa.CINEMETA]


def test_the_settings_view_names_what_each_addon_does(tmp_path):
    view = sa.snapshot(installed(tmp_path))
    assert view["limit"] == sa.MAX_ADDONS
    assert [(a["name"], a["host"], a["titles"], a["streams"], a["on"]) for a in view["addons"]] == [
        ("Cinemeta", "v3-cinemeta.strem.io", True, False, True),
        ("Example Streams", "streams.example.org", False, True, True)]


def test_protocol_addresses_follow_the_stremio_transport():
    assert sa.catalog_url(sa.CINEMETA, "movie", "top", "big buck/bunny & co") == (
        "https://v3-cinemeta.strem.io/catalog/movie/top/search=big%20buck%2Fbunny%20%26%20co.json")
    assert sa.stream_url(STREAMS, "series", "tt0903747:2:5") == (
        "https://streams.example.org/cfg=1/stream/series/tt0903747%3A2%3A5.json")


def test_a_search_names_one_episode_or_none():
    assert sa.episode("Breaking Bad s02e05") == ("Breaking Bad", 2, 5)
    assert sa.episode("breaking bad 3x07 1080p") == ("breaking bad 1080p", 3, 7)
    assert sa.episode("Se7en") is None and sa.episode("2001 a space odyssey") is None


def test_a_stream_becomes_a_find_row_with_private_hints():
    title = sa.Title("tt1254207", "movie", "Big Buck Bunny", "2008")
    raw = streams(
        {"infoHash": A.upper(), "fileIdx": 3, "name": "Example\n1080p",
         "title": "Big.Buck.Bunny.2008.1080p.mkv\n\N{BUST IN SILHOUETTE} 412 \N{FLOPPY DISK} 1.5 GB",
         "sources": ["tracker:udp://tracker.example.org:1337/announce", "tracker:https://user:pw@x.example.org/announce",
                     "tracker:http://192.168.1.2/announce", "dht:" + A, 7],
         "behaviorHints": {"filename": "Big.Buck.Bunny.2008.1080p.mkv"}},
        {"infoHash": B, "description": "BBB 720p", "behaviorHints": {"videoSize": 700}},
        {"url": "https://cdn.example.org/direct.mp4", "title": "direct"},
        {"infoHash": "nothex"}, "junk")
    (first, hints), (second, bare) = sa.parse_streams(raw, title, "Example Streams")
    assert first == {"id": A, "title": "Big.Buck.Bunny.2008.1080p.mkv", "kind": "film",
                     "work": "Big Buck Bunny (2008)", "source": "Example Streams", "addon": True,
                     "size": int(1.5 * 1024**3), "format": "MKV", "seeders": None, "seed_provenance": "provider",
                     "reported_seeders": 412}   # the addon's own figure, kept apart from a measured count
    assert hints == {"trackers": ("udp://tracker.example.org:1337/announce",), "reported": 412, "file": 3}
    assert (second["id"], second["title"], second["size"], second["seeders"], second["seed_provenance"]) == (
        B, "BBB 720p", 700, None, "unknown") and "reported_seeders" not in second
    assert bare == {"trackers": (), "reported": 0, "file": None}


@pytest.mark.parametrize("raw", [b"", b"[]", b"\xff", b"{"])
def test_an_unreadable_answer_is_an_error_not_an_empty_result(raw):
    with pytest.raises(ValueError):
        sa.parse_streams(raw, sa.Title("tt1", "movie", "x"), "a")
    with pytest.raises(ValueError):
        sa.parse_titles(raw, "movie")


def test_search_asks_catalogues_for_the_title_then_stream_addons_for_its_torrents(tmp_path):
    sa.forget_hints()
    asked = []

    def fetch(url, limit):
        asked.append(url)
        if "/catalog/movie/" in url:
            return metas(("tt0000001", "movie", "Bunny Hop", "1999"), ("tt1254207", "movie", "Big Buck Bunny", "2008"))
        if "/catalog/series/" in url:
            return metas()
        assert url == "https://streams.example.org/cfg=1/stream/movie/tt1254207.json"
        return streams({"infoHash": A, "title": "BBB.720p\n\N{BUST IN SILHOUETTE} 5"},
                       {"infoHash": B, "title": "BBB.1080p\n\N{BUST IN SILHOUETTE} 90",
                        "sources": ["tracker:https://t.example.org/announce"]},
                       {"infoHash": A, "title": "duplicate"})

    rows, complete = sa.search("big buck bunny", installed(tmp_path).active(), fetch)
    assert complete and [r["id"] for r in rows] == [B, A]   # the addon's own count orders them
    assert all(r["seeders"] is None and r["seed_provenance"] == "provider" for r in rows)   # but is never shown as measured
    assert all(r["work"] == "Big Buck Bunny (2008)" and r["source"] == "Example Streams" for r in rows)
    assert sum("/stream/" in url for url in asked) == 1      # only the exact title match is followed
    assert sa.hints_for(B)["trackers"] == ("https://t.example.org/announce",)
    assert sa.hints_for(C) == {"trackers": (), "file": None}


def test_a_show_is_asked_for_the_named_episode_or_its_first(tmp_path):
    asked = []

    def fetch(url, limit):
        asked.append(url)
        if "/catalog/" in url:
            return metas(("tt0903747", "series", "Breaking Bad", "2008-2013"))
        return streams({"infoHash": A, "title": "Breaking.Bad.S02E05.mkv"})

    addons = installed(tmp_path).active()
    rows, _ = sa.search("breaking bad s02e05", addons, fetch)
    streamed = lambda: [url for url in asked if "/stream/" in url]  # noqa: E731
    assert rows[0]["kind"] == "show" and streamed()[-1].endswith("/stream/series/tt0903747%3A2%3A5.json")
    assert asked[-1].endswith("/meta/series/tt0903747.json")    # the episode list, for the picker
    assert not any("/catalog/movie/" in url for url in asked)   # an episode is never a film
    sa.search("breaking bad", addons, fetch)
    assert streamed()[-1].endswith("/stream/series/tt0903747%3A1%3A1.json")


def test_a_year_in_brackets_picks_the_edition_and_is_not_searched_as_part_of_the_name(tmp_path):
    """#10463: Find writes an identified film as "Title (Year)"; catalogues keep the year apart from the name."""
    asked = []

    def fetch(url, limit):
        asked.append(url)
        if "/catalog/movie/" in url:
            return metas(("tt0000001", "movie", "Fixture Film", "1999"), ("tt0000002", "movie", "Fixture Film", "2008"))
        return metas() if "/catalog/" in url else streams()

    def followed(text):
        asked.clear()
        sa.search(text, installed(tmp_path).active(), fetch)
        return [url.rsplit("/", 1)[1] for url in asked if "/stream/" in url]

    assert followed("Fixture Film (2008)") == ["tt0000002.json"]
    assert asked[0].endswith("/search=Fixture%20Film.json")
    assert followed("Fixture Film (2011)") == ["tt0000001.json", "tt0000002.json"]   # a wrong year hides nothing
    followed("Fixture, Film? (2008)")
    assert asked[0].endswith("/search=Fixture%2C%20Film%3F.json")
    followed("Fixture Film 2049")   # an unbracketed number may belong to the name
    assert asked[0].endswith("/search=Fixture%20Film%202049.json")
    followed("(2008)")
    assert asked[0].endswith("/search=%282008%29.json")


@pytest.mark.parametrize("query", ["tt1254207", "TT1254207", "Tt1254207"])
def test_an_imdb_id_skips_the_catalogue(tmp_path, query):
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return streams({"infoHash": A, "title": "x"}) if "/movie/" in url else streams()

    rows, complete = sa.search(query, installed(tmp_path).active(), fetch)
    assert complete and [r["id"] for r in rows] == [A] and not any("/catalog/" in url for url in asked)
    assert any(url.endswith("/stream/movie/tt1254207.json") for url in asked)
    assert any(url.endswith("/stream/series/tt1254207%3A1%3A1.json") for url in asked)


@pytest.mark.parametrize("query", ["tt１２５４２０７", "tt١٢٥٤٢٠٧", "tt1234", "tt12345678901"])
def test_noncanonical_imdb_digits_are_not_forwarded_as_stream_ids(tmp_path, query):
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return metas()

    rows, complete = sa.search(query, installed(tmp_path).active(), fetch)
    assert not rows and complete
    assert asked and all("/catalog/" in url for url in asked)



def test_no_stream_addon_means_no_request_at_all(tmp_path):
    def fetch(url, limit):
        raise AssertionError("nothing may be fetched")

    assert sa.search("big buck bunny", registry(tmp_path).active(), fetch) == ([], True)


def test_a_failing_addon_marks_the_answer_incomplete_and_keeps_the_others(tmp_path):
    reg = installed(tmp_path)
    reg.install("https://down.example.org/manifest.json", sa.parse_manifest(STREAM_MANIFEST))

    def fetch(url, limit):
        if "/catalog/" in url:
            return metas(("tt1254207", "movie", "Big Buck Bunny", "2008")) if "/movie/" in url else metas()
        if "down.example.org" in url:
            raise OSError("down")
        return streams({"infoHash": A, "title": "BBB"})

    rows, complete = sa.search("big buck bunny", reg.active(), fetch)
    assert [r["id"] for r in rows] == [A] and complete is False


def test_a_stopped_search_asks_nothing_further(tmp_path):
    def fetch(url, limit):
        raise AssertionError("stopped before any request")

    assert sa.search("big buck bunny", installed(tmp_path).active(), fetch, lambda: True) == ([], False)


def test_stream_addons_are_only_asked_for_types_and_ids_they_serve(tmp_path):
    reg = registry(tmp_path)
    reg.install(STREAMS, sa.parse_manifest(json.dumps({
        "id": "x", "name": "Films only", "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["kitsu:"]}],
        "types": ["movie"]}).encode()))

    def fetch(url, limit):
        assert "/catalog/" in url, url
        return metas(("tt1254207", "movie", "Big Buck Bunny", "2008")) if "/movie/" in url else metas()

    assert sa.search("big buck bunny", reg.active(), fetch) == ([], True)


def test_remembered_hints_are_bounded_and_forgotten_when_addons_change(tmp_path):
    sa.forget_hints()
    for n in range(sa.MAX_HINTS + 5):
        sa.remember_hints(f"{n:040x}", {"trackers": (), "file": n})
    assert sa.hints_for(f"{0:040x}")["file"] is None and sa.hints_for(f"{sa.MAX_HINTS + 4:040x}")["file"] == sa.MAX_HINTS + 4
    sa.change({"action": "remove", "url": sa.CINEMETA}, lambda url: b"", registry(tmp_path))
    assert sa.hints_for(f"{sa.MAX_HINTS + 4:040x}")["file"] is None


def test_testing_an_addon_reports_plainly_and_refreshes_what_is_kept(tmp_path):
    reg = installed(tmp_path)
    grown = json.dumps({**json.loads(STREAM_MANIFEST), "name": "Example Streams", "version": "2.0.0", "catalogs": [
        {"type": "movie", "id": "all", "extraSupported": ["search"]}]}).encode()
    result = sa.change({"action": "test", "url": STREAMS}, lambda url: grown, reg)
    assert result == {"url": STREAMS, "ok": True, "message": (
        "Example Streams passed the manifest check. It says it names titles and lists torrents. No search was run.")}
    kept = next(a for a in reg.read() if a["url"] == STREAMS)
    assert kept["manifest"]["version"] == "2.0.0" and kept["manifest"]["search"] == [["movie", "all"]] and kept["on"] is True

    def down(url):
        raise OSError("could not connect")

    failed = sa.change({"action": "test", "url": STREAMS}, down, reg)
    assert failed["ok"] is False and failed["message"] == (
        "Example Streams did not pass the manifest check: could not connect")
    assert sa.change({"action": "test", "url": STREAMS}, lambda url: b"<html>", reg)["ok"] is False
    assert next(a for a in reg.read() if a["url"] == STREAMS)["manifest"]["version"] == "2.0.0"   # a bad answer changes nothing
    with pytest.raises(ValueError, match="not installed"):
        sa.change({"action": "test", "url": "https://other.example.org/manifest.json"}, lambda url: grown, reg)


@pytest.mark.parametrize("value", [None, {}, 3, False, "not an array"])
def test_non_array_addon_envelopes_are_not_successful_empty_answers(value):
    title = sa.Title("tt1254207", "movie", "Synthetic")
    with pytest.raises(ValueError):
        sa.parse_titles(json.dumps({"metas": value}).encode(), "movie")
    with pytest.raises(ValueError):
        sa.parse_streams(json.dumps({"streams": value}).encode(), title, "fixture")


def test_missing_envelope_is_not_success_but_empty_array_is():
    title = sa.Title("tt1254207", "movie", "Synthetic")
    with pytest.raises(ValueError):
        sa.parse_titles(b"{}", "movie")
    with pytest.raises(ValueError):
        sa.parse_streams(b"{}", title, "fixture")
    assert sa.parse_titles(b'{"metas":[]}', "movie") == []
    assert sa.parse_streams(b'{"streams":[]}', title, "fixture") == []


@pytest.mark.parametrize("bad_name", [[], {}, None, 7])
def test_malformed_catalogue_extra_name_does_not_crash_or_admit_it(bad_name):
    doc = json.loads(STREAM_MANIFEST)
    doc["catalogs"] = [
        {"type": "movie", "id": "bad", "extra": [
            {"name": "search"}, {"name": bad_name, "isRequired": True}]},
        {"type": "movie", "id": "good", "extra": [{"name": "search"}]},
    ]
    manifest = sa.parse_manifest(json.dumps(doc).encode())
    assert manifest["search"] == [["movie", "good"]]
    assert manifest["stream"] is not None


def test_malformed_catalogue_and_stream_envelopes_preserve_healthy_siblings(tmp_path):
    reg = installed(tmp_path)
    malformed = "https://broken.example.org/manifest.json"
    manifest = json.loads(STREAM_MANIFEST)
    manifest["catalogs"] = [{"type": "movie", "id": "top", "extraSupported": ["search"]}]
    reg.install(malformed, sa.parse_manifest(json.dumps(manifest).encode()))

    def fetch(url, limit):
        if "broken.example.org" in url:
            return b'{"error":"temporarily unavailable"}'
        if "/catalog/" in url:
            return metas(("tt1254207", "movie", "Big Buck Bunny", "2008")) if "/movie/" in url else metas()
        return streams({"infoHash": A, "title": "Synthetic"})

    rows, complete = sa.search("big buck bunny", reg.active(), fetch)
    assert [row["id"] for row in rows] == [A] and complete is False


def test_signature_tracks_capabilities_order_and_hides_manifest_addresses():
    first = {"url": "https://example.org/private-config/manifest.json", "on": True,
             "manifest": {"name": "Example", "version": "1", "stream": {"types": ["movie"], "prefixes": ["tt"]}}}
    second = {"url": "https://other.example.org/manifest.json", "on": True,
              "manifest": {"name": "Other", "search": [["movie", "top"]]}}
    key = sa.signature([first, second])
    assert len(key) == 64 and all(c in "0123456789abcdef" for c in key)
    assert "private-config" not in key
    assert sa.signature([dict(reversed(list(first.items()))), second]) == key
    assert sa.signature([second, first]) != key
    for changes in ({"version": "2"}, {"name": "Renamed"}, {"search": [["movie", "new"]]},
                    {"stream": {"types": ["series"], "prefixes": ["tt"]}},
                    {"stream": {"types": ["movie"], "prefixes": ["other"]}}):
        modified = {**first, "manifest": {**first["manifest"], **changes}}
        assert sa.signature([modified, second]) != key


@pytest.mark.parametrize("bad", [123, True, None, 1.5])
def test_saved_catalogue_ids_must_be_strings(tmp_path, bad):
    reg = registry(tmp_path)
    manifest = sa.parse_manifest(CINEMETA_MANIFEST)
    manifest["search"] = [["movie", bad], ["movie", "123"]]
    assert reg.store.write({"addons": [{"url": sa.CINEMETA, "on": True, "manifest": manifest}]})
    search = reg.active()[0]["manifest"]["search"]
    assert search == [["movie", "123"]]
    assert sa.catalog_url(sa.CINEMETA, *search[0], "fixture").endswith("/movie/123/search=fixture.json")


@pytest.mark.parametrize("bad", [123, True, None, 1.5])
def test_saved_addon_without_any_valid_capability_uses_existing_fallback(tmp_path, bad):
    reg = registry(tmp_path)
    manifest = sa.parse_manifest(CINEMETA_MANIFEST)
    manifest["search"] = [["movie", bad]]
    assert reg.store.write({"addons": [{"url": STREAMS, "on": True, "manifest": manifest}]})
    assert [a["url"] for a in reg.read()] == [sa.CINEMETA]


def test_saved_stream_addon_keeps_stream_scope_when_invalid_catalogue_is_filtered(tmp_path):
    reg = registry(tmp_path)
    manifest = sa.parse_manifest(STREAM_MANIFEST)
    manifest["search"] = [["movie", 123]]
    assert reg.store.write({"addons": [{"url": STREAMS, "on": True, "manifest": manifest}]})
    active = reg.active()
    assert len(active) == 1
    assert active[0]["manifest"]["search"] == []
    assert active[0]["manifest"]["stream"] == manifest["stream"]


@pytest.mark.parametrize("action", ["install", "test"])
def test_a_system_error_while_fetching_names_no_file_on_this_computer(tmp_path, action):
    reg = installed(tmp_path)

    def broken(url):
        raise FileNotFoundError(2, "No such file or directory", "/usr/bin/curl")

    try:
        shown = sa.change({"action": action, "url": STREAMS}, broken, reg)["message"]
    except OSError as exc:
        shown = str(exc)
    assert "/usr/bin" not in shown and "Errno" not in shown
    assert shown.endswith("That addon could not be fetched on this computer. Try again shortly.")

@pytest.mark.parametrize("error", ["private provider failure", {"message": "secret address"}, True])
@pytest.mark.parametrize("key", ["metas", "streams"])
def test_error_envelope_is_not_a_successful_empty_answer(key, error):
    raw = json.dumps({key: [], "error": error}).encode()
    with pytest.raises(ValueError, match="answer could not be read") as failure:
        if key == "metas":
            sa.parse_titles(raw, "movie")
        else:
            sa.parse_streams(raw, sa.Title("tt1254207", "movie", "Synthetic"), "fixture")
    assert "private provider" not in str(failure.value)
    assert "secret address" not in str(failure.value)


@pytest.mark.parametrize("stage", ["catalog", "stream"])
def test_error_envelope_preserves_independent_addon_results(tmp_path, stage):
    reg = installed(tmp_path)
    manifest = json.loads(STREAM_MANIFEST)
    manifest["catalogs"] = [{"type": "movie", "id": "top", "extraSupported": ["search"]}]
    reg.install("https://broken.example.org/manifest.json",
                sa.parse_manifest(json.dumps(manifest).encode()))

    def fetch(url, limit):
        if "broken.example.org" in url and f"/{stage}/" in url:
            key = "metas" if stage == "catalog" else "streams"
            return json.dumps({key: [], "error": "private provider failure"}).encode()
        if "/catalog/" in url:
            return metas(("tt1254207", "movie", "Big Buck Bunny", "2008")) if "/movie/" in url else metas()
        return streams({"infoHash": A, "title": "Synthetic"})

    rows, complete = sa.search("big buck bunny", reg.active(), fetch)
    assert [row["id"] for row in rows] == [A]
    assert complete is False
    assert rows.coverage == "partial"
    prefix = "title" if stage == "catalog" else "torrent"
    assert rows.attempts[prefix + "_answers"] < rows.attempts[prefix + "_lookups"]
