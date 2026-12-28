"""Offline fixtures for exact Wikimedia film duration and provider fallback."""
import pytest

import catalogue_https as transport

from wikimedia_duration import film_duration


def claim(value):
    return {"rank": "normal", "mainsnak": {
        "snaktype": "value", "datavalue": {"value": value}}}


def entity(year=2016, minutes=(108,), kind="Q11424"):
    return {"labels": {"en": {"value": "Deadpool"}}, "claims": {
        "P31": [claim({"id": kind})],
        "P577": [claim({"time": f"+{year}-01-01T00:00:00Z", "precision": 9})],
        "P2047": [claim({"amount": str(m), "unit": "http://www.wikidata.org/entity/Q7727"})
                  for m in minutes]}}


def lookup(entities, *, cancelled=lambda: False):
    calls = []

    def fetch(url):
        calls.append(url)
        if "wbsearchentities" in url:
            return {"search": [{"id": qid, "label": "Deadpool"} for qid in entities]}
        assert "wbgetentities" in url
        return {"entities": entities}

    return film_duration("deadpool", 2016, fetch, cancelled), calls


def test_exact_title_year_and_units():
    seconds, calls = lookup({"Q1": entity(), "Q2": entity(2024), "Q3": entity(kind="Q5")})
    assert seconds == 6480
    assert len(calls) == 2
    assert all(url.startswith("https://www.wikidata.org/w/api.php?") for url in calls)


@pytest.mark.parametrize("entities", [
    {"Q1": entity(minutes=(108, 115))},
    {"Q1": entity(), "Q2": entity()},
    {"Q1": entity(minutes=(float("nan"),))},
    {"Q1": entity(minutes=())},
    {"Q1": entity(2024)},
    {"Q1": entity(kind="Q5")},
])
def test_reject_ambiguous_invalid_or_unmatched_runtime(entities):
    assert lookup(entities)[0] is None


def test_cancel_before_fetch():
    assert lookup({"Q1": entity()}, cancelled=lambda: True) == (None, [])


def test_primary_catalogue_wins_and_empty_catalogue_falls_back():
    from link_acquisition import _title_duration_result
    query = ("film", "deadpool", 2016, 0)
    calls = []

    def fallback(name, year, fetch, cancelled):
        calls.append((name, year))
        return 6480

    result = _title_duration_result(query, lambda _: {"results": []},
                                    lambda: False, film_fallback=fallback)
    assert result == 6480 and calls == [("deadpool", 2016)]
    row = {"kind": "feature-movie", "trackName": "Deadpool",
           "releaseDate": "2016-01-01", "trackTimeMillis": 6400000}
    assert _title_duration_result(query, lambda _: {"results": [row]},
                                  lambda: False, film_fallback=fallback) == 6400
    assert len(calls) == 1
    assert _title_duration_result(query, lambda _: {"results": [row, {
        **row, "trackTimeMillis": 6500000}]}, lambda: False, film_fallback=fallback) is None
    assert len(calls) == 1


def test_festival_and_commercial_release_years_resolve_same_film():
    from link_acquisition import _title_duration_result
    from playback_state import external_title_query

    title = "Marcel The Shell With Shoes On"
    film = entity(2021, minutes=(90,))
    film["labels"]["en"]["value"] = title
    film["claims"]["P577"].append(
        claim({"time": "+2022-06-24T00:00:00Z", "precision": 11}))
    # Offline provider fixtures model the observed catalogue year discrepancy.
    apple = {"kind": "feature-movie", "trackName": title,
             "releaseDate": "2022-06-24", "trackTimeMillis": 5400000}
    calls = []
    def fetch(url):
        calls.append(url)
        if "itunes.apple.com" in url:
            return {"results": [apple]}
        if "wbsearchentities" in url:
            return {"search": [{"id": "Q1", "label": title}]}
        assert "wbgetentities" in url
        return {"entities": {"Q1": film}}

    query = external_title_query({"title": title + " (2021)"})
    assert query == ("film", title.casefold(), 2021, 0)
    assert _title_duration_result(query, fetch, lambda: False,
                                  film_fallback=film_duration) == 5400
    assert len(calls) == 4  # default and GB storefronts, then two Wikidata requests
    assert film_duration(title, 2022, fetch, lambda: False) == 5400
    assert film_duration(title, 2023, fetch, lambda: False) is None


@pytest.mark.parametrize("apple", ["offline", "empty", "invalid"])
def test_bare_external_film_survives_independent_catalogue_failure(apple):
    from link_acquisition import _title_duration_result
    calls = []

    def fetch(url):
        calls.append(url)
        if "tvmaze.com" in url:
            raise TimeoutError("TV catalogue unavailable")
        if "itunes.apple.com" in url:
            if apple == "offline":
                raise OSError("film catalogue unavailable")
            return {"results": []} if apple == "empty" else None
        if "wbsearchentities" in url:
            return {"search": [{"id": "Q1", "label": "Deadpool"}]}
        assert "wbgetentities" in url
        return {"entities": {"Q1": entity()}}

    assert _title_duration_result(("programme", "deadpool", 0, 0), fetch,
                                  lambda: False, film_fallback=film_duration) == 6480
    assert len(calls) == 4


