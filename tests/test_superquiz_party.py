"""Party rounds use the ordinary catalogue and room scoring pipeline."""
from collections import Counter
import os
import unittest
from unittest.mock import patch

import superquiz_catalogue
import superquiz_party as party
import superquiz_questions as quiz


@patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
class PartyTests(unittest.TestCase):
    def test_catalogue(self):
        prompts = [quiz._prompt_key(q["question"]) for q in superquiz_catalogue.QUESTIONS]
        for q in party.QUESTIONS:
            self.assertEqual(prompts.count(quiz._prompt_key(q["question"])), 1)
            choices = [q["answer"], *q["incorrect_answers"]]
            self.assertEqual(len({s.strip().casefold() for s in choices if s.strip()}), 4)
            self.assertTrue(q["explanation"])

    def test_world_traditions_is_deep_enough_and_names_its_source(self):
        levels = Counter(q["difficulty"] for q in superquiz_catalogue.QUESTIONS if q["category"] == "World Traditions")
        self.assertGreaterEqual(min(levels[level] for level in party.LEVELS), 20)
        lines = [line for line in party._HERITAGE.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(lines), 48)
        for line in lines:
            self.assertRegex(line, r"^([^|]+\|){6}\d{5}$")   # question, four choices, explanation, UNESCO entry
            question, answer = line.split("|")[:2]
            self.assertNotIn(answer.casefold(), question.casefold())

    def test_climb_and_replay(self):
        first = quiz.get_questions(party.LADDER, 12)
        seen = quiz._room_origin_signatures(first)
        second = quiz.get_questions(party.LADDER, 12, excluded_signatures=seen)
        self.assertFalse(seen & quiz._room_origin_signatures(second))
        for deck in (first, second):
            self.assertEqual([q["difficulty"] for q in deck],
                             [level for level in party.LEVELS for _ in range(4)])
        challenge = quiz.get_questions(party.LADDER, 100, difficulty="challenge")
        self.assertEqual([q["difficulty"] for q in challenge], ["medium"] * 8 + ["hard"] * 8)

    def test_rooms(self):
        for topic in ("World Traditions", party.LADDER):
            self.assertIn(topic, quiz.topic_names())
            deck = quiz.gather_questions(topic, 12)
            self.assertEqual(len(deck), 12)
            for kind in quiz.ROOM_FORMATS:
                batch = quiz._room_question_batch(deck, [kind])
                for card, original in zip(batch, deck):
                    self.assertEqual(card["type"], kind)
                    self.assertIn(original["explanation"], card["explanation"])
                    if kind == "multiple_choice":
                        self.assertEqual(len(card["options"]), 4)
                        self.assertIn(card["answer"], card["options"])
