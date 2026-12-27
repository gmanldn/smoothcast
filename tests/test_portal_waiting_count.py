"""The playing item stays in Up Next but is never counted as waiting."""
import shutil
import subprocess

import pytest

from portal_page_js import JS


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_playing_item_is_not_counted_as_waiting():
    code = JS[JS.index("function renderSharedQueue("):JS.index("function renderStreamHealth(")]
    start = JS.index("function renderGlanceQueue(")
    code += JS[start:JS.index("\n}\n", start) + 3]
    harness = """
const assert=require("node:assert/strict");
let queuePlayingId="a",label="";
const link={textContent:"",getAttribute:()=>label,setAttribute:(k,v)=>{label=v}};
const count={textContent:""},clear={},queueElement={dataset:{}},queueLimit=100;
let queueTotal=0;
const $=id=>id==="queueCount"?count:id==="clearQueue"?clear:link;
function renderQueue(){}
const waitingCopy=(queue,total)=>{renderSharedQueue({queue,queue_total:total,queue_playing_id:queuePlayingId});return count.textContent};
"""
    checks = """
const rows=[{id:"a",title:"Now"},{id:"b",title:"Next"},{id:"c",title:"Later"}];
assert.equal(waitingCopy(rows,3),"2 waiting");
renderGlanceQueue(rows,3);
assert.equal(link.textContent,"Next \u00b7 +1 more");
assert.match(label,/^Up Next: Next, 1 more waiting/);
queuePlayingId="a";
assert.equal(waitingCopy(rows.slice(0,1),1),"Nothing waiting");
assert.equal(link.textContent,"Nothing waiting");
queuePlayingId=null;
assert.equal(waitingCopy(rows,3),"3 waiting");
assert.equal(link.textContent,"Now \u00b7 +2 more");
"""
    subprocess.run(["node", "-"], input=harness + code + checks, text=True, check=True, timeout=30)
