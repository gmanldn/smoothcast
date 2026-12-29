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
const seen=[];
const h=(tag,props,...kids)=>({tag,props,kids});
for(const q of """ + json.dumps(cards) + """){
 const phone=quizClue(q,false), tv=quizClue(q,true);
 const choices=quizClue({...q,options:[q.answer,...q.incorrect_answers]},true);
 seen.push({label:phone.props["aria-label"], phone:phone.kids, tv:tv.kids, tags:[phone.tag,tv.tag],
   tiles:phone.kids[1].kids[0].map(tile=>tile.props.text),
   plain:quizClue({...q,type:"true_false"},true).kids, tilesBesideChoices:choices.kids[1]!==null});
}
console.log(JSON.stringify(seen));
"""
        done = subprocess.run(["node", "-e", script], check=True, timeout=10, capture_output=True, encoding="utf-8")
        seen = json.loads(done.stdout)
        self.assertEqual(len(seen), 3)
        for card, drawn in zip(cards, seen):
            parts = card["question"].split(" · ")[1:]
            self.assertEqual((drawn["label"], drawn["tags"]), (card["question"], ["h2", "h1"]))
            self.assertEqual(drawn["phone"], drawn["tv"])
            self.assertEqual(len(drawn["tiles"]), len(parts))
            if card["category"] == "Turn Tracker":
                arrows = {"Left": "↶ Left", "Right": "↷ Right", "About-face": "↺ 180°"}
                parts = [arrows.get(part, part) for part in parts]
            self.assertEqual(drawn["tiles"], parts)
            self.assertEqual(drawn["plain"], [card["question"]])
            # Four timeline answers already show every event, so the tiles would only repeat them.
            self.assertEqual(drawn["tilesBesideChoices"], card["category"] != "Time Shuffle")
