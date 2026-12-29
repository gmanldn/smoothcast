"""Offline balance, translation integrity, rematches and scoring feedback."""
import collections
import json
import os
import random
import re
import shutil
import subprocess
import unittest
from unittest.mock import patch

import superquiz_catalogue as catalogue
import superquiz_connections as connections
import superquiz_languages as languages
import superquiz_page_script_a as page
import superquiz_page_script_b as game
import superquiz_providers as providers
import superquiz_questions as quiz


@patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
class Breadth(unittest.TestCase):
    def test_catalogue(self):
        cards = languages.QUESTIONS + connections.QUESTIONS
        counts = collections.Counter(quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS)
        for q in cards:
            self.assertEqual(counts[quiz._prompt_key(q["question"])], 1)
            self.assertEqual(len({q["answer"], *q["incorrect_answers"]}), 4)
            self.assertTrue(q["explanation"])
        self.assertTrue({q["category"] for q in cards}.isdisjoint(q["category"] for q in catalogue.DAILY_QUESTIONS))
        icons = page.PART.split("const TOPIC_EMOJI = {")[1].split("};")[0]
        emoji = dict(re.findall(r'"([^"]+)": "([^"]+)"', icons))
        self.assertEqual(len(emoji), len(set(emoji.values())))
        self.assertTrue(set(quiz.topic_names()) <= emoji.keys())

    def test_rotates_families_then_topics(self):
        family = {n: group for group, names in providers.GROUPS for n in names}
        self.assertTrue(set(quiz.topic_names()) <= family.keys())
        seen = set()
        for _ in range(5):
            cards = quiz.get_questions(None, 100, excluded_signatures=seen)
            totals = collections.Counter(family[q["category"]] for q in cards)
            self.assertEqual(len(totals), len(providers.GROUPS))
            self.assertLessEqual(max(totals.values()) - min(totals.values()), 1)
            seen.update(quiz._room_origin_signatures(cards))
        self.assertEqual(len(seen), 500)

    def test_each_language(self):
        for name, row in languages.WORDS.items():
            terms = row.replace("|", "").split()
            self.assertEqual(len(set(terms)), 36)
            deck = quiz.get_questions(name, 36)
            self.assertEqual(len({languages.CONCEPT[q["question"]] for q in deck}), 36)
            typed = quiz._room_question_batch(deck, ["short_answer"])
            for q, original in zip(typed, deck):
                if original["difficulty"] == "medium":
                    self.assertIn(q["answer"] + " · " + original["answer"], q["question"])
                elif original["difficulty"] == "hard":
                    self.assertIn("‘and’", q["question"])
                    pairs = [s.split(" and ") for s in [original["answer"], *original["incorrect_answers"]]]
                    self.assertEqual([len(set(col)) for col in zip(*pairs)], [2, 2])
            translations = dict(zip(terms, languages.ENGLISH.replace("|", "").split()))
            for card in languages.extra(name, 90, rng=random.Random(2)):
                prompt, given = card["question"].split(". English in no particular order: ")
                meanings = {translations[word] for word in prompt.split(" · ")[1].split(", ")}
                self.assertEqual(meanings - set(given.split(".")[0].split(", ")), {card["answer"]})
                self.assertTrue(meanings.isdisjoint(card["incorrect_answers"]))

    def test_long_language_rematches(self):
        seen = set()
        for _ in range(10):
            cards = quiz.get_questions("Japanese", 100, excluded_signatures=seen)
            self.assertEqual(len(quiz._room_origin_signatures(cards) - seen), 100)
            seen.update(quiz._room_origin_signatures(cards))

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_badges(self):
        code = game.PART[game.PART.index("function roundBadges"):game.PART.index("function missedDeck")]
        code += """
const log = Array.from("ABCDE", category => ({right:true, q:{category}}));
const miss = {right:false,q:{}};
console.log(JSON.stringify([
  roundBadges(log,"sprint"), roundBadges(log,"practice"), roundBadges(log.slice(1),"sprint"),
  roundBadges([miss,miss,...log.slice(1)],"solo"), roundBadges([miss,...log.slice(1)],"sprint")]));
"""
        done = subprocess.run(["node", "-e", code], check=True, timeout=10, capture_output=True, encoding="utf-8")
        self.assertEqual(json.loads(done.stdout), [
            ["🌍 All-rounder · 5 topics correct", "⚡ Perfect sprint"], [], [],
            ["🔥 Comeback · last three correct"], []])
