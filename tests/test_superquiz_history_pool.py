"""The page's short seen ids cover the whole pool, so nothing repeats before it is used up (#9865)."""
import json
import re
import shutil
import subprocess

import pytest

import portal_superquiz_http as superquiz
import superquiz_bank
import superquiz_deck
import superquiz_questions as questions
from superquiz_page_script_a import PART
from test_superquiz import call, rig  # noqa: F401  (fixture)


def signature(question):
    return questions._question_signature(question)


def test_whole_pool_is_dealt_before_any_question_repeats(rig, monkeypatch):  # noqa: F811
    banked = [{"question": f"Banked question {n}?", "answer": f"Answer {n}", "category": "History",
               "difficulty": "easy", "incorrect_answers": ["a", "b", "c"]} for n in range(2000)]
    monkeypatch.setattr(superquiz_bank.shared(), "all", lambda topic=None: [dict(q) for q in banked])
    monkeypatch.setattr(superquiz.limiter(), "allow", lambda *_: True)
    pool = {signature(q) for q in questions._pool(None, set())}
    assert len(pool) > 4000
    history, dealt = [], set()
    while not pool <= dealt:
        status, body, _ = call(rig, "POST", "/api/questions", {"count": 100, "exclude_questions": history})
        assert status == 200 and body["reused_count"] == 0
        fresh = {signature(q) for q in body["questions"]}
        assert len(fresh) == 100 and not fresh & dealt
        dealt |= fresh
        for q in body["questions"]:   # as the page remembers them: the id, else the full signature
            history.append(q.get("sid") or "\u241f".join(signature(q)))
    assert sum(len(entry) == 16 for entry in history) == len(pool)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_page_keeps_ids_for_the_largest_pool_beside_older_history():
    cap = int(re.search(r"const SEEN_ID_CAP = (\d+);", PART).group(1))
    largest = len(questions._load_local_question_catalog()) + superquiz_bank.CAP
    assert cap >= largest
    script = PART[PART.index("const SEEN_CAP ="):PART.index("// ---- sound:")]
    ids = [superquiz_deck.fingerprint((str(n),)) for n in range(largest)]
    old = [f"old question {n}\u241fanswer\u241fscience" for n in range(10)]
    harness = f"""
const input = {json.dumps([old, ids])};
const kept = recentSeen(input[0], input[1].map(sid => ({{sid, question: "q", answer: "a"}})));
process.stdout.write(JSON.stringify(kept));
"""
    result = subprocess.run(["node", "-"], input="const store={};\n" + script + harness,
                            capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == old + ids
    assert len(result.stdout.encode()) <= 640 * 1024 < superquiz.MAX_QUESTIONS_BODY
