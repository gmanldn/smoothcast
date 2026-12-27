"""Exercise the SuperQuiz Solo 100 and results logic with Node (#9674)."""
import shutil
import subprocess

import pytest

from superquiz_page_script_b import PART


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_solo_100_and_topic_results():
    def slice_between(start, end):
        return PART[PART.index(start):PART.index(end, PART.index(start))]

    script = "\n".join((
        slice_between("const LENGTHS =", "const LEVELS ="),
        slice_between("function topicBreakdown(", "function setupSheet("),
        slice_between("async function fetchDeck(", "async function startDaily("),
    ))
    assert 'table ? LENGTHS.slice(0, 3) : LENGTHS' in PART
    assert 'board, topics, review,' in PART
    assert 'topicBreakdown(g.log).map' in PART
    harness = r"""
const assert = require("node:assert/strict");
assert.deepEqual(LENGTHS.map(row => row[0]), [5, 10, 20, 50, 100]);
assert.deepEqual(LENGTHS.slice(0, 3).map(row => row[0]), [5, 10, 20]);
const item = (category, right, skipped = false) => ({q: {category}, right, skipped});
assert.deepEqual(topicBreakdown([
  item("History", true), item("History", false), item("Science", false, true),
  item("Science", false), item("Music", true), item("", true),
]), [
  {name:"Science", correct:0, total:2}, {name:"History", correct:1, total:2},
  {name:"General", correct:1, total:1}, {name:"Music", correct:1, total:1},
]);
assert.deepEqual(topicBreakdown([]), []);
const clamp = (v, low, high) => Math.min(high, Math.max(low, v));
const seen = ["old\u241fanswer\u241fhistory"];
const recentSeen = history => history;
const stored = {seen, lastOpening:"old"};
const store = {get:(k, fallback) => stored[k] ?? fallback, set:(k,v) => {stored[k]=v;}};
const notices = [];
const toast = text => notices.push(text);
let response = Array.from({length:100}, (_, i) => ({question:"Q"+i, answer:"A"}));
const requests = [];
const api = async (method, path, body) => {
  requests.push({method,path,body}); return {questions:response};
};
(async () => {
  assert.equal((await fetchDeck("",100,"mixed")).length,100);
  assert.deepEqual(requests[0], {method:"POST",path:"/questions",body:{
    count:100, category:null, difficulty:"mixed", exclude_questions:seen,last_opening:"old"}});
  assert.equal(stored.lastOpening,"Q0");
  assert.equal(notices.length,0);
  response = [{question:"new",answer:"B"},{question:"bad"}];
  assert.equal((await fetchDeck("Science",100,"hard")).length,1);
  assert.equal(requests[1].body.category,"Science");
  assert.equal(requests[1].body.difficulty,"hard");
  assert.equal(requests[1].body.last_opening,"Q0");
  assert.match(notices[0], /Only 1 of 100 questions available/);
  response = [];
  await assert.rejects(fetchDeck("Science",100,"hard"),/No questions/);
  assert.equal(stored.lastOpening,"new");
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    result = subprocess.run(["node", "-e", script + harness], capture_output=True,
                            text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
