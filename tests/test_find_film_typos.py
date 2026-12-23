"""#8830: a misspelled film title still finds the film."""
from urllib.parse import parse_qsl, urlsplit

import pytest

import catalogue_https
import find_film_wikidata


def _search(replies, seen):
    """Exact searches find nothing; only the near-spelling search answers."""
    def fetch(url):
        catalogue_https.endpoint(url)  # near-spelling requests stay on the approved route
        search = dict(parse_qsl(urlsplit(url).query))["gsrsearch"]
        if "haswbstatement:P31=Q5" in search or "haswbstatement:P161=" in search:
            return {"batchcomplete": ""}
        text = search.split(" haswbstatement")[0]
        seen.append(text)
        if "~" not in text:
            return {"batchcomplete": ""}
        return {"query": {"pages": {str(index): {"index": index, "entityterms": {
            "label": [title], "description": [f"{year} film"]}}
            for index, (title, year) in enumerate(replies, 1)}}}
    return fetch


@pytest.mark.parametrize("typed,title", [
    ("robin hod prince of theives", "Robin Hood: Prince of Thieves"),
    ("jurasic park", "Jurassic Park"),
    ("the shawshank redemtion", "The Shawshank Redemption"),
])
def test_misspelled_title_names_that_film_alone(typed, title):
    seen = []
    replies = [(title, 1991), ("The Lost World: Jurassic Park", 1997), ("The Prince of Thieves", 1948)]
    found = find_film_wikidata.find_films(typed, _search(replies, seen), lambda: False)
    assert [row["title"] for row in found] == [title]
    # The words as typed are tried first; near spellings only when they find nothing.
    assert "~" not in seen[0] and any("~" in text for text in seen)


def test_unrelated_films_are_not_offered_for_a_misspelling():
    fetch = _search([("Toy Story", 1995)], [])
    assert find_film_wikidata.find_films("jurasic park", fetch, lambda: False) == []


def test_correct_spelling_never_asks_for_near_spellings():
    seen = []

    def fetch(url):
        seen.append(url)
        return {"query": {"pages": {"1": {"index": 1, "entityterms": {
            "label": ["Jaws"], "description": ["1975 film by Steven Spielberg"]}}}}}

    assert find_film_wikidata.find_films("jaws", fetch, lambda: False)[0]["year"] == 1975
    # One round: the two title languages together, never near spellings.
    assert len(seen) == 2 and not any("%7E" in url for url in seen)
