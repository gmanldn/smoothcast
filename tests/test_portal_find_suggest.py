"""The library half of ``/api/find/suggest`` takes any iterator of stream events (#8938)."""
from types import SimpleNamespace

import pytest

import portal_find_suggest

PAGE = {"groups": [{"type": "films", "items": [{"title": "Sherlock Holmes"}]}]}


def _events():
    yield "results", PAGE
    yield "done", {}


@pytest.mark.parametrize("stream", [
    lambda text, limit: iter([("results", PAGE), ("done", {})]),
    lambda text, limit: _events(),
], ids=["plain-iterator", "generator"])
def test_first_library_page_is_returned(stream):
    assert portal_find_suggest._library(SimpleNamespace(library_search_stream=stream), "sher") == PAGE


def test_generator_is_closed_before_any_peer_answer_is_awaited():
    events = _events()
    server = SimpleNamespace(library_search_stream=lambda text, limit: events)
    portal_find_suggest._library(server, "sher")
    assert next(events, "closed") == "closed"
