import json

from src.find_availability import find_availability
from src.find_availability_tmdb import MAX_BYTES, make_provider

W = {"title": "Dune", "media_type": "film", "year": 2021}
HOSTS = ("themoviedb.org",)
LINK = "https://www.themoviedb.org/movie/438631-dune/watch?locale=GB"
SEARCH = {"results": [{"id": 438631, "title": "Dune", "release_date": "2021-09-15"}]}
PROV = {"results": {"GB": {"link": LINK,
                           "flatrate": [{"provider_name": "Netflix"}],
                           "rent": [{"provider_name": "Apple TV"}],
                           "ads": [{"provider_name": "Tubi"}]}}}


class Fake:
    def __init__(self, search=SEARCH, prov=PROV, raises=False, raw=None):
        self.urls, self.search, self.prov, self.raises, self.raw = [], search, prov, raises, raw

    def __call__(self, url, timeout=None, max_bytes=None):
        self.urls.append((url, timeout, max_bytes))
        if self.raises:
            raise OSError("boom")
        if self.raw is not None:
            return self.raw
        return json.dumps(self.search if "/search/" in url else self.prov).encode()


def run(fake, key="K", work=W):
    return find_availability(work, make_provider(key, fake), country="gb", allowed_hosts=HOSTS)


def test_offers_mapped_and_https_tmdb_only():
    f = Fake()
    a = run(f)
    assert a.status == "ok"
    assert {(o.provider, o.offer_type) for o in a.offers} == {
        ("Netflix", "subscription"), ("Apple TV", "rent"), ("Tubi", "free")}
    assert all(u.startswith("https://api.themoviedb.org/3/") for u, _, _ in f.urls)
    assert all(t <= 4.0 and m == MAX_BYTES for _, t, m in f.urls)
    assert "year=2021" in f.urls[0][0] and "/movie/438631/watch/providers" in f.urls[1][0]


def test_no_key_never_calls():
    f = Fake()
    assert run(f, key="").status == "none" and run(f, key=None).status == "none"
    assert f.urls == []


def test_errors_and_bad_bodies_give_none():
    assert run(Fake(raises=True)).status == "none"
    assert run(Fake(raw=b"not json")).status == "none"
    assert run(Fake(raw=b"x" * (MAX_BYTES + 1))).status == "none"
    assert run(Fake(search={"results": []})).status == "none"
    assert run(Fake(prov={"results": {"US": PROV["results"]["GB"]}})).status == "none"


def test_title_mismatch_and_tv_params():
    assert run(Fake(search={"results": [{"id": 1, "title": "Other", "release_date": "2021"}]})).status == "none"
    f = Fake(search={"results": [{"id": 9, "name": "Dune", "first_air_date": "2021-01-01"}]})
    w = {"title": "Dune", "media_type": "tv", "year": 2021}
    assert run(f, work=w).status == "ok"
    assert "first_air_date_year=2021" in f.urls[0][0] and "/tv/9/watch/providers" in f.urls[1][0]


def test_music_unsupported_and_key_not_leaked_in_rows():
    f = Fake()
    assert make_provider("SECRET", f)({"title": "x", "media_type": "music", "country": "GB"}) == []
    rows = make_provider("SECRET", f)({**W, "country": "GB"})
    assert rows and "SECRET" not in json.dumps(rows)
