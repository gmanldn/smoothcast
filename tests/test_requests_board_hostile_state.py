"""A hand-edited or corrupted requests file degrades per row and never crashes the board (#4409)."""
import json

import requests_board

HUGE = 10 ** 400
GOOD = {"id": "g1", "text": "Alien", "key": "alien", "kind": "film", "owner": "ann",
        "guest": False, "voters": ["ann"], "created": 1000.0, "status": "open"}


def _board(tmp_path, payload):
    path = tmp_path / "requests.json"
    path.write_text(json.dumps(payload))
    return requests_board.Board(path, clock=lambda: 2000.0)


def test_one_malformed_request_does_not_cost_the_good_ones(tmp_path):
    board = _board(tmp_path, {"reqs": {"g1": GOOD, "n": 5, "e": {}, "t": {**GOOD, "created": "x"},
                                       "h": {**GOOD, "created": HUGE}, "v": {**GOOD, "voters": 5}, "w": {**GOOD, "voters": [5]}}})
    listing = board.listing()
    assert [r["id"] for r in listing["requests"]] == ["g1"]


def test_malformed_notes_are_dropped_and_good_ones_kept(tmp_path):
    note = {"to": "ann", "text": "ready", "title": "Alien", "at": 1999.0}
    board = _board(tmp_path, {"reqs": {}, "notes": [note, 5, {}, {**note, "at": HUGE}, {**note, "to": 5}]})
    assert board.notifications("ann") == ["ready"]


def test_wrongly_typed_containers_start_empty(tmp_path):
    board = _board(tmp_path, {"reqs": 5, "notes": 5})
    assert board.listing()["requests"] == []
    assert board.notifications("ann") == []
