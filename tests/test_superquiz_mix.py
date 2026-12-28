"""Several topics in one SuperQuiz round (#9868)."""
from __future__ import annotations

import itertools
import re
from collections import Counter

import portal_superquiz_http as superquiz
import superquiz_mix
import superquiz_providers as providers
import superquiz_questions as questions
import test_superquiz

call, rig = test_superquiz.call, test_superquiz.rig   # the portal fixture and its caller

TOPICS = ["History", "Science", "Food"]


def names(deck):
    return {q["question"] for q in deck}


def test_the_round_is_shared_evenly_without_duplicates(rig):
    status, body, _ = call(rig, "POST", "/api/questions", {"count": 10, "categories": TOPICS})
    assert status == 200 and body["count"] == 10 and len(names(body["questions"])) == 10
    assert sorted(Counter(q["category"] for q in body["questions"]).values()) == [3, 3, 4]


def test_a_short_topic_is_topped_up_and_seen_questions_never_return(monkeypatch):
    def pool(name, count, *, excluded_signatures=None, **_):
        size = {"Small": 2, "Big": 20}[name]
        deck = [{"question": f"{name}{i}", "answer": "a", "category": name} for i in range(size)]
        return [q for q in deck if questions._question_signature(q) not in (excluded_signatures or set())][:count]

    monkeypatch.setattr(questions, "get_questions", pool)
    deck = superquiz_mix.gather(["Small", "Big"], 10)
    assert Counter(q["category"] for q in deck) == {"Small": 2, "Big": 8}
    seen = {questions._question_signature(q) for q in deck}
    again = superquiz_mix.gather(["Small", "Big"], 16, seen)
    assert names(again) == names(pool("Big", 20)) - names(deck)
    assert superquiz_mix.gather(["Small", "Big"], 16, seen | {questions._question_signature(q) for q in again}) == []


def test_room_keeps_its_topics_for_the_rematch(rig):
    ticks = itertools.count(step=20)   # every read of the clock is past the reading time
    superquiz.room_store()._clock = lambda: next(ticks)
    created = call(rig, "POST", "/api/rooms", {"count": 6, "categories": TOPICS})[1]
    listed = call(rig, "GET", "/api/rooms")[1]
    assert "History, Science, Food" in str(listed)
    path, host = f"/api/rooms/{created['code']}", {"host_token": created["host_token"]}

    def play():
        assert call(rig, "POST", path + "/start", host)[0] == 200
        seen = []
        for _ in range(6):
            seen.append(call(rig, "POST", path + "/reveal", host)[1]["question"])
            assert call(rig, "POST", path + "/next", host)[0] == 200
        return seen

    first = play()
    assert call(rig, "POST", path + "/replay", {**host, "round": 1})[0] == 200
    host["round"] = 2
    second = play()
    assert {q["category"] for q in first} == {q["category"] for q in second} == set(TOPICS)
    assert not {q["question"] for q in first} & {q["question"] for q in second}


def test_counts_cover_every_offered_topic_and_bad_lists_are_refused(rig):
    status = call(rig, "GET", "/api/sources")[1]
    assert set(status["topic_counts"]) == set(status["topics"]) and all(status["topic_counts"].values())
    assert call(rig, "POST", "/api/questions", {"count": 3, "categories": "History"})[0] == 400
    assert call(rig, "POST", "/api/rooms", {"count": 3, "categories": ["Nope"]})[0] == 400


def test_one_listed_topic_is_the_same_as_a_single_category():
    assert superquiz_mix.chosen({"categories": ["history"]}) == superquiz_mix.chosen({"category": "History"})


def test_chips_are_touch_sized_and_result_actions_wrap_on_a_narrow_phone():
    page = superquiz.page_html()
    assert ".chip{min-height:44px;min-width:44px;" in page
    assert ".actions{display:flex;flex-wrap:wrap;" in page


def test_every_offered_topic_has_its_own_emoji():
    block = superquiz.page_html().split("const TOPIC_EMOJI = {", 1)[1].split("};", 1)[0]
    emoji = dict(re.findall(r'"([^"]+)": "([^"]+)"', block))
    offered = questions.topic_names()
    assert not set(offered) - set(emoji)
    assert len(set(emoji.values())) == len(emoji)


def test_every_offered_topic_has_a_heading_and_strays_go_under_other(rig):
    status = call(rig, "GET", "/api/sources")[1]
    groups = dict(status["topic_groups"])
    assert "Other" not in groups
    assert sorted(name for names in groups.values() for name in names) == sorted(status["topics"])
    assert providers.grouped(["Underwater Knitting", "Art"]) == [
        ("Arts & Culture", ["Art"]), ("Other", ["Underwater Knitting"])]
