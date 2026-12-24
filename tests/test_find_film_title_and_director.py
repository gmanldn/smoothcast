"""A title plus its director finds the film; unrelated extra words do not."""
import pytest

import find_film_wikidata


def _page(title, description, index=1):
    return {"index": index, "entityterms": {"label": [title], "description": [description]}}


def _titles(query, *pages):
    wanted = find_film_wikidata._words(query)
    return [row["title"] for row in
            find_film_wikidata._rows({str(n): page for n, page in enumerate(pages)}, wanted)]


@pytest.mark.parametrize("query", ["dogma kevin smith", "kevin smith dogma", "dogma smith", "dogma 1999"])
def test_one_word_title_with_words_from_its_description(query):
    assert _titles(query, _page("Dogma", "1999 film by Kevin Smith")) == ["Dogma"]


@pytest.mark.parametrize("query", ["dogma michael mann", "dogma kevin jones", "kevin smith"])
def test_words_that_neither_title_nor_description_hold_do_not_match(query):
    assert _titles(query, _page("Dogma", "1999 film by Kevin Smith")) == []


def test_a_longer_title_must_be_typed_whole_before_the_director():
    page = _page("The Godfather Part II", "1974 film by Francis Ford Coppola")
    assert _titles("godfather coppola", page) == []
    assert _titles("heat michael mann", _page("Heat", "1995 film directed by Michael Mann")) == ["Heat"]


def test_the_whole_lookup_returns_the_film():
    reply = {"query": {"pages": {"1": _page("Dogma", "1999 film by Kevin Smith")}}}
    rows = find_film_wikidata.find_films("dogma kevin smith", lambda url: reply, lambda: False)
    assert [(row["title"], row["year"]) for row in rows] == [("Dogma", 1999)]
