"""Strict novelty: a seen prompt is never dealt again, whatever source or answer it carries (#9871)."""
import itertools

import portal_superquiz_http as superquiz
import superquiz_bank
import superquiz_mix
import superquiz_questions as questions
from test_superquiz import call, rig  # noqa: F401  (fixture)


def question(prompt, answer="A", category="Science", source="Local"):
    return {"question": prompt, "answer": answer, "category": category, "source": source,
            "difficulty": "hard", "incorrect_answers": ["B", "C", "D"]}


ORIGINAL = question("Which particle has a negative charge?")
VARIANT = question("  WHICH  particle has a negative charge? ", "Electron", "General Knowledge", "Other")
DISTINCT = question("What is the charge of a proton?")


def prompts(deck):
    return [q["question"] for q in deck]


def test_one_prompt_from_two_sources_is_one_question_and_distinct_prompts_stay():
    assert len(questions._randomize_unique_questions([ORIGINAL, VARIANT, DISTINCT], 100)) == 2
    seen = {questions._question_signature(ORIGINAL)}
    left = questions._randomize_unique_questions([VARIANT, DISTINCT], 100, excluded_signatures=seen)
    assert prompts(left) == [DISTINCT["question"]]


def test_a_banked_variant_of_a_seen_prompt_is_not_dealt(monkeypatch):
    monkeypatch.setattr(superquiz_bank.shared(), "all", lambda topic=None: [dict(VARIANT)])
    seen = {questions._question_signature(ORIGINAL)}
    assert VARIANT["question"].strip() not in prompts(questions._pool(None, seen))
    assert VARIANT["question"].strip() in prompts(questions._pool(None, set()))


def test_several_topics_holding_one_prompt_deal_it_once(monkeypatch):
    monkeypatch.setattr(questions, "get_questions",
                        lambda name, count, **_: [dict(ORIGINAL if name == "Science" else VARIANT)])
    assert len(superquiz_mix.draw(["Science", "History"], 10)) == 1


def test_an_exhausted_strict_round_does_not_relax_difficulty(rig):  # noqa: F811
    ask = {"count": 100, "category": "Food", "difficulty": "hard"}
    hard = call(rig, "POST", "/api/questions", ask)[1]["questions"]
    seen = [[q["question"], q["answer"], q["category"]] for q in hard]
    assert hard and call(rig, "POST", "/api/questions", {**ask, "exclude_questions": seen})[1]["questions"] == []


def test_a_rematch_with_nothing_unseen_says_so_and_keeps_the_results(rig, monkeypatch):  # noqa: F811
    deck = [question("Which particle has a negative charge?"), DISTINCT]
    monkeypatch.setattr(questions, "_pool", lambda category, excluded: [dict(q) for q in deck])
    monkeypatch.setattr(questions, "_generated", lambda *a, **k: [])
    ticks = itertools.count(step=20)   # every read of the clock is past the reading time
    superquiz.room_store()._clock = lambda: next(ticks)
    created = call(rig, "POST", "/api/rooms", {"count": 2, "category": "Science"})[1]
    path, host = f"/api/rooms/{created['code']}", {"host_token": created["host_token"]}
    assert call(rig, "POST", path + "/start", host)[0] == 200
    for _ in range(2):
        assert call(rig, "POST", path + "/reveal", host)[0] == 200
        assert call(rig, "POST", path + "/next", host)[0] == 200
    status, body, _ = call(rig, "POST", path + "/replay", {**host, "round": 1})
    assert status == 503 and "No unseen questions" in body["error"]
    assert superquiz.room_store().replay_plan(created["code"], created["host_token"], 1)["round"] == 1
