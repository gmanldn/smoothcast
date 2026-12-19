"""Regression for exact external film identity and independent enrichment (#5027)."""
from urllib.parse import parse_qs, urlsplit

import pytest

import catalogue_https
import link_acquisition as acquisition
import portal_catalogue_art as art
from playback_state import external_display_duration, external_title_query, ExternalDuration, external_title_identity
from headless_external import capabilities

APPLE = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
CANON = APPLE.replace("100x100bb", "600x600bb")
JPEG = b"\xff\xd8\xffimage\xff\xd9"
SAMPLE = {"title": "Darling.1965.1080p.BluRay.x264.YIFY.mp4",
          "display_name": "Default Media Receiver", "stream_type": "BUFFERED",
          "player_state": "PLAYING", "current_time": 2870}
QUERY = ("film", "darling", 1965, 0)


def row(**changes):
    return {**{"kind": "feature-movie", "trackName": "Darling",
               "releaseDate": "1965-09-16", "trackTimeMillis": 7680000,
               "artworkUrl100": APPLE}, **changes}


@pytest.mark.parametrize("title, name, year", [
    (SAMPLE["title"], "darling", 1965),
    ("Darling (1965) [1080p]", "darling", 1965),
    ("Almost.Famous.2000.1080p.BluRay.mkv", "almost famous", 2000),
    ("Around.The.World.In.80.Days.1956.1080p.mp4", "around the world in 80 days", 1956),
])
def test_identity_first(title, name, year):
    assert external_title_query({**SAMPLE, "title": title}) == ("film", name, year, 0)


@pytest.mark.parametrize("failure", ["empty", "wrong-year", "missing-fields", "timeout", "http"])
def test_exact_film_independent_enrichment_recovers_from_storefront_failure(failure, tmp_path, monkeypatch):
    from portal_cover_cache import PreparedCoverCache

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    calls = []
    def fetch(url):
        catalogue_https.endpoint(url)
        country = parse_qs(urlsplit(url).query).get("country")
        calls.append(country)
        if country == ["GB"]:
            return {"results": [row()]}
        if failure == "timeout":
            raise TimeoutError("fixture timeout")
        if failure == "http":
            raise acquisition.LinkError(502, "fixture unavailable")
        rows = {"empty": [], "wrong-year": [row(releaseDate="2007-01-01")],
                "missing-fields": [row(trackTimeMillis=None, artworkUrl100=None)]}
        return {"results": rows[failure]}
    query = external_title_query(SAMPLE)
    seconds = acquisition._title_duration_result(query, fetch, lambda: False)
    assert seconds == 7680
    result = ExternalDuration(external_title_identity(SAMPLE), 1, seconds)
    assert external_display_duration(SAMPLE, result, generation=1) == (7680, "provider")
    assert not capabilities(SAMPLE, "provider")[1]
    assert external_display_duration({**SAMPLE, "duration": 7620}, result, generation=1) == (7620, "receiver")
    assert external_display_duration(SAMPLE, result, generation=2)[1] != "provider"
    cover = art.resolve(query, None, lambda: False, cache=PreparedCoverCache(tmp_path),
                        fetch=fetch, fetch_image=lambda url: JPEG if url == CANON else None)
    assert cover is not None and cover.data == JPEG
    assert calls == [None, ["GB"], None, ["GB"]]


def test_positive_conflicts_never_trigger_storefront_retry():
    calls = []
    def fetch(url):
        calls.append(url)
        return {"results": [row(), row(trackTimeMillis=7620000,
                                       artworkUrl100=APPLE.replace("film.jpg", "other.jpg"))]}
    assert acquisition._title_duration_result(QUERY, fetch, lambda: False) is None
    assert art.catalogue_url(QUERY, fetch, lambda: False) is None
    assert len(calls) == 2


def test_missing_image_is_not_conflicting_positive_artwork():
    assert art.catalogue_url(QUERY, lambda _: {"results": [row(), row(artworkUrl100=None)]},
                             lambda: False) == CANON


def test_cancelled_lookup_cannot_retry_or_publish():
    for resolve in (acquisition._title_duration_result, art.catalogue_url):
        calls = []
        def fetch(url):
            calls.append(url)
            return {"results": []}
        assert resolve(QUERY, fetch, lambda: bool(calls)) is None
        assert len(calls) == 1


@pytest.mark.parametrize("country", ["US", "DE", "GB&country=GB", "https://private.example"])
def test_storefront_endpoint_rejects_arbitrary_parameters(country):
    url = "https://itunes.apple.com/search?term=darling&media=movie&entity=movie&limit=50&country=" + country
    with pytest.raises(ValueError):
        catalogue_https.endpoint(url)
