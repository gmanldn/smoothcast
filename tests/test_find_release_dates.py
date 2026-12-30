"""#10295: a film due later this year is marked not released yet and listed last. Fakes and a fixed date only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import catalogue_https
import find_classify
import find_film_tmdb
import find_film_wikidata
import find_lookup
import portal_external_art
import portal_find_watch
import task_runtime
import wikimedia_duration

TODAY = "2026-12-24"


def _claims(*dates):
    """Release dates as Wikidata sends them: ("+2026-12-31", 11) is a day, precision 9 a bare year."""
    return {"P577": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": {
        "time": f"+{date}T00:00:00Z", "precision": precision}}}} for date, precision in dates]}


@pytest.fixture(autouse=True)
def fixed_date(monkeypatch):
    monkeypatch.setattr(wikimedia_duration, "_today", lambda: TODAY)
    monkeypatch.setattr(find_film_tmdb.time, "strftime", lambda *_a: TODAY)


@pytest.fixture
def runtime(monkeypatch):
    found = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: found)
    yield found
    found.shutdown(0.5)


@pytest.mark.parametrize("dates,due", [
    ([("2026-12-31", 11)], True),
    ([("2026-12-24", 11)], False),                          # out today
    ([("2026-12-31", 11), ("2026-09-04", 11)], False),      # already shown at a festival
    ([("2026-12-31", 11), ("2026-00-00", 9)], False),       # a bare year cannot tell
    ([("2026-12-00", 10)], False), ([("2027-01-00", 10)], True), ([("2027-00-00", 9)], True),
    ([], False)])
def test_only_dates_that_are_all_still_to_come_mean_unreleased(dates, due):
    assert wikimedia_duration.film_due(_claims(*dates), TODAY) is due


def _server(monkeypatch, answer):
    asked = []

    def fetcher(_provider, _cancelled, _deadline):
        def fetch(url):
            catalogue_https.endpoint(url)  # the real route guard must accept the request
            asked.append(url)
            return answer()
        return fetch
    monkeypatch.setattr(portal_external_art, "_fetcher", fetcher)
    monkeypatch.setattr(portal_find_watch, "available", lambda server: False)
    provider = SimpleNamespace(_read_only_verified=lambda *_a: True, search_curl="curl")
    return SimpleNamespace(link_readiness_provider=provider, title_lookup_enabled=lambda: True), asked


def _page(index, qid, title, year):
    return {"title": qid, "index": index, "entityterms": {"label": [title], "description": [f"{year} film"]}}


def _works():
    pages = {str(n): _page(n, *row) for n, row in enumerate((
        ("Q1", "Metropolis Later", 2026), ("Q2", "Metropolis Now", 2026), ("Q3", "Metropolis", 1927)), 1)}
    return find_classify.matching_works(
        "metropolis", find_film_wikidata._rows(pages, ["metropolis"]), this_year=2026)


def test_a_film_due_later_this_year_is_marked_and_listed_last(monkeypatch, runtime):
    server, asked = _server(monkeypatch, lambda: {"entities": {
        "Q1": {"claims": _claims(("2026-12-31", 11))}, "Q2": {"claims": _claims(("2026-05-01", 11))}}})
    works = _works()
    assert not any(work.get("unreleased") for work in works)
    show = {"kind": "show", "title": "Metropolis", "year": 2026}
    for _ in range(2):  # the early and the final answer agree, and share one request
        found = portal_find_watch.enrich_works(server, "me", [*works, show])
        assert [(w["title"], w.get("unreleased", False)) for w in found] == [
            ("Metropolis", False), ("Metropolis Now", False), ("Metropolis Later", True), ("Metropolis", False)]
    assert len(asked) == 1 and "Q3" not in asked[0]


@pytest.mark.parametrize("reply", [None, {}, {"entities": {}}, {"entities": {"Q1": {"claims": {}}}}, OSError("down")])
def test_without_a_date_the_results_stay_as_they_are(monkeypatch, runtime, reply):
    def answer():
        if isinstance(reply, Exception):
            raise reply
        return reply
    server, asked = _server(monkeypatch, answer)
    works = _works()
    assert portal_find_watch.enrich_works(server, "me", works) == works
    assert portal_find_watch.enrich_works(server, "me", works) == works
    assert len(asked) == 1  # a fault is not asked again at once


def test_with_title_lookups_off_nothing_is_asked(monkeypatch, runtime):
    server, asked = _server(monkeypatch, dict)
    server.title_lookup_enabled = lambda: False
    works = _works()
    assert portal_find_watch.enrich_works(server, "me", works) == works and asked == []


def test_a_year_only_row_learns_from_a_dated_copy_of_the_same_film():
    vague = {"kind": "film", "title": "Dune", "year": 2026, "provider": "Wikidata"}
    store = {**vague, "provider": "Apple", "provider_id": 7}
    dated = {**vague, "provider": "TMDB"}
    for row, flag, expected in ((vague, True, True), (vague, None, False), (store, True, False)):
        copy = {**dated, "unreleased": True} if flag else dated
        rows, _ = find_lookup._merge_film_observations(([row], "searched"), ([copy], "searched"), prefer_exact=False)
        assert [r.get("unreleased", False) for r in rows] == [expected]


@pytest.mark.parametrize("released,due", [("2026-12-31", True), ("2026-12-24", False), ("2026-05-01", False)])
def test_the_tmdb_details_answer_also_carries_its_date(released, due):
    found = find_film_tmdb._match({"results": [{"title": "Dune", "release_date": released}]}, "Dune", 2026)
    assert found.get("unreleased", False) is due
