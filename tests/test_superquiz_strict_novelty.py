"""Strict novelty, including identical prompts from different providers."""
import superquiz_questions as questions


def question(prompt, answer="A", category="Science", source="Local"):
    return {"question": prompt, "answer": answer, "category": category,
            "source": source, "difficulty": "hard",
            "incorrect_answers": ["B", "C", "D"]}


def test_same_prompt_from_two_sources_is_not_two_questions():
    original = question("Which particle has a negative charge?")
    variant = question("  WHICH  particle has a negative charge?  ",
                       answer="Electron", category="General Knowledge", source="Other")
    distinct = question("What is the charge of a proton?")
    selected = questions._randomize_unique_questions([original, variant, distinct], 100)
    assert len(selected) == 2
    selected = questions._randomize_unique_questions(
        [variant, distinct], 100,
        excluded_signatures={questions._question_signature(original)})
    assert [q["question"] for q in selected] == [distinct["question"]]


def test_room_rematch_does_not_recycle_when_pool_is_exhausted(monkeypatch):
    deck = [question("Which particle has a negative charge?"),
            question("What is the charge of a proton?")]
    monkeypatch.setattr(questions, "_pool", lambda category, excluded: deck)
    seen = questions._room_origin_signatures(deck[:1])
    result = questions.gather_questions("Science", 10, excluded_signatures=seen)
    assert [q["question"] for q in result] == [deck[1]["question"]]
    assert questions.gather_questions("Science", 10,
        excluded_signatures=questions._room_origin_signatures(deck)) == []
