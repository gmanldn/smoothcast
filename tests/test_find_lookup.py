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
