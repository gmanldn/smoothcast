"""Vocabulary checks for solo, table, rematches and typed answers."""
from collections import Counter
import os
import unittest
from unittest.mock import patch

import superquiz_catalogue as catalogue
import superquiz_meanings as words
import superquiz_questions as quiz


@patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
class Meanings(unittest.TestCase):
    def test_catalogue(self):
        counts = Counter(quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS)
        self.assertEqual(len(words.HEADWORDS), 540)
        self.assertEqual(len(set(words.HEADWORDS.values())), 180)
        self.assertEqual(set(Counter(words.HEADWORDS.values()).values()), {3})
        for q in words.QUESTIONS:
            prompt = q["question"]
            self.assertEqual(counts[quiz._prompt_key(prompt)], 1)
            self.assertNotIn(q, catalogue.DAILY_QUESTIONS)
            self.assertNotIn("~", prompt)
            self.assertEqual(len({q["answer"], *q["incorrect_answers"]}), 4)
            self.assertIn(q["answer"].casefold(), q["explanation"].casefold())
            self.assertNotIn(q["answer"].casefold(), prompt.casefold())

    def test_no_same_word_twice_in_fresh_round(self):
        self.assertIn(words.TOPIC, quiz.topic_names())
        for draw in (quiz.get_questions, quiz.gather_questions):
            cards = draw(words.TOPIC, 100)
            self.assertEqual(len({words.HEADWORDS[q["question"]] for q in cards}), 100)
        for level in ("easy", "medium", "hard"):
            cards = quiz.get_questions(words.TOPIC, 60, difficulty=level)
            self.assertEqual(len({words.HEADWORDS[q["question"]] for q in cards}), 60)
            self.assertEqual({q["difficulty"] for q in cards}, {level})

    def test_typed_numbers_match_answers(self):
        batch = quiz._room_question_batch(words.QUESTIONS, ["short_answer"])
        for old, new in zip(words.QUESTIONS, batch):
            self.assertIn(new["answer"] + ". " + old["answer"], new["question"])
            self.assertEqual(new["options"], [])
