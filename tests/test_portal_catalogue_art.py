"""Deterministic artwork acceptance, ambiguity, cancellation and cache tests."""
from types import SimpleNamespace

import pytest

import portal_catalogue_art as art
import portal_cover as pc

APPLE = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
CANON = APPLE.replace("100x100bb", "600x600bb")
FILM = ("film", "promising young woman", 2020, 0)
JPEG = b"\xff\xd8\xffimage\xff\xd9"


def row(**kw):
    return dict(kind="feature-movie", trackName="Promising Young Woman",
                releaseDate="2020-12-25", artworkUrl100=APPLE, **kw)


@pytest.mark.parametrize("url", [
    "https://is1-ssl.mzstatic.com.evil.org/image/thumb/Video/a/b/c.jpg/100x100bb.jpg",
    "https://user@is1-ssl.mzstatic.com/image/thumb/Video/a/b/c.jpg/100x100bb.jpg",
    APPLE + "?private=secret", APPLE.replace("https:", "http:"),
    APPLE.replace("/v4/", "/../"), "https://192.168.0.1/film.jpg",
])
def test_reject_untrusted_art_url(url):
    assert art.image_url(url) is None


def test_exact_movie_not_first_search_result():
    wrong = {**row(), "releaseDate": "2021-12-25"}
    assert art.catalogue_url(FILM, lambda _: {"results": [wrong, row()]}, lambda: False) == CANON
    assert art.catalogue_url(FILM, lambda _: {"results": [wrong]}, lambda: False) is None
    ambiguous = {**row(), "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}
    assert art.catalogue_url(FILM, lambda _: {"results": [row(), ambiguous]}, lambda: False) is None


def test_episode_prefers_exact_landscape_still():
    show = {"id": 123, "name": "Example", "image": {"medium": "https://static.tvmaze.com/uploads/images/medium_portrait/1/2.jpg"}}
    image = "https://static.tvmaze.com/uploads/images/medium_landscape/3/4.jpg"
    episode = {"season": 2, "number": 3, "image": {"medium": image}}
    def fetch(url):
        return [{"show": show}] if "search/shows" in url else episode
    assert art.catalogue_url(("episode", "example", 2, 3), fetch, lambda: False) == image
    assert art.catalogue_url(("episode", "example", 2, 4), fetch, lambda: False) is None


def test_positive_cache_survives_restart_and_cancel(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    calls = []
    def fetch_image(url):
        calls.append(url)
        return JPEG
    kwargs = dict(fetch=lambda _: {"results": [row()]}, fetch_image=fetch_image)
    assert art.resolve(FILM, object(), lambda: False, cache=PreparedCoverCache(tmp_path), **kwargs) == pc.Art(JPEG, "image/jpeg")
    assert art.resolve(FILM, object(), lambda: False, cache=PreparedCoverCache(tmp_path), **kwargs) == pc.Art(JPEG, "image/jpeg")
    assert calls == [CANON]
    assert art.resolve(FILM, object(), lambda: True, cache=PreparedCoverCache(tmp_path), **kwargs) is None


def test_headless_missing_receiver_art_qualifies_title_and_respects_consent(monkeypatch):
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner
    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    jobs = []
    bridge = pc.CoverBridge(lambda work: pytest.fail("wrong lane"))
    host._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge, link_readiness_provider=object()))
    monkeypatch.setattr(host, "_preview_submit", lambda work, lane: jobs.append(work))
    seen = []
    def resolve(query, provider, cancelled):
        seen.append(query)
        return pc.Art(JPEG, "image/jpeg")
    monkeypatch.setattr(art, "resolve", resolve)
    doc = {"external": {"title": "Promising Young Woman 2020 1080p BluRay.mkv", "receiver": "TV"}}
    host._publish_preview(doc, None)
    token = doc["cover_id"]
    assert token and len(jobs) == 1
    jobs.pop()()
    assert seen == [FILM] and bridge.request(token) == pc.Art(JPEG, "image/jpeg")
    host.cfg["external_title_duration_lookup"] = False
    host._publish_preview(doc, None)
    assert doc["cover_id"] is None and not bridge.current(token)


