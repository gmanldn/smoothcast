"""Check the answers independently of the shuffled display and room format."""
import collections
import json
import shutil
import subprocess
import unittest

import superquiz_catalogue as catalogue
import superquiz_clues
import superquiz_questions as quiz
import superquiz_visual as visual


class VisualRounds(unittest.TestCase):
    def test_distinct_and_balanced(self):
        counts = collections.Counter((q["category"], q["difficulty"]) for q in visual.QUESTIONS)
        self.assertEqual(len(counts), 9)
        self.assertEqual(set(counts.values()), {120})
        prompts = collections.Counter(quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS)
        daily = {q["question"] for q in catalogue.DAILY_QUESTIONS}
        for q in visual.QUESTIONS:
            self.assertEqual(prompts[quiz._prompt_key(q["question"])], 1)
            self.assertNotIn(q["question"], daily)
            self.assertEqual(len({q["answer"], *q["incorrect_answers"]}), 4)

    def test_answers(self):
        dates = {event: year for year, event in visual.EVENTS.items()}
        links = {name: set(items.split()) for level in visual.GROUPS for name, items in level}
        compass = ["North", "East", "South", "West"]
        seen = set()
        for q in visual.QUESTIONS:
            title, *parts = q["question"].split(" · ")
            if q["category"] == "Time Shuffle":
                self.assertNotIn(frozenset(parts), seen)
                seen.add(frozenset(parts))
                pick = min if "first" in title else max
                self.assertEqual(q["answer"], pick(parts, key=dates.get))
                typed = quiz._room_question_batch([q], ["short_answer"])[0]
                self.assertEqual(parts[int(typed["answer"]) - 1], q["answer"])
            elif q["category"] == "Link Three":
                self.assertEqual([k for k, pool in links.items() if set(parts) <= pool], [q["answer"]])
            else:
                start = compass.index(parts[0].split()[1])
                turns = parts.count("Right") - parts.count("Left") + 2 * parts.count("About-face")
                self.assertEqual(q["answer"], compass[(start + turns) % 4])

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_shared_layout(self):
        cards = [next(q for q in visual.QUESTIONS if q["category"] == topic)
                 for topic in ("Link Three", "Time Shuffle", "Turn Tracker")]
        script = superquiz_clues.SCRIPT + """
const assert = require("node:assert/strict");
const h=(tag,props,...kids)=>({tag,props,kids});
for(const q of """ + json.dumps(cards) + """){
 const phone=quizClue(q,false), tv=quizClue(q,true);
 assert.equal(phone.props["aria-label"],q.question);
 assert.deepEqual(phone.kids,tv.kids);
 assert.equal(phone.kids[1].kids[0].length,q.question.split(" · ").length-1);
 assert.equal(quizClue({...q,type:"true_false"},true).kids[0],q.question);
 if(q.category==="Time Shuffle")
   assert.equal(quizClue({...q,options:[q.answer,...q.incorrect_answers]},true).kids[1], null);
}
"""
        subprocess.run(["node", "-e", script], check=True, timeout=10)