def test_bare_wikidata_does_not_guess_between_same_name_releases():
    entities = {"Q1": entity(), "Q2": entity(2024)}

    def fetch(url):
        if "wbsearchentities" in url:
            return {"search": [{"id": qid, "label": "Deadpool"} for qid in entities]}
        return {"entities": entities}

    assert film_duration("deadpool", None, fetch, lambda: False) is None
    del entities["Q2"]
    assert film_duration("deadpool", None, fetch, lambda: False) == 6480


def test_external_cast_bare_runtime_is_cached_without_mesh_membership(tmp_path, monkeypatch):
    from external_duration_observation import Observation
    from link_acquisition import CommandProvider
    from media_knowledge import MediaKnowledge
    import catalogue_https

    calls = []

    def fetch(url, cancelled, deadline):
        calls.append(url)
        if "tvmaze.com" in url:
            return []
        if "itunes.apple.com" in url:
            return {"results": []}
        if "wbsearchentities" in url:
            return {"search": [{"id": "Q1", "label": "Deadpool"}]}
        return {"entities": {"Q1": entity()}}

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(catalogue_https, "fetch_json", fetch)
    provider = CommandProvider(())
    monkeypatch.setattr(provider, "_read_only_verified", lambda *args: False)
    monkeypatch.setattr(provider, "_platform_supported", lambda: True)
    sample = {"title": "Deadpool", "stream_type": "LIVE", "current_time": 120}
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    observer = Observation(provider, lambda work: work(), knowledge=cache)
    result, _ = observer.observe(sample, "external-receiver", enabled=True, title_enabled=True)
    assert result.seconds == 6480 and len(calls) == 5
    observer = Observation(object(), lambda work: work(), knowledge=MediaKnowledge(cache.path))
    result, _ = observer.observe(sample, "external-receiver", enabled=False, title_enabled=False)
    assert result.seconds == 6480 and len(calls) == 5


def test_darling_exact_work_missing_runtime_is_not_a_conflicting_edition():
    from playback_state import external_title_query
    from link_acquisition import _title_duration_result

    query = external_title_query({"title": "Darling.1965.1080p.BluRay.x264.YIFY.mp4"})
    assert query == ("film", "darling", 1965, 0)
    movie = {"kind": "feature-movie", "trackName": "Darling",
             "releaseDate": "1965-01-01", "trackTimeMillis": 7680000}
    missing = {**movie, "trackTimeMillis": None}
    def fetch(rows):
        return lambda _: {"results": rows}
    assert _title_duration_result(query, fetch([missing, movie]), lambda: False) == 7680
    assert _title_duration_result(query, fetch([movie, {**movie, "trackTimeMillis": 7620000}]),
                                  lambda: False) is None
    assert _title_duration_result(("programme", "darling", 0, 0),
                                  lambda url: [] if "tvmaze.com" in url else {"results": [missing, movie]},
                                  lambda: False) is None


def test_exact_film_slow_storefronts_leave_two_independent_fallback_requests(monkeypatch):
    import catalogue_https
    import link_acquisition as acquisition

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(acquisition.CommandProvider, "_platform_supported", staticmethod(lambda: True))
    now = [100.0]
    monkeypatch.setattr(acquisition.time, "monotonic", lambda: now[0])
    film = entity(1965, minutes=(128,))
    film["labels"]["en"]["value"] = "Darling"
    calls = []

    def fetch(url, cancelled, deadline):
        assert not cancelled() and deadline > now[0]
        calls.append(url)
        if "itunes.apple.com" in url:
            assert deadline - now[0] <= 2
            now[0] = deadline
            raise TimeoutError("storefront exhausted")
        assert deadline - now[0] >= 4
        # Model two near-deadline responses, not an instantaneous mock.
        now[0] += 3.9
        if "wbsearchentities" in url:
            return {"search": [{"id": "Q1", "label": "Darling"}]}
        return {"entities": {"Q1": film}}

    monkeypatch.setattr(catalogue_https, "fetch_json", fetch)
    assert acquisition.catalogue_title_duration(("film", "darling", 1965, 0),
                                                lambda: False) == 7680
    assert len(calls) == 4 and now[0] < 112


def test_common_title_is_found_among_films_only_and_uses_preferred_runtime():
    """#8838: too many general matches no longer means no runtime."""
    film = entity(1975, minutes=(130,))
    film["claims"]["P2047"].append(
        claim({"amount": "124", "unit": "http://www.wikidata.org/entity/Q7727"}))
    film["claims"]["P2047"][-1]["rank"] = "preferred"
    film["labels"] = {"mul": {"value": "Deadpool"}}
    film["aliases"] = {}

    def fetch(url):
        transport.endpoint(url)
        if "wbsearchentities" in url:
            return {"search": [], "search-continue": 20}
        if "action=query" in url:
            return {"query": {"pages": {"1": {"title": "Q1", "index": 1, "entityterms": {
                "label": ["Deadpool"], "description": ["1975 film"]}}}}}
        return {"entities": {"Q1": film}}

    assert film_duration("deadpool", 1975, fetch, lambda: False) == 124 * 60
    assert film_duration("deadpool", None, fetch, lambda: False) is None
