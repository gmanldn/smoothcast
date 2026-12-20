"""Cache-backed Find lookup (#8070). Offline: the cache is a fake."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import link_acquisition as la
from find_classify import classify
from find_lookup import cache_lookup


class FakeCache:
    def __init__(self, path, records=(), boom=None):
        self.path, self.records, self.boom = path, list(records), boom

    def search(self, text, *, limit=20):
        if self.boom:
            raise self.boom
        return self.records[:limit]


def lookup_for(records=(), boom=None, path="/x"):
    return cache_lookup(lambda: path, factory=lambda p: FakeCache(p, records, boom))


SHOW = [{"kind": "series", "title": "Black Books", "year": 2000}]


def test_hit_classifies_show():
    assert classify("Black Books", lookup_for(SHOW))["kind"] == "show"


def test_miss_unknown():
    assert classify("Black Books", lookup_for([]))["kind"] == "unknown"


def test_no_cache_path_unknown():
    assert classify("Black Books", lookup_for(SHOW, path=None))["kind"] == "unknown"


def test_bad_cache_never_raises():
    for exc in (RuntimeError("x"), OSError("y"), KeyError("z")):
        assert lookup_for(SHOW, boom=exc)("Black Books") == []
        assert classify("Black Books", lookup_for(SHOW, boom=exc))["kind"] == "unknown"
    assert cache_lookup(lambda: 1 / 0)("Black Books") == []


def test_override_wins():
    assert classify("Black Books", lookup_for(SHOW), "film")["kind"] == "film"


def test_magnet_response_carries_classification():
    payload = la.magnet_search_response([], "Black Books", None, lookup_for(SHOW))
    assert payload["classification"]["kind"] == "show"


def test_live_metadata_fallback_only_on_exact_cache_miss():
    from find_lookup import with_live_fallback
    calls = []

    def live(name, stopped, deadline):
        assert not stopped()
        calls.append(name)
        return [{"kind": "film", "title": name}]

    lookup = with_live_fallback(lookup_for([{"kind": "film", "title": "Other"}]),
                                live, lambda: False)
    assert classify("Example Film", lookup)["kind"] == "film"
    assert calls == ["Example Film"]
    cached = with_live_fallback(lookup_for(SHOW), live, lambda: False)
    assert classify("Black Books", cached)["kind"] == "show"
    assert calls == ["Example Film"]


def test_live_identity_preserves_ambiguity_override_and_cancellation():
    from find_lookup import with_live_fallback
    calls = []

    def live(name, stopped, deadline):
        calls.append(name)
        return [{"kind": "film", "title": name}, {"kind": "series", "title": name}]

    lookup = with_live_fallback(None, live, lambda: False)
    assert classify("Example", lookup)["kind"] == "unknown"
    assert classify("Example", lookup, "book")["kind"] == "book"
    assert calls == ["Example"]
    assert with_live_fallback(None, live, lambda: True)("Example") == []
    assert calls == ["Example"]
    assert classify("Example", lookup_for([{"kind": "book", "title": "Example"}]))["kind"] == "book"


def test_broad_lookup_does_not_let_one_exact_cache_hit_hide_other_kinds():
    from find_lookup import with_live_fallback

    calls = []
    def live(name, stopped, deadline):
        calls.append(name)
        return [{"kind": "film", "title": name + " Finale"}]

    lookup = with_live_fallback(lookup_for(SHOW), live, lambda: False, broad=True)
    found = lookup("Black Books")
    assert calls == ["Black Books"]
    assert [row["kind"] for row in found] == ["film", "series"]


def test_broad_lookup_keeps_cached_metadata_if_live_lookup_fails():
    from find_lookup import with_live_fallback

    def live(*args):
        raise OSError("fixture outage")

    lookup = with_live_fallback(lookup_for(SHOW), live, lambda: False, broad=True)
    assert lookup("Black Books")[0]["title"] == "Black Books"
    assert with_live_fallback(lookup_for(SHOW), live, lambda: True, broad=True)("Black Books") == []
