"""Guest room: 429 copy shows the Retry-After wait, no vague failure copy (#2279 lane H2)."""
import shutil
import subprocess

import pytest

import js_slice
import portal

SCRIPT = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _node(source):
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    subprocess.run(["node", "-"], input=source, check=True, text=True, timeout=30)


def test_post_429_is_route_aware_and_shows_retry_after():
    helpers = SCRIPT[SCRIPT.index("function retryAfterSeconds"):SCRIPT.index("let csrf=")]
    post = js_slice.functions(SCRIPT, "post", "postWhenAllowed", "postMagnetStream")
    harness = r"""
const assert=require("node:assert/strict");
let rateDelayUntil=0,stalePage=false,csrf="c",clientHeaders={};
function showUpdateNotice(){}
let reply;
globalThis.fetch=async()=>reply;
""" + helpers + post + r"""
(async()=>{
  reply={status:429,ok:false,headers:{get:()=>"7"},json:async()=>({})};
  await assert.rejects(post("/api/action",{}),e=>e.message==="Too many controls at once. Try again in 7 s."&&e.retryAfter===7);
  assert.ok(rateDelayUntil>Date.now()+5000);
  await assert.rejects(post("/api/profile",{}),e=>e.message==="Too many requests at once. Try again in 7 s.");
  reply={status:429,ok:false,headers:{get:()=>"99999"},json:async()=>({})};
  await assert.rejects(post("/api/action",{}),e=>e.retryAfter===60);
  reply={status:500,ok:false,headers:{get:()=>null},json:async()=>({})};
  await assert.rejects(post("/api/action",{}),e=>!/Request failed/.test(e.message)&&/try again/.test(e.message));
  stalePage=true;
  await assert.rejects(post("/api/action",{}),e=>/Reload it/.test(e.message));
})().catch(e=>{console.error(e);process.exit(1)});
"""
    _node(harness)


def test_pin_required_hint_no_longer_says_pin_is_optional():
    assert 'else $("loginHint").textContent="Your device must be on the same Wi-Fi. Joining needs the House PIN."' in SCRIPT


def test_banned_vague_phrases_are_gone_from_guest_script():
    assert '"Request failed"' not in SCRIPT
    assert '"Reload required"' not in SCRIPT
    assert "Retrying shortly" not in SCRIPT.split("function retryAfterSeconds")[1].split("function waitCopy")[0]
