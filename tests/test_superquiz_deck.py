"""SuperQuiz decks that feel new (#9867): the asked ledger, fresh-first picking, order, wording, finale."""
from __future__ import annotations

import collections
import os
import random
import re

import pytest

import portal_superquiz_http as superquiz
import superquiz_deck as deck
import superquiz_questions as questions
import superquiz_rooms
import superquiz_tv_page


def q(n, topic="Science", difficulty="medium"):
    return {"question": f"Question {n}?", "answer": f"Answer {n}", "category": topic, "difficulty": difficulty,
            "incorrect_answers": [f"Wrong {n}a", f"Wrong {n}b", f"Wrong {n}c"]}


def sig(question):
    return questions._question_signature(questions._normalize_question(question, "t"))


@pytest.fixture(autouse=True)
def fresh_ledger():
    superquiz.reset_for_tests()
    yield
    superquiz.reset_for_tests()


# ---------------------------------------------------------------- the ledger

def test_the_ledger_keeps_fingerprints_and_dates_and_nothing_readable(tmp_path):
    clock = iter(range(1000, 2000))
    ledger = deck.Ledger(tmp_path, clock=lambda: next(clock))
    ledger.mark([sig(q(1)), sig(q(2))])
    ledger.mark([sig(q(2))])
    asked = ledger.asked()
    assert asked == {deck.fingerprint(sig(q(1))): 1000, deck.fingerprint(sig(q(2))): 1001}
    text = (tmp_path / deck.FILE).read_text()
    assert "Question" not in text and "Answer" not in text and "Science" not in text and "science" not in text
    assert all(re.fullmatch(r"[0-9a-f]{16}", key) for key in asked)
    assert deck.Ledger(tmp_path).asked() == asked                      # it survives a restart
    if os.name != "nt":  # Windows has no POSIX mode bits (always 0o666); the profile ACL guards it
        assert (tmp_path / deck.FILE).stat().st_mode & 0o077 == 0      # private to the owner


def test_the_ledger_is_bounded_and_forgets_the_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(deck, "MAX_REMEMBERED", 5)
    clock = iter(range(1, 100))
    ledger = deck.Ledger(tmp_path, clock=lambda: next(clock))
    for n in range(8):
        ledger.mark([sig(q(n))])
    kept = ledger.asked()
    assert len(kept) == 5 and deck.fingerprint(sig(q(0))) not in kept and deck.fingerprint(sig(q(7))) in kept
    ledger.forget()
    assert ledger.asked() == {} and deck.Ledger(tmp_path).asked() == {}


def test_a_damaged_or_missing_ledger_file_starts_empty(tmp_path):
    (tmp_path / deck.FILE).write_text('{"asked": {"short": 1, "0123456789abcdef": "x", "fedcba9876543210": 7}, "extra": [1]}')
    assert deck.Ledger(tmp_path).asked() == {"fedcba9876543210": 7}
    assert deck.Ledger(None).asked() == {}
    deck.Ledger(None).mark([sig(q(1))])                                 # no directory: memory only, no error


# ------------------------------------------------------------------- picking

def test_never_asked_questions_are_dealt_first_then_the_longest_ago():
    pool = [q(n) for n in range(10)]
    asked = {deck.fingerprint(sig(q(n))): 100 + n for n in range(6)}    # 0..5 asked, 0 longest ago
    rng = random.Random(4)
    assert {x["question"] for x in deck.pick(pool, 4, asked, sig, rng=rng)} == {f"Question {n}?" for n in (6, 7, 8, 9)}
    six = [x["question"] for x in deck.pick(pool, 6, asked, sig, rng=rng)]
    assert set(six[:4]) == {f"Question {n}?" for n in (6, 7, 8, 9)} and six[4:] == ["Question 0?", "Question 1?"]
    assert len(deck.pick(pool, 99, asked, sig, rng=rng)) == 10 and deck.pick(pool, 0, asked, sig) == [] and deck.pick([], 5, {}, sig) == []


def test_no_topic_hogs_a_mixed_deck_but_a_small_topic_does_not_shrink_it():
    pool = [q(n, "Science") for n in range(40)] + [q(100 + n, "Art") for n in range(6)] + [q(200 + n, "Music") for n in range(6)]
    for seed in range(20):
        chosen = deck.pick(pool, 9, {}, sig, rng=random.Random(seed))
        counts = collections.Counter(x["category"] for x in chosen)
        assert len(chosen) == 9 and max(counts.values()) <= 4, counts     # a fair share of three, plus one
    lopsided = [q(n, "Science") for n in range(40)] + [q(100, "Art")]
    assert len(deck.pick(lopsided, 12, {}, sig, rng=random.Random(1))) == 12


