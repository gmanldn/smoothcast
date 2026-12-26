"""Reference decks: elements and capitals are original, well formed and playable offline (#9870)."""
import collections

import pytest

import superquiz_catalogue
import superquiz_providers
import superquiz_questions as questions
import superquiz_reference
from superquiz_page_script_a import PART

DECKS = (superquiz_reference.ELEMENTS, superquiz_reference.CAPITALS)


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_SUPERQUIZ_ONLINE", "off")


def test_every_reference_question_has_four_distinct_options_and_a_new_prompt():
    for q in superquiz_reference.QUESTIONS:
        choices = [q["answer"], *q["incorrect_answers"]]
        assert len(choices) == len({c.casefold() for c in choices}) == 4 and all(choices), q
    prompts = [" ".join(q["question"].casefold().split()) for q in superquiz_catalogue.QUESTIONS]
    assert len(prompts) == len(set(prompts))
    added = [q for q in superquiz_catalogue.QUESTIONS if q["category"] in DECKS]
    assert len(added) >= 360
    assert not {q["category"] for q in superquiz_catalogue.DAILY_QUESTIONS} & set(DECKS)


def test_the_periodic_table_is_complete_and_numbered_in_order():
    numbers = {q["question"]: q["answer"] for q in superquiz_reference.QUESTIONS if "atomic number" in q["question"]}
    assert sorted(int(n) for n in numbers.values()) == list(range(1, 119))
    assert numbers["What is the atomic number of iron?"] == "26"
    assert numbers["What is the atomic number of uranium?"] == "92"
    assert numbers["What is the atomic number of oganesson?"] == "118"


def test_no_capital_is_asked_twice_or_names_its_own_country():
    capitals = [q for q in superquiz_reference.QUESTIONS if q["category"] == superquiz_reference.CAPITALS]
    assert len(capitals) == len({q["answer"] for q in capitals}) == len({q["question"] for q in capitals})
    for q in capitals:
        assert q["answer"].casefold()[:5] not in q["question"].casefold(), q


def test_each_deck_is_offered_with_every_level_an_icon_and_a_heading():
    for name in DECKS:
        assert name in questions.topic_names() and f'"{name}":' in PART
        assert [group for group, _ in superquiz_providers.grouped([name])] != ["Other"]
        for level in ("easy", "medium", "hard"):
            deck = questions.get_questions(name, 100, difficulty=level)
            assert len(deck) >= 10 and {(q["category"], q["difficulty"]) for q in deck} == {(name, level)}
