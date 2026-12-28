"""Edge coverage for requests_board (#391): sanitising, persistence, expiry, caps."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import requests_board as rb


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("raw,clean,key", [
    ("  The   Matrix\t", "The Matrix", "the matrix"), ("Amélie", "Amélie", "amelie"), ("ＡＢＣ", "ABC", "abc"),
    ("a\x00b\nc", "abc", "abc"), ("!!!", "!!!", ""), (None, "", ""), (42, "", ""),
    ("x" * 200, "x" * rb.MAX_TEXT, "x" * rb.MAX_TEXT), ("a" * 79 + " b", "a" * 79, "a" * 79),
])
def test_sanitise_and_norm(raw, clean, key):
    assert rb.sanitise(raw) == clean and rb.norm(raw) == key


def test_add_rejects_empty_unknown_kind_and_full_board(monkeypatch):
    b = rb.Board(clock=Clock())
    assert b.add("  !! ", "ann", False) == {"ok": False, "message": "Type what you'd like to watch or hear."}
    rid = b.add("Dune", "ann", False, kind="bogus")["id"]
    assert b.reqs[rid]["kind"] == "other"
    assert b.add("Alien", "ann", True, kind="show")["id"] and b.reqs[next(reversed(b.reqs))]["guest"] is True
    monkeypatch.setattr(rb, "MAX_OPEN", 2)
    assert b.add("Third", "ann", False) == {"ok": False, "message": "The request board is full for now."}
    assert b.add("dune!", "bob", False)["duplicate"] is True          # duplicates are still accepted when full


def test_duplicate_votes_once_per_person():
    b = rb.Board(clock=Clock())
    rid = b.add("Dune", "ann", False)["id"]
    r = b.add("DUNE", "bob", False)
    assert r["votes"] == 2 and r["id"] == rid and "Already requested" in r["message"]
    assert b.add("dune", "bob", False)["votes"] == 2


def test_persistence_roundtrip_and_corrupt_file_starts_empty(tmp_path):
    path = tmp_path / "r.json"
    b = rb.Board(path, Clock())
    rid = b.add("Dune", "ann", False)["id"]
    assert rb.Board(path).reqs[rid]["text"] == "Dune"
    path.write_text("{broken")
    assert rb.Board(path).reqs == {}
    path.write_text(json.dumps({"reqs": [1, 2]}))                      # dict([1, 2]) raises TypeError
    assert rb.Board(path).reqs == {} and rb.Board(path).notes == []


def test_guest_requests_expire_but_member_requests_do_not():
    clock = Clock()
    b = rb.Board(clock=clock)
    b.add("Guest film", "g", True)
    b.add("Member film", "m", False)
    clock.t += rb.GUEST_TTL_S
    assert len(b.listing()["requests"]) == 2                            # boundary: not yet strictly older
    clock.t += 1
    assert [r["text"] for r in b.listing()["requests"]] == ["Member film"]


def test_delete_permissions():
    b = rb.Board(clock=Clock())
    rid = b.add("Dune", "ann", False)["id"]
    assert b.delete(rid, "bob", False) is False and b.delete("nope", "ann", True) is False
    assert b.delete(rid, "ann", False) is True and b.reqs == {}
    rid = b.add("Dune", "ann", False)["id"]
    assert b.delete(rid, "bob", True) is True


def test_fulfil_notifies_every_voter_once_and_notes_expire():
    clock = Clock()
    b = rb.Board(clock=clock)
    rid = b.add("Dune", "ann", False)["id"]
    b.add("dune", "bob", True)
    assert b.fulfil(rid, "x", host=False) is False and b.fulfil("nope", "x") is False
    assert b.fulfil(rid, "Dune (2021)\x00") is True and b.fulfil(rid, "x") is False
    assert [n["title"] for n in b.notes] == ["Dune (2021)", "Dune (2021)"]
    assert b.notifications("ann") == ["Your request 'Dune' is ready to watch."]
    assert b.notifications("ann") == [] and [n["to"] for n in b.notes] == ["bob"]
    clock.t += rb.NOTE_TTL_S + 1
    assert b.notifications("bob") == []


def test_listing_sorts_by_votes_then_age_and_marks_empty():
    clock = Clock()
    b = rb.Board(clock=clock)
    assert b.listing() == {"requests": [], "empty": rb.EMPTY}
    b.add("First", "a", False)
    clock.t += 1
    b.add("Second", "a", False)
    b.add("second", "b", False)
    clock.t += 1
    b.add("Third", "a", False, kind="album")
    out = b.listing()
    assert [r["text"] for r in out["requests"]] == ["Second", "First", "Third"] and out["empty"] == ""
    assert out["requests"][0]["votes"] == 2 and out["requests"][2]["kind"] == "album"
