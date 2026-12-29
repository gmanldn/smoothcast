"""Word rounds must work with and without visible options."""
import os
import unittest
from unittest.mock import patch

import superquiz_catalogue as catalogue
import superquiz_mix as mix
import superquiz_questions as quiz
import superquiz_wordplay as words


@patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
class WordplayTests(unittest.TestCase):
    topics = (words.LINKS, words.DOUBLE)

    def test_no_length_giveaways_or_duplicate_prompts(self):
        prompts = [quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS]
        for q in words.QUESTIONS:
            choices = [q["answer"], *q["incorrect_answers"]]
            self.assertEqual(len(set(choices)), 4)
            self.assertEqual({len(s) for s in choices}, {len(q["answer"])}, q)
            self.assertIn(f'{len(q["answer"])}-letter', q["question"])
            self.assertIn(q["answer"], q["explanation"].lower())
            self.assertEqual(prompts.count(quiz._prompt_key(q["question"])), 1)
            self.assertNotIn(q, catalogue.DAILY_QUESTIONS)

    def test_three_full_mixed_games_then_exhaustion(self):
        seen = set()
        for _ in range(3):
            cards = mix.draw(list(self.topics), 24, excluded_signatures=seen)
            for topic in self.topics:
                self.assertEqual(sum(q["category"] == topic for q in cards), 12)
            signatures = quiz._room_origin_signatures(cards)
            self.assertFalse(signatures & seen)
            seen.update(signatures)
        self.assertEqual(mix.draw(list(self.topics), 24, excluded_signatures=seen), [])

    def test_each_level_is_a_full_round(self):
        for topic in self.topics:
            self.assertIn(topic, quiz.topic_names())
            for level in words.LEVELS:
                deck = quiz.get_questions(topic, 100, difficulty=level)
                self.assertEqual(len(deck), 12)
                self.assertTrue(all(q["difficulty"] == level for q in deck))
