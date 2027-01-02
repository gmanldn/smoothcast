"""One Find submission, no manual continuation mode (Refs #9521)."""
import js_slice
import shutil
import subprocess

import pytest

import portal_page_js


def test_magnet_controller_has_no_secondary_search_action():
    js = portal_page_js.JS
    start = js.index("const progressRows=new Map()")
    end = js.index("// #591:", start)
    controller = js[start:end]
    assert "Keep searching all sources" not in controller
    assert "Stop searching" not in controller
    assert "request.more" not in controller
    assert "job.more" not in controller
    assert "paintMore(" not in controller
    assert "postMagnetStream(job.kind?" in controller
    assert "updateProgressRows(payload,current)" in controller
    assert "coverageNote(response)" in controller


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_normal_stream_posts_once_without_continuation_flag():
    js = portal_page_js.JS
    helper = js_slice.functions(js, "postMagnetStream")
    harness = r"""
const assert=require("node:assert/strict");
const stalePage=false,csrf="fixture",clientHeaders={};
const showUpdateNotice=()=>assert.fail("an answered search must not refresh the page");
const calls=[],seen=[];
const encode=new TextEncoder();
const payload=encode.encode(
  'event: source\ndata: {"results":[{"id":"fixture"}]}\n\n'+
  'event: final\ndata: {"results":[{"id":"fixture"}]}\n\n'+
  'event: done\ndata: {}\n\n');
const fetch=async(url,options)=>{
  calls.push([url,JSON.parse(options.body)]);
  return {ok:true,body:{getReader:()=>({read:async()=>({value:payload,done:true})})}};
};
""" + helper + r"""
(async()=>{
  const final=await postMagnetStream({q:"open film"},undefined,x=>seen.push(x));
  assert.deepEqual(calls,[["/api/search/magnets/stream",{q:"open film"}]]);
  assert.equal(seen.length,1);
  assert.deepEqual(final.results,seen[0].results);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
