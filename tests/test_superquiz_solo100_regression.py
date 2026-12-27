"""HTTP regressions for Solo 100 and the last-opening cookie (Refs #9485)."""
import superquiz_questions as questions
import test_superquiz

call, rig = test_superquiz.call, test_superquiz.rig  # assigned, so fixture parameters are not F811


def test_two_complete_solo_100_decks_without_seen_repeats(rig):
    status, first, headers = call(rig, "POST", "/api/questions", {"count": 100})
    assert status == 200
    assert first["count"] == len(first["questions"]) == 100
    seen = [questions._question_signature(q) for q in first["questions"]]
    assert len(set(seen)) == 100
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    status, second, _ = call(rig, "POST", "/api/questions",
                             {"count": 100, "exclude_questions": seen}, Cookie=cookie)
    assert status == 200
    assert second["count"] == len(second["questions"]) == 100
    signatures = {questions._question_signature(q) for q in second["questions"]}
    assert len(signatures) == 100 and not signatures.intersection(seen)
    assert second["unseen_count"] == 100 and second["reused_count"] == 0
    assert not second["opening_repeated"]


def test_cookie_prevents_repeated_opening_even_if_shuffle_repeats(rig, monkeypatch):
    deck = questions._load_local_question_catalog()[:3]
    monkeypatch.setattr(questions, "get_questions",
                        lambda *args, **kwargs: [dict(q) for q in deck])
    status, first, headers = call(rig, "POST", "/api/questions", {"count": 3})
    assert status == 200
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    status, second, _ = call(rig, "POST", "/api/questions", {"count": 3}, Cookie=cookie)
    assert status == 200
    assert second["count"] == 3 and not second["opening_repeated"]
    assert second["questions"][0]["question"] != first["questions"][0]["question"]
    assert {q["question"] for q in second["questions"]} == {q["question"] for q in first["questions"]}
