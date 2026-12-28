"""Independent language responses for title and actor film discovery."""
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

import pytest

import find_film_wikidata as film


def page(qid, label=None, description=None, index=1):
    return {"title": qid, "index": index, "entityterms": {
        key: [value] for key, value in (("label", label), ("description", description))
        if value is not None}}


def reply(pages):
    return {"query": {"pages": pages}}


@pytest.mark.parametrize("english", [None, {"batchcomplete": ""}, {"query": {"pages": []}}])
def test_title_search_retains_successful_all_language_observation(english):
    def fetch(url):
        language = parse_qs(urlsplit(url).query)["wbetlanguage"][0]
        return english if language == "en" else reply({"12": page("Q12", "Blades of Glory", "2007 film")})

    rows = film.find_films("Blades of Glory", fetch, lambda: False)
    assert [(row["title"], row["year"]) for row in rows] == [("Blades of Glory", 2007)]


def test_merge_retains_union_and_complementary_terms_without_mutation():
    primary = {"1": page("Q1", description="2007 film"),
               "2": page("Q2", "English title", "2008 film", 2)}
    shared = {"1": page("Q1", "Blades of Glory"),
              "2": page("Q2", "Fallback title", "2009 film"),
              "3": page("Q3", "Third title", "2010 film", 3)}
    before = deepcopy((primary, shared))
    rows = film._rows(film._merge_pages(primary, shared), [])
    assert [(row["title"], row["year"]) for row in rows] == [
        ("Blades of Glory", 2007), ("English title", 2008), ("Third title", 2010)]
    assert (primary, shared) == before


def test_conflicting_identity_cannot_supply_missing_title():
    first = {"1": page("Q1", description="2007 film")}
    second = {"1": page("Q2", "Wrong film", "2008 film")}
    assert film._rows(film._merge_pages(first, second), []) == []


@pytest.mark.parametrize("bad", [None, 123, "Jaws", {}, [False]])
def test_malformed_terms_do_not_create_a_film(bad):
    rows = film._rows({"1": {"entityterms": {"label": bad, "description": ["1975 film"]}}}, [])
    assert rows == []


def test_cast_search_retains_all_language_only_films():
    def fetch(url):
        params = parse_qs(urlsplit(url).query)
        if params["gsrsearch"][0].endswith("P31=Q5"):
            return reply({"1": page("Q123", "Will Ferrell", "American actor")})
        assert params["gsrsearch"] == ["haswbstatement:P31=Q11424 haswbstatement:P161=Q123"]
        return reply({"2": page("Q2", "Elf", "2003 film")}) if params["wbetlanguage"] == ["mul"] else None

    rows = film._cast_films(["will", "ferel"], fetch, lambda: False)
    assert [(r["title"], r["year"], r["matched_person"]) for r in rows] == [
        ("Elf", 2003, "Will Ferrell")]