def test_the_deck_climbs_in_difficulty_and_rotates_topics():
    mixed = [q(10 * level + n, topic, difficulty) for level, difficulty in enumerate(("hard", "easy", "medium"))
             for n, topic in enumerate(("Science", "Art", "Music", "Food"))]
    rank = {"easy": 0, "medium": 1, "hard": 2}
    for seed in range(20):
        ordered = deck.arrange(mixed, rng=random.Random(seed))
        assert sorted(x["question"] for x in ordered) == sorted(x["question"] for x in mixed)
        assert [rank[x["difficulty"]] for x in ordered] == sorted(rank[x["difficulty"]] for x in ordered)
    spread = [q(n, topic, "medium") for n, topic in enumerate(["Science"] * 4 + ["Art"] * 4 + ["Music"] * 4)]
    for seed in range(40):
        ordered = deck.arrange(spread, rng=random.Random(seed))
        assert all(a["category"] != b["category"] for a, b in zip(ordered, ordered[1:])), [x["category"] for x in ordered]
    one_topic = deck.arrange([q(n, "Science", d) for n, d in enumerate(["hard", "easy", "medium"])], rng=random.Random(0))
    assert [x["difficulty"] for x in one_topic] == ["easy", "medium", "hard"]     # nothing to rotate, still climbs
    assert deck.arrange([]) == []


# ------------------------------------------------- whole decks, game after game

def test_room_after_room_draws_different_questions_until_the_catalogue_runs_out():
    size = questions.catalogue_size()
    seen: set = set()
    # Ordinary rooms first, then big ones (dealing costs the same whatever the size), then ordinary to the end.
    while size - len(seen) >= 12:
        wanted = 120 if len(seen) >= 480 and size - len(seen) >= 240 else 12
        gathered = questions.gather_questions(None, wanted)
        marks = questions._room_origin_signatures(gathered)
        assert len(gathered) == len(marks) == wanted and not (marks & seen)  # nothing from an earlier game
        seen |= marks
        questions.remember_asked(gathered)
    leftover = size - len(seen)
    again = questions.gather_questions(None, 12)
    fresh = len(questions._room_origin_signatures(again) - seen)
    assert len(again) == 12 and fresh == min(12, leftover)               # the unused few first, then the oldest


def test_changing_a_dealt_card_never_changes_the_shared_catalogue():
    decks = (lambda: questions.gather_questions("Animals", 60), lambda: questions.get_questions("Animals", 60),
             lambda: questions.get_questions("Puzzle Ladder", 12))
    for deal in decks:
        for card in deal():
            card["question"] = card["answer"] = "scribbled over"
        assert "scribbled over" not in {card["question"] for card in deal()}


def test_a_deck_that_was_not_remembered_can_be_dealt_again():
    first = questions._room_origin_signatures(questions.gather_questions("Animals", 60))
    second = questions._room_origin_signatures(questions.gather_questions("Animals", 60))
    assert first == second                                               # the topic has exactly sixty
    questions.remember_asked(questions.gather_questions("Animals", 60))
    assert len(questions.gather_questions("Animals", 60)) == 60            # asked before, but still playable


def test_a_mixed_deck_is_spread_over_topics_and_ordered_for_play():
    rank = {"easy": 0, "medium": 1, "hard": 2}
    for _ in range(10):
        gathered = questions.gather_questions(None, 12)
        topics = [x["category"] for x in gathered]
        assert len(set(topics)) >= 6 and all(a != b for a, b in zip(topics, topics[1:])), topics
        levels = [rank.get(str(x.get("difficulty")).lower(), 1) for x in gathered]
        assert levels[0] <= levels[-1] and sum(levels[:4]) <= sum(levels[-4:])
        batch = questions._room_question_batch(gathered, None)
        assert [x["category"] for x in batch] == topics                  # building the room keeps the order


def test_a_new_room_and_a_rematch_both_remember_what_they_dealt():
    import json

    from test_portal import PortalRig
    rig = PortalRig()
    try:
        def post(path, body, **headers):
            status, raw, _ = rig.request("POST", "/superquiz/api" + path, body, origin=f"http://{rig.host}",
                                         content_type="application/json", extra_headers=headers or None)
            return status, json.loads(raw)

        def dealt(code):
            return {row["question"] for row in superquiz.room_store()._rooms[code]["questions"]}

        status, first = post("/rooms", {"host_name": "Ada", "count": 10, "formats": ["multiple_choice"]})
        assert status == 201 and len(deck.shared().asked()) == 10
        status, second = post("/rooms", {"host_name": "Bea", "count": 10, "formats": ["multiple_choice"]})
        assert status == 201 and len(deck.shared().asked()) == 20
        assert not (dealt(first["code"]) & dealt(second["code"]))        # tonight's room skips last night's questions
    finally:
        rig.server.shutdown()
        rig.server.server_close()
    deck.install(None)
    assert deck.shared().asked() == {}                                   # tests never share a ledger


# ------------------------------------------------------------- true or false

