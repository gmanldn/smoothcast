"""Regression for distinct displayed choices with identical folded keys (#9580)."""
import pytest

from superquiz_rooms import RoomStore


@pytest.mark.parametrize(("answer", "correct"), [
    ("C++", True),
    ("C#", False),
    ("C", False),
    ("Rust", False),
])
def test_room_choices_with_colliding_folded_keys(answer, correct):
    store = RoomStore()
    room = store.create([{
        "question": "Which language uses templates?",
        "answer": "C++",
        "options": ["C++", "C#", "Rust"],
        "type": "multiple_choice",
    }])
    code, host = room["code"], room["host_token"]
    player = room["host_player_id"]
    store.start(code, host)
    assert store.answer(code, player, answer) == {"accepted": True, "answered": 1}
    assert store.snapshot(code, player_id=player)["players"][0]["correct"] is None
    result = store.reveal(code, host)["players"][0]
    assert result["correct"] is correct
    assert result["score"] == (100 if correct else 0)


@pytest.mark.parametrize(("kind", "answer", "options"), [
    ("multiple_choice", "right!", ["Right", "Wrong"]),
    ("short_answer", "Rihgt", []),
    ("true_false", "true", []),
])
def test_room_retains_legacy_unambiguous_and_typed_answers(kind, answer, options):
    store = RoomStore()
    room = store.create([{
        "question": "Test question?",
        "answer": "True" if kind == "true_false" else "Right",
        "options": options,
        "type": kind,
    }])
    code, host = room["code"], room["host_token"]
    store.start(code, host)
    store.answer(code, room["host_player_id"], answer)
    assert store.reveal(code, host)["players"][0]["correct"] is True
