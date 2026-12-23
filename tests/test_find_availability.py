import threading

from src.find_availability import find_availability, safe_https

HOSTS = ("bbc.co.uk", "netflix.com")
W = {"title": "Dune", "media_type": "film", "year": 2021}


def row(**kw):
    r = {"title": "Dune", "media_type": "film", "year": 2021, "country": "GB",
         "provider": "Netflix", "offer_type": "subscription",
         "link": "https://www.netflix.com/title/1", "link_type": "title"}
    r.update(kw)
    return r


def go(rows, work=W, **kw):
    p = rows if callable(rows) else (lambda q: rows)
    return find_availability(work, p, country="gb", allowed_hosts=HOSTS, **kw)


def test_basic_and_country_passed():
    seen = {}
    def p(q):
        seen.update(q)
        return [row()]
    a = go(p)
    assert a.status == "ok" and a.offers[0].provider == "Netflix"
    assert seen["country"] == "GB"


def test_remake_and_other_country_and_type_rejected():
    a = go([row(year=1984), row(country="US"), row(media_type="tv")])
    assert a.status == "none"


def test_season_episode_must_match():
    w = {**W, "media_type": "tv", "season": 1}
    assert go([row(media_type="tv", season=2)], w).status == "none"
    assert go([row(media_type="tv", season=1)], w).status == "ok"


def test_dedup_prefers_title_link_and_keeps_offer_types():
    a = go([row(link_type="search", link="https://netflix.com/search?q=dune"),
            row(), row(offer_type="rent", price="3.49")])
    assert len(a.offers) == 2
    assert a.offers[0].link_type == "title"
    assert a.offers[1].price == "3.49"


def test_unsafe_urls_rejected():
    for u in ("http://netflix.com/x", "https://evil.com/x", "javascript:alert(1)",
              "https://netflix.com.evil.com/", "https://u:p@netflix.com/"):
        assert not safe_https(u, HOSTS)
    assert go([row(link="http://netflix.com/x")]).status == "none"


def test_cap_and_error_and_timeout_and_unsupported():
    rows = [row(provider=f"P{i}") for i in range(10)]
    assert len(go(rows, max_rows=3).offers) == 3
    def boom(q):
        raise RuntimeError("x")
    assert go(boom).status == "error"
    def slow(q):
        threading.Event().wait(0.05)
        return []
    assert go(slow, timeout=0.01).status == "timeout"
    assert go([row()], supported_countries={"US"}).status == "unsupported_country"


def test_cancel_and_garbage():
    assert go([row()], cancelled=lambda: True).status == "cancelled"
    assert go(["junk", None, {}]).status == "none"
    assert go([row()], {"title": "", "media_type": "film"}).status == "none"
