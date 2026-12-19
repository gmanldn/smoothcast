"""IMDb cross-ID from Wikidata: exact identity, no IMDb network access."""
import pytest

from wikimedia_duration import film_imdb_id
from test_wikimedia_duration import claim, entity


def lookup(entities, year=2016, cancelled=lambda: False):
    calls = []
    def fetch(url):
        assert url.startswith("https://www.wikidata.org/w/api.php?")
        calls.append(url)
        if "wbsearchentities" in url:
            return {"search": [{"id": key, "label": "Deadpool"} for key in entities]}
        assert "wbgetentities" in url
        return {"entities": entities}
    return film_imdb_id("deadpool", year, fetch, cancelled), calls


def film(*ids, year=2016, minutes=(), kind="Q11424"):
    result = entity(year, minutes, kind)
    result["claims"]["P345"] = [claim(value) for value in ids]
    return result


def test_identity_is_independent_of_runtime_and_remake():
    result, calls = lookup({"Q1": film("tt1431045"),
                            "Q2": film("tt6263850", year=2024)})
    assert result == "tt1431045"
    assert len(calls) == 2
    assert lookup({"Q1": film("tt1431045", minutes=(108, 115))})[0] == "tt1431045"


@pytest.mark.parametrize("entities", [
    {"Q1": film()},
    {"Q1": film("tt1431045", "tt6263850")},
    {"Q1": film("tt1431045"), "Q2": film("tt1431045")},
    {"Q1": film("https://www.imdb.com/title/tt1431045/")},
    {"Q1": film("nm1431045")},
    {"Q1": film("tt123")},
    {"Q1": film("tt1431045", "bad")},
    {"Q1": film("tt1431045", year=2024)},
    {"Q1": film("tt1431045", kind="Q5")},
])
def test_ambiguous_or_unqualified_identity_refused(entities):
    assert lookup(entities)[0] is None


def test_deprecated_id_does_not_override_valid_claim():
    value = film("tt1431045", "tt6263850")
    value["claims"]["P345"][1]["rank"] = "deprecated"
    assert lookup({"Q1": value})[0] == "tt1431045"


def test_bare_and_cancelled_identity_do_no_io():
    assert lookup({"Q1": film("tt1431045")}, year=None) == (None, [])
    assert lookup({"Q1": film("tt1431045")}, cancelled=lambda: True) == (None, [])
