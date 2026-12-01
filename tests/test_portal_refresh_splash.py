"""Refresh splash timing, one-shot behavior and offline escape."""
import shutil
import subprocess

import pytest
import portal


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("navigation", ["reload", "navigate", "back_forward"])
def test_refresh_splash(navigation):
    script = portal._HTML.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert = require("node:assert/strict");
let now=0, next=0, routes=0;
const timers=new Map(), classes=new Set();
const nodes={scBoot:{hidden:false},login:{hidden:true},dashboard:{hidden:true},error:{textContent:""}};
const document={documentElement:{classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)}},getElementById:id=>nodes[id]};
const window={scBootRoute:()=>routes++};
const performance={now:()=>now,getEntriesByType:()=>[{type:process.argv[2]}]};
function setTimeout(fn,ms){const id=++next;timers.set(id,{fn,at:now+ms});return id}
function clearTimeout(id){timers.delete(id)}
function tick(at){while(true){const due=[...timers].filter(([,t])=>t.at<=at).sort((a,b)=>a[1].at-b[1].at)[0];if(!due)break;now=due[1].at;timers.delete(due[0]);due[1].fn()}now=at}
"""
    scenario = r"""
if(process.argv[2]!=="reload"){
  assert.equal(classes.size,0);assert.equal(timers.size,0);assert.equal(window.scBootReady,undefined);
}else{
  assert(classes.has("sc-boot"));assert(window.scBootPending());
  tick(200);window.scBootReady();window.scBootReady();
  tick(999);assert(classes.has("sc-boot"));
  tick(1000);assert.equal(classes.size,0);assert(nodes.scBoot.hidden);assert.equal(routes,1);
  window.scBootReady();tick(9000);assert.equal(routes,1);assert.equal(timers.size,0);
}
"""
    subprocess.run(["node", "-", navigation], input=harness + script + scenario,
                   text=True, check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_refresh_splash_watchdog():
    script = portal._HTML.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
const window={}, performance={now:()=>0,getEntriesByType:()=>[{type:"reload"}]};
let active=false, watchdog;
const nodes={scBoot:{hidden:false},login:{hidden:true},dashboard:{hidden:true},error:{textContent:""}};
const document={documentElement:{classList:{add:()=>active=true,remove:()=>active=false}},getElementById:id=>nodes[id]};
function setTimeout(fn,ms){assert.equal(ms,8000);watchdog=fn;return 1}
function clearTimeout(){}
"""
    scenario = r"""
assert(active);watchdog();assert(!active);assert(nodes.scBoot.hidden);
assert(!nodes.login.hidden);assert(nodes.error.textContent.includes("Reload"));
assert(!window.scBootPending());
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=10)