def test_true_or_false_reads_as_the_question_then_a_claim():
    for _ in range(40):
        made = questions._room_question_batch([q(7)], ["true_false"])[0]
        assert made["type"] == "true_false" and made["options"] == [] and made["answer"] in ("True", "False")
        claim = re.fullmatch(r"Question 7\? True or false: (Answer 7|Wrong 7[abc])\.", made["question"])
        assert claim, made["question"]
        assert (claim.group(1) == "Answer 7") == (made["answer"] == "True")
        if made["answer"] == "True":
            assert made["explanation"] == "True: it is Answer 7."
        else:
            assert made["explanation"] == f"False: it is Answer 7, not {claim.group(1)}."
        assert "'" not in made["question"] and '"' not in made["question"] and "the answer to" not in made["question"]
    bare = questions._room_question_batch([{**q(8), "question": "Largest planet"}], ["true_false"])[0]
    assert bare["question"].startswith("Largest planet? True or false: ")
    dotted = questions._room_question_batch([{**q(9), "answer": "St. Helens.", "incorrect_answers": ["St. Helens."]}], ["true_false"])[0]
    assert dotted["question"].endswith("True or false: St. Helens.")       # no doubled full stop


def test_formats_are_dealt_evenly_across_a_deck():
    batch = questions._room_question_batch([q(n) for n in range(12)], None)
    assert collections.Counter(x["type"] for x in batch) == {"multiple_choice": 4, "true_false": 4, "short_answer": 4}
    assert [x["question"][:11] for x in batch] == [f"Question {n}?"[:11] for n in range(12)]


# ------------------------------------------------------------------ the finale

DECK = [{"question": f"Q{n}?", "type": "multiple_choice", "options": ["A", "B"], "answer": "A",
         "category": "Science", "difficulty": "easy"} for n in range(3)]


def _game(count):
    now = [1000.0]
    store = superquiz_rooms.RoomStore(clock=lambda: now[0])
    made = store.create(DECK[:count], "Ada")
    store.start(made["code"], made["host_token"])
    store.wait = lambda: now.__setitem__(0, now[0] + 60)      # let the reveal be read before moving on
    return store, made


def test_the_last_question_of_a_game_of_three_or_more_counts_double():
    store, made = _game(3)
    code, token, ada = made["code"], made["host_token"], made["host_player_id"]
    gained = []
    for index in range(3):
        view = store.snapshot(code, host_token=token)
        assert view["finale"] is (index == 2) and store.board(code)["finale"] is (index == 2)
        store.answer(code, ada, "A", question_index=index)
        revealed = store.reveal(code, token)
        gained.append(revealed["players"][0]["gained"])
        if index < 2:
            store.wait()
            store.advance(code, token)
    streak_step = superquiz_rooms.POINTS_STREAK_STEP
    assert gained == [100, 100 + streak_step, (100 + 2 * streak_step) * superquiz_rooms.FINALE_MULTIPLIER]


def test_a_two_question_game_has_no_finale():
    store, made = _game(2)
    code, token, ada = made["code"], made["host_token"], made["host_player_id"]
    store.answer(code, ada, "A", question_index=0)
    store.reveal(code, token)
    store.wait()
    store.advance(code, token)
    assert store.snapshot(code, host_token=token)["finale"] is False
    store.answer(code, ada, "A", question_index=1)
    assert store.reveal(code, token)["players"][0]["gained"] == 100 + superquiz_rooms.POINTS_STREAK_STEP


def test_the_phones_and_the_tv_announce_the_finale():
    page = superquiz.page_html()
    assert 'snap.finale ? h("span", {class: "pill finale"' in page and "Finale ×2" in page
    tv = superquiz_tv_page.html("1")
    assert "Finale · double points" in tv and 'class: "intro" + (snap.finale ? " finale" : "")' in tv


# ----------------------------------------------------- older television browsers

@pytest.mark.parametrize("construct,why", [
    (r"replaceChildren", "Chromium 86"), (r"\.flat\(", "Chromium 69"), (r"\?\.[a-zA-Z_(\[]", "optional chaining, Chromium 80"),
    (r"\?\?", "nullish coalescing, Chromium 80"), (r"catch\s*\{", "optional catch binding, Chromium 66"),
    (r"\.at\(", "Chromium 92"), (r"\.replaceAll\(", "Chromium 85"), (r"\binset\s*:", "CSS inset, Chromium 87"),
    (r"\.prepend\(|\.before\(|\.after\(", "keep to appendChild and append"), (r"structuredClone", "Chromium 98"),
    (r"(?<![-\w])aspect-ratio\s*:", "CSS aspect-ratio, Chromium 88"),
])
def test_the_tv_page_avoids_what_older_tv_browsers_lack(construct, why):
    assert not re.search(construct, superquiz_tv_page.html("1")), why


def test_the_tv_page_sizes_itself_without_css_min_and_improves_where_it_exists():
    tv = superquiz_tv_page.html("1")
    assert "--u:1vw;" in tv and "@supports (width:min(1vw,1vh)){:root{--u:min(1vw,1.78vh)}}" in tv
    assert tv.count("min(1vw") == 2 and "Lost touch with SmoothCast" in tv
