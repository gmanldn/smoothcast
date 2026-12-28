"""Pure, deterministic fast-gate film lookup regressions (#7896)."""
from __future__ import annotations

import catalogue_https
import external_identify


FILMS = {"results": [{"kind": "feature-movie", "trackName": "Field of Dreams",
                      "releaseDate": "1989-05-05", "trackId": 1}]}


def catalogue(url):
    catalogue_https.endpoint(url)
    return FILMS if url.startswith("https://itunes.apple.com/search?") else []


def test_bare_title_retries_gb_when_default_storefront_has_no_exact_match():
    calls = []

    def regional(url):
        catalogue_https.endpoint(url)
        calls.append(url)
        if "api.tvmaze.com" in url:
            return []
        if "country=GB" in url:
            return {"results": [
                {"kind": "feature-movie", "trackName": "Heaven Can Wait",
                 "trackId": 101, "releaseDate": "1978-06-28", "trackTimeMillis": 6060000},
                {"kind": "feature-movie", "trackName": "Heaven Can Wait",
                 "trackId": 102, "releaseDate": "1943-08-11", "trackTimeMillis": 6720000},
            ]}
        return {"results": []}

    found = external_identify.candidates("heaven can wait", regional)
    assert {row["year"] for row in found} == {1943, 1978}
    assert len(calls) == 3
    assert external_identify.candidates("Heaven Can Wait 1943", regional)[0]["year"] == 1943


def test_default_storefront_exact_match_avoids_unnecessary_retry():
    calls = []

    def observed(url):
        calls.append(url)
        return catalogue(url)

    assert external_identify.candidates("Field of Dreams", observed)[0]["year"] == 1989
    assert not any("country=GB" in url for url in calls)
