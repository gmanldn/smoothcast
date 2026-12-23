"""Two browser clients share one source clock (#2071), under node, no browser.

A synthetic server timeline emits snapshots with ``snapshot_age_ms``; each
client projects them with the page's own ``projectPosition``. Clients that
joined at different times, reconnected, or saw pause/buffering must agree
within the transit delay, never jump on a consistent resnapshot, and never
advance while paused or buffering.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal

FUNCTION = next(line for line in portal._HTML.splitlines() if line.startswith("function projectPosition("))

SCRIPT = FUNCTION + r"""
const assert=require("node:assert/strict");
// Server truth: plays from 100 s at wall 0; paused 10-14 s; buffering 20-22 s; plays on.
const truth=t=>t<10000?100+t/1000:t<14000?110:t<20000?110+(t-14000)/1000:t<22000?116:116+(t-22000)/1000;
const stateAt=t=>t<10000?"PLAYING":t<14000?"PAUSED":t<20000?"PLAYING":t<22000?"BUFFERING":"PLAYING";
// Snapshot sampled on the server at `sample`, sent at `send`, arriving at `arrive`.
const snap=(sample,send)=>({state:stateAt(sample),position:truth(sample),duration:3600,session_id:"s1",
  rate:1,snapshot_age_ms:send-sample});
class Client{
  constructor(){this.s=null;this.at=0;this.age=0}
  receive(sample,send,arrive){this.s=snap(sample,send);this.age=this.s.snapshot_age_ms;this.at=arrive}
  at_(now){return projectPosition(this.s,this.age,now-this.at)}
}
const a=new Client(),b=new Client();
a.receive(0,0,40);               // client A: 40 ms transit
b.receive(0,0,180);              // client B joined later path, 180 ms transit
for(let t=500;t<9900;t+=250){
  assert.ok(Math.abs(a.at_(t)-b.at_(t))<=0.2,"clients agree while playing");
  assert.ok(Math.abs(a.at_(t)-truth(t))<=0.05+0.04);
  assert.ok(b.at_(t)-b.at_(t-250)>0.2,"advances smoothly");
}
// pause frame at 10 s: both freeze
a.receive(10000,10000,10040);b.receive(10000,10000,10180);
for(let t=10300;t<14000;t+=300){assert.equal(a.at_(t),110);assert.equal(b.at_(t),110)}
// resume at 14 s
a.receive(14000,14000,14040);b.receive(14000,14000,14180);
// reconnect: B takes a fresh consistent snapshot mid-play; no jump beyond transit
const before=b.at_(16000);
b.receive(15990,16000,16010);
assert.ok(Math.abs(b.at_(16000)-before)<=0.25,"reconnect does not jump");
// buffering freezes both
a.receive(20000,20000,20040);b.receive(20000,20000,20180);
for(let t=20300;t<22000;t+=300){assert.equal(a.at_(t),116);assert.equal(b.at_(t),116)}
// source change: new session restarts at 0 on both clients
for(const c of [a,b]){c.s={state:"PLAYING",position:0,duration:900,session_id:"s2",rate:1,snapshot_age_ms:0};c.age=0;c.at=30000}
assert.equal(a.at_(30000),0);assert.equal(b.at_(30000),0);
assert.ok(Math.abs(a.at_(31000)-1)<1e-9&&Math.abs(b.at_(31000)-1)<1e-9);
// a missing/invalid position never manufactures a clock
assert.equal(projectPosition({state:"PLAYING",position:"x",duration:900},0,5000),0);
"""


def test_two_clients_advance_freeze_reconnect_and_switch_source_together():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(["node", "-e", SCRIPT], check=False, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr
