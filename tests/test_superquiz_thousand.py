"""Coverage and choice quality for the cross-subject offline expansion."""
from collections import Counter
import os
import unittest
from unittest.mock import patch

import superquiz_catalogue as catalogue
import superquiz_questions as quiz
import superquiz_thousand as expansion


@patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
class Thousand(unittest.TestCase):
    def test_balanced_and_distinct(self):
        cards = expansion.QUESTIONS
        self.assertEqual(len(cards), 1000)
        topics = Counter(q["category"] for q in cards)
        self.assertEqual(len(topics), 20)
        self.assertEqual(set(topics.values()), {50})
        self.assertTrue(topics.keys() <= set(quiz.topic_names()))
        all_prompts = Counter(quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS)
        daily = {q["question"] for q in catalogue.DAILY_QUESTIONS}
        for name in topics:
            subset = [q for q in cards if q["category"] == name]
            self.assertEqual(Counter(q["difficulty"] for q in subset), {"easy": 17, "medium": 17, "hard": 16})
            answers = {q["answer"] for q in subset}
            for q in subset:
                self.assertNotIn(q["question"], daily)
                self.assertEqual(all_prompts[quiz._prompt_key(q["question"])], 1)
                choices = [q["answer"], *q["incorrect_answers"]]
                self.assertEqual(len({s.strip().casefold() for s in choices if s.strip()}), 4)
                self.assertTrue(set(choices) <= answers)
                self.assertNotIn(q["answer"].casefold(), q["question"].casefold())
                self.assertIn(q["answer"], q["explanation"])

    def test_every_clue_survives_real_dealing_and_history(self):
        for name in {q["category"] for q in expansion.QUESTIONS}:
            wanted = {q["question"] for q in expansion.QUESTIONS if q["category"] == name}
            first = quiz.get_questions(name, 100)
            second = quiz.get_questions(name, 100, excluded_signatures=quiz._room_origin_signatures(first))
            self.assertTrue(wanted <= {q["question"] for q in first + second}, name)
            self.assertTrue({q["question"] for q in first}.isdisjoint(q["question"] for q in second))

    def test_airports_and_monarch_dates(self):
        for q in expansion.QUESTIONS:
            if q["category"] == "British History":
                year = int(q["question"][-5:-1])
                start, end = expansion._REIGNS[q["answer"]].split()[0].split("–")
                self.assertLess(int(start), year)
                self.assertLess(year, int(end))
            if q["category"] == "Transport":
                code = q["question"][-4:-1]
                self.assertIn(expansion._AIRPORTS[code], q["explanation"])
