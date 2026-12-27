"""Offline topic expansion and practice selection (Refs #9859)."""
import shutil
import subprocess

import pytest

import superquiz_catalogue
import superquiz_daily
import superquiz_providers
from superquiz_page_script_b import PART
import test_superquiz

call, rig = test_superquiz.call, test_superquiz.rig

TOPICS = ("Film & TV", "Games", "Animals", "Mythology", "Society",
          "Space & Astronomy", "Engineering")


@pytest.mark.parametrize("category", TOPICS)
def test_expanded_topic_offline_http_deck(rig, category):
    status, body, _ = call(rig, "POST", "/api/questions", {
        "category": category, "count": 100, "difficulty": "mixed",
    })
    assert status == 200 and body["count"] == 60
    deck = body["questions"]
    assert len({q["question"] for q in deck}) == 60
    assert {q["category"] for q in deck} == {category}
    assert {q["difficulty"] for q in deck} == {"easy", "medium", "hard"}
    for q in deck:
        assert q["explanation"] and not q.get("online")
        assert len({q["answer"].casefold(), *(a.casefold() for a in q["incorrect_answers"])}) == 4
    status, body, _ = call(rig, "POST", "/api/questions", {
        "category": category, "count": 100, "difficulty": "hard",
    })
    assert status == 200 and body["count"] == 20
    assert all(q["category"] == category and q["difficulty"] == "hard"
               for q in body["questions"])


def test_topics_and_daily_pool():
    assert len(superquiz_catalogue.DAILY_QUESTIONS) == 385
    assert tuple(superquiz_catalogue.QUESTIONS[:385]) == superquiz_catalogue.DAILY_QUESTIONS
    assert set(TOPICS) <= set(superquiz_providers.TOPICS)
    for topic in TOPICS:
        assert superquiz_providers.topic_for(topic) == topic
    daily = superquiz_daily.deck("2026-12-26")
    assert len(daily) == 10
    assert not {q["category"] for q in daily}.intersection(TOPICS)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_missed_practice_deck_includes_skips_and_timeouts():
    script = PART[PART.index("function missedDeck("):PART.index("function setupSheet(")]
    harness = """
const assert = require("node:assert/strict");
const q = ["wrong", "right", "skip", "timeout"].map(question => ({question, answer:"A"}));
const log = [
  {q:q[0],right:false,picked:"B"},
  {q:q[1],right:true,picked:"A"},
  {q:q[2],right:false,skipped:true},
  {q:q[3],right:false,picked:null},
];
assert.deepEqual(missedDeck(log), [q[0],q[2],q[3]]);
assert.deepEqual(missedDeck([]), []);
assert.deepEqual(missedDeck([log[1]]), []);
assert.equal(log.length,4);
"""
    result = subprocess.run(["node", "-e", script + harness], capture_output=True,
                            text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