def test_external_art_without_acquisition_provider_reuses_exact_catalogue_cache(tmp_path, monkeypatch):
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    title = "Around.The.World.In.80.Days.1956.1080p.BluRay.x264.AAC5.1-[YTS.MX].mp4"
    query = ("film", "around the world in 80 days", 1956, 0)
    original_resolve = art.resolve
    calls = []
    def fetch(url):
        calls.append(url)
        return {"results": [
            {**row(), "trackName": "Around the World in 80 Days", "releaseDate": "2004-06-16",
             "artworkUrl100": APPLE.replace("film.jpg", "remake.jpg")},
            {**row(), "trackName": "Around the World in 80 Days", "releaseDate": "1956-10-17"},
        ]}
    def resolve(identity, provider, cancelled):
        assert identity == query and provider is None
        return original_resolve(identity, provider, cancelled, cache=PreparedCoverCache(tmp_path),
                                fetch=fetch, fetch_image=lambda url: JPEG if url == CANON else None)

    monkeypatch.setattr(art, "resolve", resolve)
    for _ in range(2):
        host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
        jobs = []
        bridge = pc.CoverBridge(lambda work: pytest.fail("wrong lane"))
        host._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge))
        def submit(work, lane):
            assert lane == "network"
            jobs.append(work)
        monkeypatch.setattr(host, "_preview_submit", submit)
        doc = {"external": {"title": title, "receiver": "TV"}}
        host._publish_preview(doc, None)
        token = doc["cover_id"]
        assert token and len(jobs) == 1
        jobs.pop()()
        assert bridge.request(token) == pc.Art(JPEG, "image/jpeg")
        assert doc["cover_year"] == 1956
        host.cfg["external_title_duration_lookup"] = False
        host._publish_preview(doc, None)
        assert doc["cover_id"] is None and not bridge.current(token)
    assert len(calls) == 1


def test_rejected_local_artwork_admission_is_not_pending(tmp_path, monkeypatch):
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner

    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    def reject(_work, lane):
        assert lane == "disk"
        raise RuntimeError("worker unavailable")
    monkeypatch.setattr(host, "_preview_submit", reject)
    bridge = pc.CoverBridge(host._cover_submit)
    cover = pc.Cover(tmp_path / "movie.mp4", "Movie", 2020, False, True)
    token = bridge.publish(cover)
    assert bridge.request(token) is False
    assert bridge.publish(None) is None and not bridge.current(token)


@pytest.mark.parametrize("metadata,content,expected", [
    ({"title": "Around the World in 80 Days", "metadataType": 1,
      "releaseDate": "1956-10-17"}, "opaque",
     ("film", "around the world in 80 days", 1956, 0)),
    ({"title": "Episode title", "seriesTitle": "Example", "season": 2, "episode": 3},
     "opaque", ("episode", "example", 2, 3)),
    ({"title": "Around the World in 80 Days (1956)", "metadataType": 1,
      "releaseDate": "2004-06-16"}, "opaque", None),
    ({"title": "Around the World in 80 Days (1956)"},
     "https://www.youtube.com/watch?v=abcdefghijk", None),
])
def test_real_external_snapshot_preserves_qualified_art_identity(monkeypatch, metadata, content, expected):
    from headless_external import ExternalPlayback
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner

    model = ExternalPlayback(cfg=lambda: {"external_title_duration_lookup": False,
                                         "external_duration_lookup": False})
    model.observe("TV", {"player_state": "PLAYING", "display_name": "Default Media Receiver",
                         "app_id": "A123", "media_session_id": 1,
                         "content_id": content, "current_time": 10.0,
                         "stream_type": "BUFFERED", "media_metadata": metadata}, ours=False)
    external = model.snapshot()
    assert external["catalogue_identity"] == expected
    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    jobs, seen = [], []
    bridge = pc.CoverBridge(lambda work: pytest.fail("wrong lane"))
    host._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge))
    monkeypatch.setattr(host, "_preview_submit", lambda work, lane: jobs.append(work))
    def resolve(query, provider, cancelled):
        seen.append(query)
        return pc.Art(JPEG, "image/jpeg")
    monkeypatch.setattr(art, "resolve", resolve)
    doc = {"external": external}
    host._publish_preview(doc, None)
    if expected is None:
        assert doc["cover_id"] is None and not jobs and not seen
    else:
        assert doc["cover_id"] and len(jobs) == 1
        jobs.pop()()
        assert seen == [expected] and bridge.request(doc["cover_id"]) == pc.Art(JPEG, "image/jpeg")
        if expected[0] == "film":
            assert doc["cover_year"] == 1956


