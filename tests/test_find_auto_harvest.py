"""One submission keeps harvesting by itself, bounded and cancellable (Refs #9183 #9521)."""
import shutil
import subprocess

import pytest

import find_query
import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_further_passes_are_automatic_bounded_and_cancelled_by_a_new_search():
    js = portal_page_js.JS
    start = js.index("  const harvestPauseMs=")
    helper = js[start:js.index("  const magnetResultLimit=", start)]
    harness = r"""
const assert=require("node:assert/strict");
let generation=1,csrf="s",busy=false,pending=null,drains=0;
const document={hidden:false};
const timers=[],setTimeout=fn=>timers.push(fn),drain=async()=>{drains++};
""" + helper + r"""
const job={q:"open film",session:"s",generation:1};
const run=()=>{const fn=timers.shift();if(fn)fn()};
harvestOn(job,{});run();                       // the first answer always asks once more
assert.equal(pending.pass,1);assert.equal(drains,1);
const more={harvest:{more:true,progress:true}};
pending=null;harvestOn({...job,pass:1},more);run();assert.equal(pending.pass,2);
harvestOn({...job,pass:2},{harvest:{more:false,progress:true}});
assert.equal(timers.length,0);                 // exhausted
pending=null;harvestOn({...job,pass:500},more);run();assert.equal(pending.pass,501);  // no page cap
// A cooldown (no progress) or a refused pass (no harvest at all) is retried, a bounded number of times.
for(const response of [{harvest:{more:true,progress:false}},{}]){
  let next={...job,pass:1},tries=0;
  for(;;){pending=null;if(!harvestOn(next,response))break;run();next=pending;tries++}
  assert.equal(tries,harvestRetryLimit);
}
pending=null;document.hidden=true;harvestOn(job,{});run();
assert.equal(pending,null);assert.equal(timers.length,1);      // a hidden tab waits
document.hidden=false;run();assert.equal(pending.pass,1);       // and resumes when shown
assert.equal(harvestOn({...job,pass:harvestPassLimit},more),false);
pending=null;harvestOn(job,{});generation=2;run();assert.equal(pending,null);  // a new search wins
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_only_a_further_pass_sends_the_server_continuation_flag():
    js = portal_page_js.JS
    start = js.index("async function postMagnetStream(")
    helper = js[start:js.index("const keepScreenOn=", start)]
    harness = r"""
const assert=require("node:assert/strict");
const stalePage=false,csrf="fixture",clientHeaders={},bodies=[];
const payload=new TextEncoder().encode('event: final\ndata: {"results":[]}\n\nevent: done\ndata: {}\n\n');
const fetch=async(url,options)=>{bodies.push(JSON.parse(options.body));
  return {ok:true,body:{getReader:()=>({read:async()=>({value:payload,done:true})})}}};
""" + helper + r"""
(async()=>{
  await postMagnetStream({q:"open film"},undefined,()=>{},false);
  await postMagnetStream({q:"open film"},undefined,()=>{},true);
  assert.deepEqual(bodies,[{q:"open film"},{q:"open film",more:true}]);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_the_coverage_note_says_resting_and_counts_oversize_torrents():
    js = portal_page_js.JS
    start = js.index("  function coverageNote(response){")
    helper = js[start:js.index("  // #8070: identified-kind chip", start)]
    harness = r"""
const assert=require("node:assert/strict");
""" + helper + r"""
const note=coverageNote({unavailable_sources:["archive"],harvest:{sources:{archive:"cooling"},too_large:2}});
assert.match(note,/Internet Archive resting after errors/);
assert.doesNotMatch(note,/unavailable/);
assert.match(note,/2 torrents over the 2 GiB download limit/);
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_a_failed_first_answer_continues_by_itself_without_another_search_rows():
    js = portal_page_js.JS
    failed = js[js.index('paintMagnetSummary((kept.count?kept.count+" magnet "'):]
    failed = failed[:failed.index("finally{activeMagnetController=null")]
    assert "[429,502,503,504].includes(err?.status)" in failed
    assert "harvestOn({...job,pass:1,idle:0},{})" in failed
    assert "shownResults=[]" in failed


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_titles_sharing_no_search_word_are_listed_below_those_that_do():
    js = portal_page_js.JS
    start = js.index("      const ranks=response.title_matches&&")
    helper = js[start:js.index("      const active=document.activeElement", start)]
    harness = r"""
const assert=require("node:assert/strict");
const job={q:"Sintel film"},seedRank=r=>r.seeds||0,boundedMagnetRows=r=>r.results;
const response={results:[{id:"a",title:"Free Culture and Open Animation",seeds:9},
  {id:"b",title:"Sintel subtitles"}],title_matches:{a:0,b:0}};
""" + helper + r"""
assert.deepEqual(results.map(r=>r.id),["b","a"]);
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    ordered = sorted(["Open Culture", "Sintel subtitles", "Sintel film"],
                     key=lambda title: find_query.title_order("Sintel film", title))
    assert ordered == ["Sintel film", "Sintel subtitles", "Open Culture"]
