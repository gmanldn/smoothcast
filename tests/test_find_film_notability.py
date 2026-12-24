"""#9016: the film people most likely mean is listed first. Fixtures only."""
from urllib.parse import parse_qsl, urlsplit

import catalogue_https
import external_identify
import find_classify

# Trimmed from Wikidata's reply for "metropolis", in its own order.
PAGES = (
    ("Q151599", "Metropolis", "1927 German science fiction film directed by Fritz Lang", "68"),
    ("Q76367460", "Metropolis", "1984 version of the Fritz Lang film by Giorgio Moroder", "0"),
    ("Q3794145", "The Giant of Metropolis", "1961 film by Umberto Scarpelli", "5"),
    ("Q632362", "Berlin: Symphony of a Metropolis", "1927 film by Walter Ruttmann", "21"),
    ("Q136294364", "Odoru Daisōsasen N.E.W. : Metropolis wo Kakenukero!", "2026 film", "1"),
)


def _fetch(url):
    catalogue_https.endpoint(url)  # the real route guard must accept the request
    if url.startswith("https://itunes.apple.com/"):
        return {"resultCount": 0, "results": []}
    assert dict(parse_qsl(urlsplit(url).query))["ppprop"] == "wb-sitelinks"
    return {"batchcomplete": "", "query": {"pages": {
        qid: {"title": qid, "index": index, "pageprops": {"wb-sitelinks": links},
              "entityterms": {"label": [title], "description": [description]}}
        for index, (qid, title, description, links) in enumerate(PAGES, 1)}}}


def test_search_lists_the_well_known_film_first_and_publishes_no_counts():
    rows = external_identify.find_title_candidates("metropolis", "film", _fetch)
    works = find_classify.matching_works("metropolis", rows, this_year=2026)
    assert [(w["title"].split()[0], w["year"]) for w in works] == [
        ("Metropolis", 1927), ("Metropolis", 1984), ("Berlin:", 1927),
        ("The", 1961), ("Odoru", 2026)]
    assert all("sitelinks" not in work for work in works)


def _film(title, year, links=None):
    row = {"kind": "film", "title": title, "year": year}
    return row if links is None else {**row, "sitelinks": links}


def test_a_later_year_comes_after_released_works_however_well_known():
    rows = [_film("Dune", 2027, 90), _film("Dune", 1984, 3)]
    works = find_classify.matching_works("dune", rows, this_year=2026)
    assert [w["year"] for w in works] == [1984, 2027]
    assert [w.get("unreleased", False) for w in works] == [False, True]


def test_unreleased_goes_after_even_a_weaker_match():
    rows = [_film("Dune", 2027, 90), _film("Dune: Part Two", 2024)]
    works = find_classify.matching_works("dune", rows, this_year=2026)
    assert [w["year"] for w in works] == [2024, 2027]


def test_a_store_release_date_still_to_come_marks_the_film_unreleased():
    def fetch(url):
        return {"results": [
            {"kind": "feature-movie", "trackName": "Dune", "trackId": number, "releaseDate": date}
            for number, date in ((1, "2049-01-01T08:00:00Z"), (2, "1984-12-14T08:00:00Z"))]}

    works = find_classify.matching_works(
        "dune", external_identify.find_title_candidates("dune", "film", fetch), this_year=2049)
    assert [(w["year"], w.get("unreleased", False)) for w in works] == [(1984, False), (2049, True)]


def test_rows_without_a_count_keep_the_newest_first_order():
    rows = [_film("Jaws", 1975), _film("Jaws", 1990), _film("Jaws", 1980)]
    works = find_classify.matching_works("jaws", rows, this_year=2026)
    assert [w["year"] for w in works] == [1990, 1980, 1975]


def test_an_exact_title_still_beats_a_better_known_partial_one():
    rows = [_film("The Giant of Metropolis", 1961, 50), _film("Metropolis", 1984, 0)]
    works = find_classify.matching_works("metropolis", rows, this_year=2026)
    assert [w["year"] for w in works] == [1984, 1961]