@pytest.mark.parametrize("field", ["artworkUrl60", "artworkUrl30"])
def test_exact_movie_recovers_alternate_artwork_field(field):
    result = {**row(), "artworkUrl100": None, field: APPLE}
    assert art.catalogue_url(FILM, lambda _: {"results": [result]}, lambda: False) == CANON
    conflict = {**row(), "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}
    assert art.catalogue_url(FILM, lambda _: {"results": [result, conflict]}, lambda: False) is None


@pytest.mark.parametrize("failure", [None, b"not an image", OSError("CDN failure")])
def test_exact_film_retries_smaller_rendition_and_caches(tmp_path, monkeypatch, failure):
    from portal_cover_cache import PreparedCoverCache
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    calls = []

    def fetch_image(url):
        calls.append(url)
        if url == CANON:
            if isinstance(failure, Exception):
                raise failure
            return failure
        assert url == APPLE
        return JPEG

    kwargs = dict(fetch=lambda _: {"results": [row()]}, fetch_image=fetch_image)
    for _ in range(2):
        assert art.resolve(FILM, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                           **kwargs) == pc.Art(JPEG, "image/jpeg")
    assert calls == [CANON, APPLE]


def test_small_rendition_retains_url_validation():
    assert art._approved_image_variant(CANON)
    assert art._approved_image_variant(APPLE)
    assert not art._approved_image_variant(APPLE + "?secret=x")
    assert not art._approved_image_variant(APPLE.replace("100x100", "900x900"))
    assert not art._approved_image_variant(APPLE.replace("is1-ssl.mzstatic.com", "example.com"))


def test_cancelled_large_artwork_never_retries(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    calls = []

    def fetch_image(url):
        calls.append(url)
        return None

    assert art.resolve(FILM, None, lambda: bool(calls), cache=PreparedCoverCache(tmp_path),
                       fetch=lambda _: {"results": [row()]}, fetch_image=fetch_image) is None
    assert calls == [CANON]


def test_almost_famous_bare_title_art_and_runtime_use_unique_release(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache
    from external_identity import external_title_query
    from link_acquisition import _title_duration_result

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    query = external_title_query({"title": "Almost Famous"})
    assert query == ("programme", "almost famous", 0, 0)
    # Synthetic provider fixture, not a claim about the running stream's cut.
    movie = {**row(), "trackName": "Almost Famous", "releaseDate": "2000-09-13",
             "trackTimeMillis": 7320000}
    calls = []

    def fetch(url):
        calls.append(url)
        return [] if "tvmaze.com" in url else {"results": [movie]}

    assert _title_duration_result(query, fetch, lambda: False) == 7320
    cache = PreparedCoverCache(tmp_path)
    assert art.resolve(query, None, lambda: False, cache=cache, fetch=fetch,
                       fetch_image=lambda _: JPEG) == pc.Art(JPEG, "image/jpeg")
    calls.clear()
    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=lambda _: pytest.fail("cached")) == pc.Art(JPEG, "image/jpeg")
    assert calls == []
    for other in ({**movie, "releaseDate": "2024-01-01"},
                  {**movie, "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")},
                  {**movie, "releaseDate": None}):
        assert art.catalogue_url(query, lambda url: [] if "tvmaze.com" in url else
                                 {"results": [movie, other]}, lambda: False) is None
    assert art.catalogue_url(query, lambda _: [{"show": {"name": "Almost Famous"}}],
                             lambda: False) is None


def test_almost_famous_bare_title_art_reaches_headless_cover_bridge(monkeypatch):
    from headless_external import ExternalPlayback
    from headless_portal import HeadlessPortalHost
    from headless_owner import HeadlessOwner

    model = ExternalPlayback(cfg=lambda: {"external_title_duration_lookup": False,
                                          "external_duration_lookup": False})
    model.observe("TV", {"player_state": "PLAYING", "display_name": "Default Media Receiver",
                         "app_id": "A123", "media_session_id": 1, "content_id": "opaque",
                         "current_time": 10.0, "stream_type": "BUFFERED",
                         "media_metadata": {"title": "Almost Famous"}}, ours=False)
    host = HeadlessPortalHost(HeadlessOwner(), cfg={}, save=lambda _: None)
    jobs = []
    bridge = pc.CoverBridge(lambda _: pytest.fail("wrong lane"))
    host._portal = SimpleNamespace(server=SimpleNamespace(cover_bridge=bridge))
    monkeypatch.setattr(host, "_preview_submit", lambda work, lane: jobs.append(work))

    def resolve(query, provider, cancelled):
        assert query == ("programme", "almost famous", 0, 0)
        return pc.Art(JPEG, "image/jpeg")

    monkeypatch.setattr(art, "resolve", resolve)
    doc = {"external": model.snapshot()}
    host._publish_preview(doc, None)
    token = doc["cover_id"]
    assert token and len(jobs) == 1
    jobs.pop()()
    assert bridge.request(token) == pc.Art(JPEG, "image/jpeg")
    host.cfg["external_title_duration_lookup"] = False
    host._publish_preview(doc, None)
    assert doc["cover_id"] is None and not bridge.current(token)


@pytest.mark.parametrize("runtime", [None, 9720000])
def test_bare_film_art_independent_of_runtime(runtime):
    movie = {**row(), "trackName": "Almost Famous", "releaseDate": "2000-09-13",
             "trackTimeMillis": 7320000}
    def fetch(url):
        return [] if "tvmaze.com" in url else {"results": [movie, {**movie, "trackTimeMillis": runtime}]}
    assert art.catalogue_url(("programme", "almost famous", 0, 0), fetch, lambda: False) == CANON


def test_bare_programme_art_ignores_missing_duplicate_image_but_rejects_conflict():
    query = ("programme", "example film", 0, 0)
    movie = {**row(), "trackName": "Example Film", "releaseDate": "2000-01-01"}
    missing = {**movie, "artworkUrl100": None, "artworkUrl60": None, "artworkUrl30": None}

    def fetch(rows):
        return lambda url: [] if "tvmaze.com" in url else {"results": rows}

    assert art.catalogue_url(query, fetch([movie, missing]), lambda: False) == CANON
    conflict = {**movie, "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}
    assert art.catalogue_url(query, fetch([movie, conflict]), lambda: False) is None


@pytest.mark.parametrize("failure", [None, OSError("offline"), TimeoutError("TV timeout")])
def test_documented_film_art_survives_tv_catalogue_outage(failure):
    movie = {**row(), "trackName": "Almost Famous", "releaseDate": "2000-09-13"}
    def fetch(url):
        if "tvmaze.com" in url:
            if isinstance(failure, Exception):
                raise failure
            return None
        return {"results": [{**movie, "releaseDate": "2024-01-01",
                              "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}, movie]}
    assert art.catalogue_url(("programme", "almost famous", 0, 0), fetch, lambda: False) == CANON
    assert art.catalogue_url(("programme", "unverified title", 0, 0), fetch, lambda: False) is None
    assert art.catalogue_url(("programme", "almost famous", 0, 0), fetch, lambda: True) is None

@pytest.mark.parametrize("age", [0, 86399, 86400, 86401, -1])
def test_bare_art_cache_freshness_and_ambiguity_after_restart(tmp_path, monkeypatch, age):
    import os
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    query = ("programme", "almost famous", 0, 0)
    movie = {**row(), "trackName": "Almost Famous", "releaseDate": "2000-09-13",
             "trackTimeMillis": 7320000}
    calls = []

    def unique(url):
        return [] if "tvmaze.com" in url else {"results": [movie]}

    def ambiguous(url):
        calls.append(url)
        return [] if "tvmaze.com" in url else {"results": [
            movie, {**movie, "artworkUrl100": APPLE.replace("film.jpg", "other.jpg")}]}

    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=unique, fetch_image=lambda _: JPEG) == pc.Art(JPEG, "image/jpeg")
    entry, = tmp_path.glob("*.art")
    # A fixed wall clock and explicit on-disk timestamp avoid sleeps/flakes.
    now = 1_800_000_000
    os.utime(entry, (now - age, now - age))
    monkeypatch.setattr(art.time, "time", lambda: now)
    result = art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                         fetch=ambiguous, fetch_image=lambda _: pytest.fail("ambiguous artwork"))
    if 0 <= age < 86400:
        assert result == pc.Art(JPEG, "image/jpeg") and not calls
    else:
        assert result is None and len(calls) == 2


def test_corrupt_catalogue_art_is_never_returned_and_recovery_is_persistent(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    fetch = lambda _: {"results": [row()]}  # noqa: E731
    assert art.resolve(FILM, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=lambda _: JPEG) == pc.Art(JPEG, "image/jpeg")
    entry, = tmp_path.glob("*.art")
    entry.write_bytes(b"torn invalid image")
    assert art.resolve(FILM, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=lambda _: None) is None
    replacement = b"\xff\xd8\xffreplacement\xff\xd9"
    assert art.resolve(FILM, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=lambda _: replacement) == pc.Art(replacement, "image/jpeg")
    assert art.resolve(FILM, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=lambda _: pytest.fail("cache miss"),
                       fetch_image=lambda _: pytest.fail("cache miss")) == pc.Art(replacement, "image/jpeg")


def test_cancelled_catalogue_fetch_never_publishes_positive_cache(tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    stopped = []

    def image(_url):
        stopped.append(True)
        return JPEG

    assert art.resolve(FILM, None, lambda: bool(stopped), cache=PreparedCoverCache(tmp_path),
                       fetch=lambda _: {"results": [row()]}, fetch_image=image) is None
    assert not list(tmp_path.glob("*.art"))



@pytest.mark.parametrize("primary", ["empty", "cdn_failed", "slow_cdn"])
def test_darling_independent_commons_art_survives_storefront_or_cdn_failure(tmp_path, monkeypatch, primary):
    import base64
    import hashlib
    from urllib.parse import quote

    import catalogue_https
    from external_identity import external_title_query
    from portal_cover_cache import PreparedCoverCache
    from wikimedia_duration import commons_image_url

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    query = external_title_query({"title": "Darling.1965.1080p.BluRay.x264.YIFY.mp4"})
    assert query == ("film", "darling", 1965, 0)
    file = "Darling_(1965_film).webp"
    digest = hashlib.md5(file.encode(), usedforsecurity=False).hexdigest()
    url = f"https://upload.wikimedia.org/wikipedia/commons/{digest[0]}/{digest[:2]}/{quote(file, safe='')}"
    data = base64.b64decode("UklGRh4AAABXRUJQVlA4TBEAAAAvAUAAAAdQssqUtv+BiOh/AAA=")
    assert commons_image_url(url, file) == url
    assert art.image_url(url) is None  # Apple rows cannot bypass licence qualification.
    assert art._approved_image_variant(url)
    def claim(value):
        return {"mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}
    film = {"labels": {"en": {"value": "Darling"}}, "claims": {
        "P31": [claim({"id": "Q11424"})],
        "P577": [claim({"time": "+1965-01-01T00:00:00Z", "precision": 9})],
        "P18": [claim(file)],
    }}
    image_info = {"url": url, "width": 2, "height": 2, "size": len(data), "mime": "image/webp",
                  "extmetadata": {"LicenseShortName": {"value": "Public domain"},
                                   "AttributionRequired": {"value": "false"}}}
    calls, images = [], []

    def fetch(target):
        calls.append(catalogue_https.endpoint(target)[0])
        if "itunes.apple.com" in target:
            if primary == "empty":
                return {"results": []}
            return {"results": [{**row(), "trackName": "Darling", "releaseDate": "1965-01-01"}]}
        if "wbsearchentities" in target:
            return {"search": [{"id": "Q1", "label": "Darling"}]}
        if "wbgetentities" in target:
            return {"entities": {"Q1": film}}
        assert target.startswith("https://commons.wikimedia.org/")
        return {"query": {"pages": {"1": {"ns": 6, "title": "File:" + file, "imageinfo": [image_info]}}}}

    def fetch_image(target):
        images.append(target)
        assert art._approved_image_variant(target)
        return data if target == url else None

    kwargs = {"fetch": fetch, "fetch_image": fetch_image}
    if primary == "slow_cdn":
        now = [100.0]
        monkeypatch.setattr(art.time, "monotonic", lambda: now[0])

        def slow_metadata(target, cancelled, deadline):
            assert not cancelled() and deadline > now[0]
            expected = 2 if "itunes.apple.com" in target else 3
            assert deadline - now[0] == expected
            now[0] = deadline - .1
            return fetch(target)

        def slow_image(target, cancelled, deadline):
            assert not cancelled()
            assert deadline - now[0] == (5 if target == url else 2)
            if target != url:
                images.append(target)
                now[0] = deadline
                raise TimeoutError("CDN unavailable")
            now[0] = deadline - .1
            return fetch_image(target)

        monkeypatch.setattr(catalogue_https, "fetch_json", slow_metadata)
        monkeypatch.setattr(art, "_pinned_image", slow_image)
        kwargs = {}

    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       **kwargs) == pc.Art(data, "image/webp")
    assert calls[-3:] == ["www.wikidata.org", "www.wikidata.org", "commons.wikimedia.org"]
    assert images[-1] == url
    calls.clear()
    images.clear()
    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=fetch_image) == pc.Art(data, "image/webp")
    assert not calls and not images

    # Changing any licence, identity or byte-budget assertion must fail closed.
    from wikimedia_duration import film_image_url
    original = image_info.copy()
    for invalid in (
        {"extmetadata": {"LicenseShortName": {"value": "CC BY-SA"},
                         "AttributionRequired": {"value": "true"}}},
        {"url": "https://127.0.0.1/private.webp"},
        {"width": 999999}, {"size": pc.MAX_ART_BYTES + 1}, {"mime": "text/html"},
    ):
        image_info.update(invalid)
        assert film_image_url("darling", 1965, fetch, lambda: False) is None
        image_info.clear()
        image_info.update(original)
    assert commons_image_url(url + "?secret=x") is None
    assert commons_image_url(url.replace("/commons/", "/commons/thumb/")) is None
    assert pc._sniff(data[:-1]) is None
    assert pc._sniff(data[:8] + b"WAVE" + data[12:]) is None


def test_webp_admission_rejects_oversized_animated_and_inconsistent_rasters():
    import base64

    # Actual encoder-generated VP8, VP8L and extended alpha WebP images.
    lossless = base64.b64decode("UklGRhwAAABXRUJQVlA4TA8AAAAvAUAAAAcQ/Y/+ByKi/wEA")
    lossy = base64.b64decode("UklGRjwAAABXRUJQVlA4IDAAAADQAQCdASoCAAIAAUAmJaACdLoB+AADsAD+8ut//NgVzXPv9//S4P0uD9Lg/9KQAAA=")
    alpha = base64.b64decode("UklGRl4AAABXRUJQVlA4WAoAAAAQAAAAAgAAAQAAQUxQSAcAAAAAZGRkZGRkAFZQOCAwAAAA0AEAnQEqAwACAAFAJiWgAnS6AfgAA7AA/vLrf/zYFc1z7/f/0uD9Lg/S4P/SkAAA")
    for image in (lossless, lossy, alpha):
        assert pc._sniff(image) == "image/webp"

    def replace(image, offset, value):
        return image[:offset] + value + image[offset + len(value):]

    def append_chunk(image, tag, payload):
        result = image + tag + len(payload).to_bytes(4, "little") + payload
        if len(payload) & 1:
            result += b"\0"
        return replace(result, 4, (len(result) - 8).to_bytes(4, "little"))

    for invalid in (
        replace(lossless, 21, (0x3FFF | (0x3FFF << 14)).to_bytes(4, "little")),
        replace(lossy, 26, (4097).to_bytes(2, "little")),
        replace(alpha, 20, b"\x12"),  # animated extended canvas
        replace(alpha, 24, b"\x03\0\0"),  # mismatched canvas/image dimensions
        append_chunk(alpha, b"ANMF", b"frame"),
        append_chunk(lossy, b"VP8 ", lossy[20:]),
        replace(lossless, 16, (65535).to_bytes(4, "little")),
        lossless[:-1],
        replace(lossless, len(lossless) - 1, b"\xff"),  # invalid RIFF padding
    ):
        assert pc._sniff(invalid) is None


@pytest.mark.parametrize("tv,rows,expected", [
    (None, [], ("almost famous", 2000)),
    ([], [{"kind": "feature-movie", "trackName": "Almost Famous", "releaseDate": "2000-09-13"}],
     ("almost famous", 2000)),
    ([], [], None),
    ([{"show": {"name": "Almost Famous"}}], [], None),
    ([], [{"kind": "feature-movie", "trackName": "Almost Famous", "releaseDate": "2000-09-13"},
          {"kind": "feature-movie", "trackName": "Almost Famous", "releaseDate": "2024-01-01"}], None),
])
def test_independent_art_fallback_requires_qualified_film(tv, rows, expected):
    calls, qualified = [], []

    def fetch(url):
        return tv if "tvmaze.com" in url else {"results": rows}

    def fallback(name, year, fetcher, cancelled):
        calls.append((name, year))
        assert fetcher is fetch and not cancelled()
        return "licensed-art"

    result = art.catalogue_url(("programme", "almost famous", 0, 0), fetch, lambda: False,
                               film_fallback=fallback,
                               qualified_film=lambda name, year: qualified.append((name, year)))
    assert result == ("licensed-art" if expected else None)
    assert calls == ([expected] if expected else [])
    assert qualified == calls


@pytest.mark.parametrize("tv", [None, []])
@pytest.mark.parametrize("failure", ["storefront_no_art", "cdn_failure"])
def test_qualified_bare_film_falls_back_and_reuses_persistent_art(tmp_path, monkeypatch, tv, failure):
    import hashlib
    from urllib.parse import quote

    import wikimedia_duration
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    filename = "Almost_Famous_film.jpg"
    digest = hashlib.md5(filename.encode(), usedforsecurity=False).hexdigest()
    commons = (f"https://upload.wikimedia.org/wikipedia/commons/{digest[0]}/{digest[:2]}/"
               + quote(filename, safe=""))
    assert art._approved_image_variant(commons)
    movie = {"kind": "feature-movie", "trackName": "Almost Famous", "releaseDate": "2000-09-13"}
    if failure == "cdn_failure":
        movie["artworkUrl100"] = APPLE
    fallback_calls, images = [], []

    def fallback(name, year, _fetch, cancelled):
        assert not cancelled()
        fallback_calls.append((name, year))
        return commons

    monkeypatch.setattr(wikimedia_duration, "film_image_url", fallback)

    def fetch(url):
        return tv if "tvmaze.com" in url else {"results": [movie]}

    def image(url):
        images.append(url)
        return JPEG if url == commons else None

    query = ("programme", "almost famous", 0, 0)
    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=fetch, fetch_image=image) == pc.Art(JPEG, "image/jpeg")
    assert fallback_calls == [("almost famous", 2000)]
    assert images == ([CANON, APPLE, commons] if failure == "cdn_failure" else [commons])
    assert art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                       fetch=lambda _: pytest.fail("cache miss"),
                       fetch_image=lambda _: pytest.fail("cache miss")) == pc.Art(JPEG, "image/jpeg")


def test_canonical_artwork_reuses_known_url_and_invalidates_changed_image(tmp_path, monkeypatch):
    from external_metadata_cache import MetadataCache
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    db = MetadataCache(tmp_path / "metadata.sqlite3")
    record = {"kind": "film", "title": "Promising Young Woman", "year": 2020,
              "provider": "Apple", "provider_id": 101, "confidence": 0.99,
              "match_basis": "exact_title_year_unique", "artwork": APPLE}
    assert db.put(FILM, record)
    byte_cache = PreparedCoverCache(tmp_path / "covers")
    calls = []
    original = art.resolve

    def fetch_image(url):
        calls.append(url)
        return JPEG if "film.jpg" in url else b"\xff\xd8\xffnew\xff\xd9"

    def resolve(query, provider, cancelled, **kwargs):
        return original(query, provider, cancelled, cache=byte_cache,
                        fetch=lambda _: pytest.fail("repeated catalogue title lookup"),
                        fetch_image=fetch_image, **kwargs)

    monkeypatch.setattr(art, "resolve", resolve)
    assert art.resolve_with_knowledge(FILM, None, lambda: False, db) == pc.Art(JPEG, "image/jpeg")
    assert art.resolve_with_knowledge(FILM, None, lambda: False, db) == pc.Art(JPEG, "image/jpeg")
    assert calls == [CANON]
    changed = APPLE.replace("film.jpg", "changed.jpg")
    assert db.put(FILM, dict(record, artwork=changed))
    assert art.resolve_with_knowledge(FILM, None, lambda: False, db) == pc.Art(
        b"\xff\xd8\xffnew\xff\xd9", "image/jpeg")
    assert calls == [CANON, CANON.replace("film.jpg", "changed.jpg")]


def test_canonical_artwork_miss_unsafe_stale_or_cancelled_preserves_policy(tmp_path, monkeypatch):
    from external_metadata_cache import MetadataCache
    import time

    db = MetadataCache(tmp_path / "metadata.sqlite3")
    query = ("programme", "promising young woman", 0, 0)
    record = {"kind": "film", "title": "Promising Young Woman", "year": 2020,
              "provider": "Apple", "provider_id": 101, "confidence": 0.99,
              "match_basis": "exact_title_year_unique", "artwork": APPLE}
    calls = []
    def resolve(q, provider, cancelled, **kwargs):
        calls.append((q, kwargs))
        return None
    monkeypatch.setattr(art, "resolve", resolve)
    art.resolve_with_knowledge(query, None, lambda: False, db)
    assert calls[-1] == (query, {})
    assert db.put(query, record, observed_at=time.time() - 86401)
    art.resolve_with_knowledge(query, None, lambda: False, db)
    assert calls[-1] == (query, {})
    assert db.put(query, dict(record, artwork="https://evil.invalid/image.jpg"))
    # Missing artwork is merged with the old value, but its independent age
    # remains stale for a bare programme.
    art.resolve_with_knowledge(query, None, lambda: False, db)
    assert calls[-1] == (query, {})
    before = len(calls)
    assert art.resolve_with_knowledge(query, None, lambda: True, db) is None
    assert len(calls) == before


def test_external_cover_worker_uses_shared_knowledge(tmp_path, monkeypatch):
    from headless_portal_preview import HeadlessPreviewMixin
    knowledge = SimpleNamespace(path=tmp_path / "metadata.sqlite3")
    cover = pc.ExternalCover("", "Promising Young Woman", 2020, "TV", FILM)
    calls = []
    def resolve(query, provider, cancelled, source):
        calls.append((query, source))
        assert not cancelled()
        return pc.Art(JPEG, "image/jpeg")
    monkeypatch.setattr(art, "resolve_with_knowledge", resolve)
    assert HeadlessPreviewMixin._resolve_external_cover(cover, None, lambda: False, knowledge) == pc.Art(
        JPEG, "image/jpeg")
    assert calls == [(FILM, knowledge)]


def test_owned_cover_worker_uses_shared_knowledge(tmp_path, monkeypatch):
    import settings
    from headless_portal_preview import HeadlessPreviewMixin

    knowledge = SimpleNamespace(path=tmp_path / "metadata.sqlite3")
    cover = SimpleNamespace(query=FILM)
    enabled = [True]
    calls = []

    def resolve(query, provider, cancelled, source):
        calls.append((query, provider, source, cancelled()))
        return pc.Art(JPEG, "image/jpeg")

    monkeypatch.setattr(art, "resolve_with_knowledge", resolve)
    monkeypatch.setattr(settings.ExternalLookupSettings, "from_config",
                        lambda cfg: SimpleNamespace(title=enabled[0]))
    host = SimpleNamespace(
        _closing=False, cfg={}, owner=SimpleNamespace(external=SimpleNamespace(duration_cache=knowledge)),
        _prepared_covers=SimpleNamespace(resolve=lambda c, **kw: kw["catalogue_art"](c, lambda: False)))
    server = SimpleNamespace(link_readiness_provider="provider")

    def run():
        return HeadlessPreviewMixin._resolve_owned_cover(host, cover, server, lambda: False)

    assert run() == pc.Art(JPEG, "image/jpeg")
    enabled[0] = False
    run()
    assert calls == [(FILM, "provider", knowledge, False), (FILM, "provider", knowledge, True)]


@pytest.mark.parametrize("default", ["empty", "unrelated", "truncated", "conflict", "unavailable"])
def test_great_race_bare_art_only_retries_complete_storefront_miss(default):
    query = ("programme", "the great race", 0, 0)
    movie = {**row(), "trackName": "The Great Race", "releaseDate": "1965-07-01"}
    unrelated = {**movie, "trackName": "Another film"}
    calls = []

    def fetch(url):
        calls.append(url)
        if "tvmaze.com" in url:
            return []
        if "country=GB" in url:
            return {"results": [movie]}
        return {"empty": {"results": []}, "unrelated": {"results": [unrelated]},
                "truncated": {"results": [unrelated] * 50},
                "conflict": {"results": [movie, {**movie, "releaseDate": "2000-01-01"}]},
                "unavailable": None}[default]

    result = art.catalogue_url(query, fetch, lambda: False)
    retry = default in {"empty", "unrelated"}
    assert result == (CANON if retry else None)
    assert len(calls) == (3 if retry else 2)
    assert any("country=GB" in url for url in calls) is retry


@pytest.mark.parametrize("outcome", ["success", "missing", "cancelled"])
def test_failed_known_art_requalifies_without_bypassing_cancellation(tmp_path, monkeypatch, outcome):
    from external_metadata_cache import MetadataCache

    query = ("film", "the great race", 1965, 0)
    db = MetadataCache(tmp_path / "metadata.sqlite3")
    assert db.put(query, {"kind": "film", "title": "The Great Race", "year": 1965,
                          "provider": "Apple", "provider_id": 123, "confidence": 0.99,
                          "match_basis": "exact_title_year_unique", "artwork": APPLE})
    calls, stopped = [], []
    recovered = pc.Art(JPEG, "image/jpeg")

    def resolve(q, provider, cancelled, **kwargs):
        calls.append((q, kwargs))
        if kwargs:
            if outcome == "cancelled":
                stopped.append(True)
            return recovered if outcome == "success" else None
        assert not cancelled()
        return recovered

    monkeypatch.setattr(art, "resolve", resolve)
    result = art.resolve_with_knowledge(query, None, lambda: bool(stopped), db)
    assert result == (None if outcome == "cancelled" else recovered)
    assert calls == [(query, {"known_url": CANON})] + ([(query, {})] if outcome == "missing" else [])
