"""Meter frame truth: no stale dynamics or fabricated stereo clip state (#9503)."""
from types import SimpleNamespace
import shutil
import subprocess

import pytest

import live_levels
import portal


def test_frame_series_preserves_independent_clip_latches_and_stops_at_gaps():
    def sample(left, right):
        return SimpleNamespace(out_l=-20, out_r=-20, out_peak=max(left, right),
                               out_peak_l=left, out_peak_r=right)

    sampler = live_levels.Sampler(live_levels.Meter())
    # Left clips, then both peaks fall; the left latch must still be present.
    sampler.monitor = SimpleNamespace(series=lambda *args: [
        sample(-0.5, -10), *[sample(-20, -20)] * 17, None, sample(-20, -0.5)])
    frames = sampler.frames(0.0)
    assert len(frames) == 18
    assert frames[0][9:] == [1, 0]
    assert frames[-1][2] < live_levels.CLIP_DB
    assert frames[-1][9:] == [1, 0]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_browser_meter_clears_old_reduction_and_expired_readings():
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helpers = script[script.index("function meterPercent"):script.index("function renderExternalCast")]
    harness = r"""
const assert=require("node:assert/strict");
let clock=0, timer=null, dynamics=null;
const performance={now:()=>clock};
function setTimeout(f){timer=f;return 1}
function clearTimeout(){timer=null}
const els={};
function $(id){return els[id]||(els[id]={hidden:true,style:{setProperty(k,v){this[k]=v}},
  classList:{toggle(k,v){this[k]=v}}})}
function monitorText(id,text){$(id).textContent=text}
const window={scAudioDynamics:d=>{dynamics=d}};
""" + helpers + r"""
const l={l:-20,r:-20,peak_l:-20,peak_r:-20,floor:-60,
  dynamics:{net_gain_db:3,gain_reduction_db:8,capabilities:{gain_reduction_db:true}},
  frames:[[-20,-20,-20,-20,1,-30,-30,10,4,1,0],
          [-25,-30,-25,-30,0,-30,-30,2,null,0,0],
          [-60,-60,-60,-60,0,null,null,null,null,0,0]],frame_s:0.1};
renderLevels(l,{state:"PLAYING",rate:1,snapshot_age_ms:0});
assert.equal(dynamics.gain_reduction_db,4);
assert.equal(els.levelsL.classList.clipping,true);
assert.equal(els.levelsR.classList.clipping,false);
clock=110;timer();
assert.equal(dynamics.net_gain_db,2);
assert.equal(dynamics.capabilities.gain_reduction_db,false);
assert.equal("gain_reduction_db" in dynamics,false);
clock=210;timer();
assert.equal(dynamics,null);
clock=310;timer();
assert.equal(els.levelsL.classList.live,false);
assert.equal(els.levelsText.textContent,"Metering unavailable");
assert.equal(levelsAnim,null);
const later=levelsFrame({floor:-60},l.frames[0]);
assert.equal(later.dynamics.gain_reduction_db,4);
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
