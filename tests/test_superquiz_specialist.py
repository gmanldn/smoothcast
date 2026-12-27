"""Specialist categories: breadth, strict difficulty and honest counts (Refs #9862)."""
import collections

import pytest

import superquiz_catalogue
import superquiz_questions as questions
import superquiz_specialist

LEVELS = ("easy", "medium", "hard")
NAMES = ("Physics", "Chemistry", "Biology", "Medicine & Anatomy", "Computing", "British History",
         "World History", "Classical Music", "Nature", "Philosophy", "Economics", "Architecture",
         "AI", "Languages", "Film", "Television", "Football", "Motor Sport", "Transport")


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_SUPERQUIZ_ONLINE", "off")


def test_each_specialist_category_has_twenty_well_formed_questions_per_level():
    counts = collections.Counter((q["category"], q["difficulty"]) for q in superquiz_specialist.QUESTIONS)
    assert set(counts) == {(name, level) for name in NAMES for level in LEVELS}
    assert min(counts.values()) >= 20
    for q in superquiz_specialist.QUESTIONS:
        choices = [q["answer"], *q["incorrect_answers"]]
        assert len(choices) == len({c.strip().casefold() for c in choices}) == 4 and all(choices), q
    prompts = [" ".join(q["question"].casefold().split()) for q in superquiz_catalogue.QUESTIONS]
    assert len(prompts) == len(set(prompts))


def test_daily_snapshot_excludes_the_specialist_categories():
    assert len(superquiz_catalogue.DAILY_QUESTIONS) == 385
    assert not {q["category"] for q in superquiz_catalogue.DAILY_QUESTIONS} & set(NAMES)


def test_specialist_decks_stay_in_their_category_and_level():
    listed = questions.topic_names()
    for name in NAMES:
        assert name in listed and listed.count(name) == 1
        counts = questions.availability(name)
        for level in LEVELS:
            deck = questions.get_questions(name, 100, difficulty=level)
            assert len(deck) == counts[level] >= 20
            assert {(q["category"], q["difficulty"]) for q in deck} == {(name, level)}
        challenge = questions.get_questions(name, 100, difficulty="challenge")
        assert {q["difficulty"] for q in challenge} == {"medium", "hard"}


def test_a_specialist_name_is_never_filed_under_a_broader_topic():
    for name in NAMES:
        assert questions._topic(name.lower()) == name


def test_any_topic_decks_give_every_topic_an_equal_turn():
    for deal in (questions.get_questions, questions.gather_questions):
        assert len({q["category"] for q in deal(None, 12)}) == 12
