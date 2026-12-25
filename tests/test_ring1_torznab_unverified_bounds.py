"""#9796 one unverified search at a time, overruns noted, no stale enrolment keys."""
import threading

import pytest

import torznab_search
import torznab_settings


@pytest.fixture(autouse=True)
def clean():
    torznab_search._recent.clear()
    torznab_search._cooling.clear()
    yield
    torznab_search._recent.clear()
    torznab_search._cooling.clear()


class Endpoint:
    def __init__(self, fetch):
        self.fetch = fetch


def test_a_second_search_is_refused_while_one_is_in_flight():
    entered, release, calls = threading.Event(), threading.Event(), []

    def fetch(*_args):
        calls.append(1)
        entered.set()
        assert release.wait(5.0)
        raise OSError("done")

    endpoints = (Endpoint(fetch),)
    first = threading.Thread(target=torznab_search.search_unverified,
                             args=("alpha", endpoints, lambda: False, 100.0),
                             kwargs={"clock": lambda: 0.0}, daemon=True)
    first.start()
    try:
        assert entered.wait(5.0)
        second = []
        other = threading.Thread(target=lambda: second.append(torznab_search.search_unverified(
            "bravo", endpoints, lambda: False, 100.0, clock=lambda: 0.0)), daemon=True)
        other.start()
        other.join(2.0)
        assert second == [((), False)] and len(calls) == 1
    finally:
        release.set()
        first.join(5.0)


def test_an_endpoint_that_outruns_its_share_is_noted():
    now = [0.0]

    def fetch(*_args):
        now[0] += 10.0
        raise OSError("timed out")

    endpoint = Endpoint(fetch)
    for _ in range(torznab_search.OVERRUN_LIMIT):
        torznab_search.search_unverified("alpha", (endpoint,), lambda: False, now[0] + 8.0,
                                         clock=lambda: now[0])
    assert torznab_search._rested((endpoint,), now[0]) == ()


def test_answers_for_a_former_enrolment_are_dropped():
    old, new = Endpoint(None), Endpoint(None)
    torznab_search._recent[("alpha", (old,))] = (0.0, ())
    torznab_search.search_unverified("bravo", (new,), lambda: True, 100.0, clock=lambda: 0.0)
    assert not torznab_search._recent


def test_switching_unverified_results_off_forgets_held_keys():
    class Registry:
        def set_show_unverified(self, _enabled):
            pass

        def summary(self):
            return ()

        def show_unverified(self):
            return False

    torznab_search._recent[("alpha", ())] = (0.0, ())
    torznab_settings.set_unverified({"action": "unverified", "enabled": False}, Registry())
    assert not torznab_search._recent


@pytest.mark.parametrize("fault", [False, True])
def test_one_find_submit_counts_once_on_both_paths(monkeypatch, fault):
    """#9820: the verified and unverified searches of one submit are one query."""
    from torznab_transport import LocalEndpoint

    endpoint = LocalEndpoint("prowlarr", "1", 9696, "x" * 32)
    now = [0.0]

    def fetch(*_args):
        if not fault:
            now[0] += 10.0
        raise OSError("no answer")

    monkeypatch.setattr(LocalEndpoint, "fetch", fetch)

    class Registry:
        def active(self):
            return (endpoint,)

    class Catalogue:
        def search(self, *_args, **_kwargs):
            return [{"id": "a" * 40, "provider": "archive"}]

    def verified(query):
        torznab_search.search_enrolled_catalogues(
            query, Registry(), (endpoint,), Catalogue(), lambda: {"archive": True, "result_limit": 8},
            lambda: False, now[0] + 8.0, clock=lambda: now[0])

    def unverified(query):
        torznab_search.search_unverified(query, (endpoint,), lambda: False, now[0] + 8.0,
                                         clock=lambda: now[0])

    def entry():
        return torznab_search._cooling[endpoint]

    verified("Open film")
    if fault:
        now[0] += torznab_search.BACKOFF_SECONDS - 1   # still the same submit
        monkeypatch.setattr(torznab_search, "_rested", lambda endpoints, _now: endpoints)
    unverified(" open  FILM ")
    assert entry()[0 if fault else 2] == 1
    if not fault:
        assert torznab_search._rested((endpoint,), now[0]) == (endpoint,)
        unverified("open film")   # a second submit does count
        assert torznab_search._rested((endpoint,), now[0]) == ()


def test_different_queries_on_the_two_paths_both_count():
    endpoint = Endpoint(None)
    torznab_search._note_overrun(endpoint, 0.0, "alpha", "verified")
    torznab_search._note_overrun(endpoint, 1.0, "bravo", "unverified")
    assert torznab_search._rested((endpoint,), 1.0) == ()
