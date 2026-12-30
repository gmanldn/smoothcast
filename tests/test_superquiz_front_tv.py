"""Home casting goes straight to screen choice after setup. New decks stay distinct."""
from collections import Counter
import json
import os
import re
import shutil
import subprocess
import unittest
from unittest.mock import patch

import superquiz_catalogue as catalogue
import superquiz_everyday as everyday
import superquiz_page_script_b as home
import superquiz_page_script_c as party
import superquiz_questions as quiz


def keywords(prompt):
    stop = set("the and which what this that with from into name for are when you your its how".split())
    return set(re.findall(r"\w{3,}", prompt.casefold())) - stop


class FrontTV(unittest.TestCase):
    def test_card_quality(self):
        prompts = Counter(quiz._prompt_key(q["question"]) for q in catalogue.QUESTIONS)
        for card in everyday.QUESTIONS:
            question = card["question"]
            self.assertEqual(prompts[quiz._prompt_key(question)], 1)
            self.assertNotIn(card, catalogue.DAILY_QUESTIONS)
            self.assertTrue(card["explanation"].strip())
            choices = [card["answer"], *card["incorrect_answers"]]
            self.assertEqual(len({c.strip().casefold() for c in choices if c.strip()}), 4)
            self.assertNotIn(card["answer"].casefold(), question.casefold())
            words = keywords(question)
            for other in catalogue.QUESTIONS:
                if other is card or other["answer"].casefold() != card["answer"].casefold():
                    continue
                previous = keywords(other["question"])
                overlap = len(words & previous)
                if overlap >= 3:
                    self.assertLess(overlap / min(len(words), len(previous)), 0.7, (question, other["question"]))

    def test_world_flavours_is_deeper_and_names_its_source(self):
        levels = Counter(q["difficulty"] for q in everyday.QUESTIONS if q["category"] == "World Flavours")
        self.assertEqual(levels, {"easy": 20, "medium": 20, "hard": 20})
        lines = [line for line in everyday._FOOD_HERITAGE.splitlines() if line and not line.startswith("#")]
        for line in lines:
            self.assertRegex(line, r"^([^|]+\|){6}\d{5}$")   # question, four choices, explanation, UNESCO entry

    def test_everyday_skills_is_deeper_and_names_its_sources(self):
        levels = Counter(q["difficulty"] for q in everyday.QUESTIONS if q["category"] == "Everyday Skills")
        self.assertEqual(levels, {"easy": 20, "medium": 20, "hard": 20})
        for line in everyday._SKILLS.splitlines():
            if line and not line.startswith("#"):
                self.assertRegex(line, r"^([^|]+\|){6}[^|]+$")   # question, four choices, explanation, source

    @patch.dict(os.environ, SMOOTHCAST_SUPERQUIZ_ONLINE="off")
    def test_three_rounds_without_repeats(self):
        for topic in ("Everyday Skills", "World Flavours"):
            self.assertIn(topic, quiz.topic_names())
            seen = set()
            for level in ("easy", "medium", "hard"):
                deck = quiz.get_questions(topic, 10, difficulty=level, excluded_signatures=seen)
                self.assertEqual({(q["category"], q["difficulty"]) for q in deck}, {(topic, level)})
                seen.update(quiz._room_origin_signatures(deck))
            self.assertEqual(len(seen), 30)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_host_shortcut_opens_cast_once(self):
        page = home.PART
        script = party.PART
        harness = """
const buttons=[], h=(tag,props)=>{buttons.push(props);return props};
const noop=()=>{}, needName=f=>f(), sfx={tap:noop}, sheet=noop, closeSheet=noop, topicPicker=noop;
const store={get:()=>({}),set:noop},STYLES=[],PARTY_LENGTHS=[],PARTY_CLOCKS=[],READ_TIMES=[];
const chipGroup=noop,toggle=noop,profile={name:"Uma"},api=async()=>({code:"ABCDEF"});
let seat,opened=0;const enterRoom=s=>{seat=s},tvSheet=()=>opened++;
"""
        start = page.index('h("div", {class: "stack"},', page.index('h("section", {class: "hero"}'))
        harness += page[start:page.index('h("button", {class: "who"', start)].rstrip().rstrip(",") + ";\n"
        harness += script[script.index("let castLobby"):script.index("async function joinRoom")]
        harness += "function lobby(host) {" + script[script.index("    if (host && castLobby"):script.index("  // ---- a question")]
        harness += """
(async()=>{
 const opens=[], spectator=buttons.filter(b=>b.href).map(b=>[b.href,b.target,b.rel]);
 buttons.find(b=>b.text==="📺 Cast to TV").onclick();
 await buttons.find(b=>b.text==="Open room & choose TV").onclick();
 lobby(false);opens.push(opened);
 lobby(true);opens.push(opened);lobby(true);opens.push(opened);
 hostSheet({type:"click"});
 await buttons.find(b=>b.text==="Open the room").onclick();
 lobby(true);opens.push(opened);
 console.log(JSON.stringify({opens,spectator,seat}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        done = subprocess.run(["node", "-e", harness], check=True, timeout=10, capture_output=True, encoding="utf-8")
        seen = json.loads(done.stdout)
        # Guest lobby, host lobby, repainted lobby, then an ordinary room that was never asked to cast.
        self.assertEqual(seen["opens"], [0, 1, 1, 1])
        self.assertEqual(seen["spectator"], [["/superquiz/tv", "_blank", "noopener noreferrer"]])
        self.assertEqual(seen["seat"]["code"], "ABCDEF")
