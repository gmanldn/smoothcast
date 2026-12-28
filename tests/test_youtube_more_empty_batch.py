"""#9510: a batch of only live or upcoming videos keeps More on the page while YouTube has further rows."""
from __future__ import annotations

import subprocess
import shutil

import pytest

from portal_page_js import JS
from test_find_clear_empties_results import HARNESS

CHECKS = r"""
const answers=[],asked=[];
answer=async(path,body)=>{asked.push(body);return answers.shift()};
const input=$("findInput"),more=$("youtubeMore"),status=$("youtubeSearchStatus"),rows=()=>$("youtubeResults").children.length;
const video=id=>({id:id.padEnd(11,"x"),title:id}),settle=async()=>{await tick();await tick()};
(async()=>{
  input.value="radio";
  answers.push({results:[],more:true},{results:[],more:true},{results:[video("one")],more:true},{results:[],more:true},{results:[],more:false});
  $("youtubeSearch").click();await settle();
  assert.equal(rows(),0);
  assert.equal(more.hidden,false,"an empty first batch still offers More");
  assert.equal(more.disabled,false);
  assert.match(status.textContent,/live and upcoming streams are left out/);
  assert.doesNotMatch(status.textContent,/No YouTube videos found/);
  more.click();await settle();
  assert.equal(more.hidden,false,"and so does an empty second batch");
  more.click();await settle();
  assert.equal(rows(),1);assert.equal(more.hidden,false);
  more.click();await settle();
  assert.equal(rows(),1,"an empty batch after some rows keeps them");assert.equal(more.hidden,false);
  more.click();await settle();
  assert.equal(more.hidden,true,"More goes once YouTube has nothing further");
  assert.deepEqual(asked,[{q:"radio"},...[10,20,30,40].map(offset=>({q:"radio",offset}))]);
  answers.push({results:[],more:false});
  $("youtubeSearch").click();await settle();
  assert.equal(more.hidden,true);
  assert.equal(status.textContent,"No YouTube videos found.");
})().catch(error=>{console.error(error);process.exitCode=1});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_more_stays_until_youtube_has_no_further_rows():
    start = JS.index('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch")')
    end = JS.index('(()=>{\n  const input=$("findInput"),button=$("magnetSearch")', start)
    harness = HARNESS.replace('const post=async()=>({results:[{id:"abcdefghijk",title:"Sintel clip"}]});',
                              "let answer;const post=(...call)=>answer(...call);")
    assert "let answer;" in harness
    done = subprocess.run(["node", "-"], input=harness + JS[start:end] + "{" + CHECKS + "}",
                          text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
