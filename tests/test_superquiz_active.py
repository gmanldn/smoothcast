"""Active refills use the shared gate. Puzzle fallback honours history and difficulty."""
import os
import unittest
from unittest.mock import patch

import superquiz_bank as bank
import superquiz_party as party
import superquiz_providers as providers
import superquiz_questions as quiz


class ActiveTests(unittest.TestCase):
    @patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="on")
    def test_full_bank_keeps_rotating_only_during_play(self):
        clock, jobs, requests = [0], [], []

        def fetch(topic, count, get):
            get("https://opentdb.com/api.php")
            return []

        lane = providers.Lane("mock", "Mock", "opentdb.com", fetch, 1)
        pool = bank.Bank(clock=lambda: clock[0], get_json=lambda url, deadline: requests.append(url),
                         spawn=lambda job: jobs.append(job) or True, lanes=(lane,))
        pool.add([dict(party.QUESTIONS[0], question=f"Question {i}?") for i in range(bank.CAP)])
        self.assertTrue(pool.request_refill())
        jobs.pop()()
        clock[0] = 89
        self.assertFalse(pool.request_refill(playing=True))
        clock[0] = 90
        self.assertFalse(pool.request_refill())
        self.assertEqual(sum(pool.request_refill(playing=True) for _ in range(30)), 1)
        clock[0] += 120
        self.assertFalse(pool.request_refill(playing=True))
        jobs.pop()()
        pool.set_online(False)
        self.assertFalse(pool.request_refill(playing=True))
        self.assertEqual(len(requests), 2)

    @patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
    def test_long_ladder_and_room_rematch(self):
        seen = quiz._room_origin_signatures(party.QUESTIONS)
        for level in party.LEVELS:
            deck = quiz.get_questions(party.LADDER, 100, difficulty=level, excluded_signatures=seen)
            self.assertEqual({q["difficulty"] for q in deck}, {level})
            self.assertEqual(len(quiz._room_origin_signatures(deck) - seen), 100)
            seen.update(quiz._room_origin_signatures(deck))
        room = quiz.gather_questions(party.LADDER, 100, seen)
        self.assertEqual(len(quiz._room_origin_signatures(room) - seen), 100)
        for q in room:
            self.assertEqual(len(set([q["answer"], *q["incorrect_answers"]])), 4)
            self.assertIn(q["answer"], q["explanation"])
