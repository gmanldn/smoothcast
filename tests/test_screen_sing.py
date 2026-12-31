"""How singing is judged on ``/screen``: octaves, near notes, late starts, the loudspeaker, the delay (#9598)."""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_screen_sing

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")

SETUP = r"""
const assert=require("node:assert/strict");
// Two sung lines with three seconds of music between them: A3 for two seconds, then C4.
const hop=.02,hz=[];for(let i=0;i<500;i++)hz.push(i>=50&&i<150?220:i>=300&&i<400?261.63:0);
const melody={hop,hz},lines=[{t:1,text:"one"},{t:3,text:""},{t:6,text:"two",end:8}],rows=singLines(lines,0,melody);
function sing(voice,{rows:judged=rows,shift=0,every=1}={}){
  const marks=new Int8Array(hz.length).fill(-1);
  for(let k=0;k<hz.length;k+=every)singMark(marks,melody,Math.max(0,k-every+1),k,voice(k*hop,hz[k]),shift);
  return singScore(judged,marks,melody);
}
"""


def node(checks: str) -> None:
    script = portal_screen_sing.SCRIPT
    functions = script[script.index("const SING_"):script.index("(()=>{")]
    result = subprocess.run(["node", "-e", functions + SETUP + checks], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_the_melody_is_scored_per_line_in_any_octave_and_music_counts_for_nothing():
    node(r"""
assert.deepEqual(sing((t,want)=>want),{lines:[{text:"one",percent:100},{text:"two",percent:100}],percent:100});
for(const octave of [.25,.5,2])assert.equal(sing((t,want)=>want*octave).percent,100);
// Humming through the music between the lines neither helps nor hurts.
assert.equal(sing((t,want)=>want||330).percent,100);
assert.equal(sing(()=>0).percent,0);
assert.deepEqual(sing((t,want)=>t<4?want:0).lines.map(line=>line.percent),[100,0]);
""")


def test_nearly_right_counts_and_another_note_does_not():
    node(r"""
const off=cents=>sing((t,want)=>want*2**(cents/1200)).percent;
assert.equal(off(60),100);assert.equal(off(-60),100);
assert.equal(off(150),0);assert.equal(off(-300),0);
assert.equal(sing((t,want)=>want*2**(3/12),{shift:3}).percent,100);
assert.equal(sing((t,want)=>want,{shift:3}).percent,0);
""")


def test_breaths_and_slow_browsers_do_not_cost_points_but_half_a_line_does():
    node(r"""
assert.equal(sing((t,want)=>Math.round(t/hop)%25<5?0:want).percent,100);
assert.equal(sing((t,want)=>want,{every:5}).percent,100);
const half=sing((t,want)=>t<2?want:0).lines[0].percent;
assert.ok(half>45&&half<60,String(half));
""")


def test_a_line_with_no_melody_or_joined_half_way_is_not_judged():
    node(r"""
const spoken=singLines([...lines,{t:8.5,text:"spoken"}],0,melody);
assert.equal(sing((t,want)=>want,{rows:spoken}).lines[2].percent,null);
const marks=new Int8Array(hz.length).fill(-1);
for(let k=120;k<200;k++)singMark(marks,melody,k,k,hz[k],0);
assert.deepEqual(singScore(rows,marks,melody),{lines:[{text:"one",percent:null},{text:"two",percent:null}],percent:null});
""")


def test_lines_follow_the_timing_the_person_set():
    node(r"""
const later=singLines(lines,.5,melody);
assert.equal(later[0].from-rows[0].from,25);
assert.equal(rows.length,2);assert.ok(rows.every(row=>row.notes>=95));
""")


def test_the_loudspeaker_is_told_from_a_singer():
    node(r"""
const leak=singLeak();
assert.equal(leak.only(.001,.3),false);
for(let i=0;i<90;i++)leak.learn(.5,0);
for(let i=0;i<49;i++)leak.learn(.03,.3);
assert.equal(leak.share(),null);
for(let i=0;i<120;i++)leak.learn(.03+.002*(i%5),.3);
assert.ok(leak.only(.035,.3));assert.ok(leak.only(.01,.1));
assert.equal(leak.only(.2,.3),false);assert.equal(leak.only(.02,0),false);
// Somebody who hums between the lines is not taken for the loudspeaker, and does not undo what is known.
const known=leak.share(),hums=singLeak();
for(let i=0;i<200;i++)for(const one of [leak,hums])one.learn(i%40<22?.2+.001*(i%7):.03,.3);
assert.ok(Math.abs(leak.share()-known)<.02);
assert.ok(hums.only(.03,.3));assert.equal(hums.only(.2,.3),false);
const headphones=singLeak();
for(let i=0;i<60;i++)headphones.learn(0,.3);
assert.equal(headphones.share(),0);assert.equal(headphones.only(0,.3),false);
""")


def test_the_delay_is_found_from_the_clicks_that_were_heard():
    node(r"""
const played=[.3,1,1.8,2.45,3.25];
const recording=(delay,gone=[],extra=[])=>{
  const levels=[],times=[],loud=played.filter((_,i)=>!gone.includes(i)).map(t=>t+delay).concat(extra);
  for(let t=-.2;t<4.4;t+=.001){times.push(t);const near=loud.some(at=>t>=at&&t<at+.015);levels.push(near?.2:.002)}
  return singDelay(played,singOnsets(levels,times,.002));
};
for(const delay of [.02,.14,.38])assert.ok(Math.abs(recording(delay)-delay)<.003);
assert.ok(Math.abs(recording(.14,[1,3],[.62])-.14)<.003);
assert.equal(recording(.14,[0,1,2]),null);
assert.equal(singDelay(played,[]),null);
assert.deepEqual(singOnsets([.001,.002,.001],[0,.001,.002],.001),[]);
""")
