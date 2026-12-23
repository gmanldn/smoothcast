"""A live peer's malformed search rows must not break house search (#5760)."""
import federated_search

ORIGINS = {"p": {"name": "Peer", "state": "stale", "last_synced_at": 1}}
GOOD = {"content_key": "k-good-1", "kind": "music", "title": "Good", "sort_title": "good"}


def _search(entries):
    svc = federated_search.FederatedSearch(
        lambda t, n: [], lambda t, n: [], lambda: ORIGINS,
        lambda origin, path, params: (200, {"entries": entries}))
    try:
        return svc.search("x")
    finally:
        svc.close()


def _titles(result):
    return [i["title"] for g in result["groups"] if g["type"] == "songs" for i in g["items"]]


def test_peer_rows_with_nested_values_are_dropped_not_fatal():
    bad = [{**GOOD, "content_key": "k-bad-1", "show": ["x"]},
           {**GOOD, "content_key": "k-bad-2", "artist": ["a"]},
           {**GOOD, "content_key": "k-bad-3", "album": {"a": 1}}]
    assert _titles(_search([*bad, GOOD])) == ["Good"]


def test_peer_row_without_sort_title_is_kept():
    row = {k: v for k, v in GOOD.items() if k != "sort_title"}
    assert _titles(_search([row])) == ["Good"]


def test_peer_row_missing_required_fields_is_dropped():
    assert _titles(_search([{"content_key": "k-bad-4"}, GOOD])) == ["Good"]
