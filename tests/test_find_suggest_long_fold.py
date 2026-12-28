"""A film-only fill-in the catalogue would refuse is skipped, never an error (#9338)."""
import find_suggest

QUERY = "\ufb03" * 80  # one title word that case-folds to 240 characters


def test_film_words_over_the_catalogue_limit_name_no_film_urls():
    assert find_suggest.wikidata_url(QUERY) is not None
    assert find_suggest.film_prefix_urls(QUERY) == ()


def test_search_keeps_the_main_rows_instead_of_raising():
    lookups = find_suggest.Lookups(sleep=lambda _seconds: None)
    url = find_suggest.wikidata_url(QUERY)
    assert lookups.search("session", url, lambda _cancelled: lambda _url: {"search": []}, QUERY) == []
