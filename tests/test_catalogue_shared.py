import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import catalogue_https as transport

URL = "https://itunes.apple.com/search?term=Film&media=movie&entity=movie&limit=50"


def test_shared_response_is_independent_and_route_specific():
    shared = transport._SharedCatalogue()
    calls = []
    def fetch(url, cancelled, deadline):
        calls.append(url)
        return {"results": [{"trackTimeMillis": 60000, "artworkUrl100": "fixture"}]}
    def get(url=URL, cancel=lambda: False):
        return shared.get(url, cancel, time.monotonic() + 2, fetch)
    first = get()
    first["results"][0]["trackTimeMillis"] = 0
    assert get()["results"][0]["trackTimeMillis"] == 60000
    assert len(calls) == 1
    get(URL + "&country=GB")
    assert len(calls) == 2
    with pytest.raises(TimeoutError):
        get(cancel=lambda: True)
    assert len(calls) == 2


def test_parallel_consumers_share_one_fetch():
    shared = transport._SharedCatalogue()
    started, release = threading.Event(), threading.Event()
    calls = []
    def fetch(url, cancelled, deadline):
        calls.append(url)
        started.set()
        assert release.wait(2)
        return {"results": [1]}
    def get():
        return shared.get(URL, lambda: False, time.monotonic() + 3, fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(get)
        assert started.wait(1)
        second = pool.submit(get)
        release.set()
        assert first.result(timeout=3) == second.result(timeout=3) == {"results": [1]}
    assert calls == [URL]


def test_failed_leader_never_poisons_next_lookup():
    shared = transport._SharedCatalogue()
    calls = []
    def fetch(url, cancelled, deadline):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("offline")
        return {"results": [1]}
    def get():
        return shared.get(URL, lambda: False, time.monotonic() + 2, fetch)
    with pytest.raises(OSError):
        get()
    assert get() == {"results": [1]}
    assert get() == {"results": [1]}
    assert len(calls) == 2


def test_waiter_deadline_does_not_cancel_leader():
    shared = transport._SharedCatalogue()
    started, release = threading.Event(), threading.Event()
    def fetch(url, cancelled, deadline):
        started.set()
        assert release.wait(2)
        return [1]
    with ThreadPoolExecutor(max_workers=1) as pool:
        leader = pool.submit(shared.get, URL, lambda: False, time.monotonic() + 3, fetch)
        try:
            assert started.wait(1)
            with pytest.raises(TimeoutError):
                shared.get(URL, lambda: False, time.monotonic() + 0.05, fetch)
        finally:
            release.set()
        assert leader.result(timeout=3) == [1]


def test_cache_bounded_and_expiring(monkeypatch):
    shared = transport._SharedCatalogue()
    now = [100.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    calls = []
    def fetch(url, cancelled, deadline):
        calls.append(url)
        return {"results": []}
    def get(url):
        return shared.get(URL.replace("term=Film", "term=Film" + url),
                          lambda: False, now[0] + 2, fetch)
    for i in range(17):
        get(str(i))
    assert len(shared._cache) == 16
    get("0")
    assert len(calls) == 18
    now[0] += 15
    get("0")
    assert len(calls) == 19


@pytest.mark.parametrize("url,bad,good", [
    (URL, {"errorMessage": "temporarily unavailable"}, {"results": []}),
    (URL, {}, {"results": []}),
    (URL, [], {"results": []}),
    (URL, {"results": {}}, {"results": []}),
    ("https://api.tvmaze.com/search/shows?q=Film", {"error": "busy"}, []),
    ("https://api.tvmaze.com/search/shows?q=Film", {}, []),
    ("https://api.tvmaze.com/shows/10/episodebynumber?season=1&number=1", {}, {"id": 123}),
    ("https://www.wikidata.org/w/api.php?action=wbsearchentities", {"error": {}}, {"search": []}),
    ("https://www.wikidata.org/w/api.php?action=wbsearchentities", {"search": {}}, {"search": []}),
    ("https://www.wikidata.org/w/api.php?action=wbgetentities", {"entities": []}, {"entities": {}}),
    ("https://www.wikidata.org/w/api.php?action=query", {"query": {}}, {"batchcomplete": ""}),
    ("https://www.wikidata.org/w/api.php?action=query", {"batchcomplete": "", "continue": {}},
     {"query": {"pages": {}}}),
    ("https://commons.wikimedia.org/w/api.php?action=query", {"error": {}}, {"query": {"pages": {}}}),
])
def test_failed_envelope_is_not_replayed_but_valid_empty_result_is(url, bad, good):
    shared = transport._SharedCatalogue()
    calls = []

    def fetch(url, cancelled, deadline):
        calls.append(url)
        return bad if len(calls) == 1 else good

    def get():
        return shared.get(url, lambda: False, time.monotonic() + 2, fetch)

    assert get() == bad
    assert not shared._cache
    assert get() == good
    assert get() == good
    assert len(calls) == 2


def test_optional_serialisation_failure_does_not_discard_live_result(monkeypatch):
    shared = transport._SharedCatalogue()
    response = {"results": []}

    def fail(*args, **kwargs):
        raise RecursionError("simulated encoder depth limit")

    monkeypatch.setattr(transport.json, "dumps", fail)
    assert shared.get(URL, lambda: False, time.monotonic() + 2,
                      lambda *args: response) is response
    assert not shared._cache and not shared._active
