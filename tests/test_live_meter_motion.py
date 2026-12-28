"""Meters move with the real audio, from the decoder through to the page (owner P0).

Real ffmpeg analyses a tone that alternates loud and quiet through the real
Dialogue chain; the published status payload is then played by the real page
script in node. A static or invented meter cannot pass: the bars and the
compressor reading must follow the audio's own loud/quiet pattern over time.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time

import pytest

import live_levels
import parametric_eq
import portal
import streamer

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _tone(tmp_path):
    """4 s of 1 kHz: one second loud (-6 dBFS), one second quiet (-36 dBFS), repeated."""
    path = tmp_path / "pulse.wav"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "aevalsrc=sin(2*PI*1000*t)*if(lt(mod(t\\,2)\\,1)\\,0.5\\,0.0158):s=48000:d=4",
         "-ac", "2", str(path)], check=True, timeout=60)
    return path


def test_reference_chain_bypasses_dynamics_and_keeps_static_gain():
    chain = streamer.audio_filters("dialogue", 3.0)
    assert live_levels.reference_chain(chain) == ["volume=3dB"]
    assert live_levels.reference_chain(
        ["acompressor=threshold=-24dB:ratio=4:makeup=2", "alimiter=limit=0.89"]) == ["volume=2.0000"]
    assert live_levels.reference_chain(["equalizer=f=1000:t=q:w=1:g=3"]) is None


@needs_ffmpeg
@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_meters_and_compressor_move_with_the_audio_all_the_way_to_the_page(tmp_path):
    levels = live_levels.Levels()
    chain = streamer.audio_filters("dialogue", 0.0)
    assert levels.start(_tone(tmp_path), chain)
    try:
        deadline = time.monotonic() + 60
        while levels._sampler.monitor.analyzed_until < 3.8 and time.monotonic() < deadline:
            time.sleep(0.05)
        payload = levels.payload(0.1)
    finally:
        levels.stop()
    assert payload and len(payload["frames"]) >= 30
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helpers = script[script.index("function meterPercent"):script.index("function renderExternalCast")]
    harness = """
let clock=0;const queue=[];
const performance={now:()=>clock};
function setTimeout(f,ms){queue.push([clock+ms,f]);return queue.length}
function clearTimeout(){queue.length=0}
const els={};
function $(id){return els[id]||(els[id]={hidden:true,style:{setProperty(k,v){this[k]=v}},classList:{toggle(){}}})}
function monitorText(){}
let dynamics=null;const window={scAudioDynamics:d=>{dynamics=d}};
%s
renderLevels(%s,{state:"PLAYING",rate:1,snapshot_age_ms:0});
const seen=[];
while(clock<3000){
  seen.push([parseInt(els.levelsL.style["--level"]),dynamics&&dynamics.gain_reduction_db]);
  // The page's reduction meter drops any frame that does not name its source (#9382).
  if(dynamics&&!(dynamics.source&&Number.isInteger(dynamics.generation)&&dynamics.position>=0))process.exit(3);
  clock+=100;
  for(const item of queue.splice(0))if(item[0]<=clock)item[1]();else queue.push(item);
}
process.stdout.write(JSON.stringify(seen));
""" % (helpers, json.dumps(payload))
    done = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    # Position 0.1 s: loud until 1 s, quiet 1-2 s, loud again 2-3 s.
    loud, quiet, again = seen[2:8], seen[12:18], seen[22:28]
    assert min(bar for bar, _ in loud) > max(bar for bar, _ in quiet) + 25
    assert min(bar for bar, _ in again) > max(bar for bar, _ in quiet) + 25
    assert min(gr for _, gr in loud) > max(gr for _, gr in quiet) + 1.5  # mcompand: its band makeup reads low


@needs_ffmpeg
def test_eq_boost_lands_and_never_clips(tmp_path):
    bands = [parametric_eq.band("peak", 1000, 12, 1.0)] + [parametric_eq.band(on=False)] * 5
    args = parametric_eq.filter_args("custom", bands)
    assert parametric_eq.headroom_db("custom", bands) == 0.0 and args[-1] == parametric_eq.LIMITER

    def peak_and_rms(amplitude):
        done = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-f", "lavfi", "-i",
             f"aevalsrc=sin(2*PI*1000*t)*{amplitude}:s=48000:d=1", "-af",
             ",".join(args + ["astats"]), "-f", "null", "-"],
            check=True, capture_output=True, text=True, timeout=60)
        def read(label):
            return float(done.stderr.rsplit(label + ":", 1)[1].split()[0])
        return read("Peak level dB"), read("RMS level dB")

    _peak, rms = peak_and_rms(0.05)          # -29 dB RMS in: the whole +12 dB arrives
    assert rms == pytest.approx(-29.0 + 12.0, abs=1.0)
    peak, _rms = peak_and_rms(0.9)           # a hot source is held under full scale
    assert peak <= -0.5


@needs_ffmpeg
def test_maximum_stacked_boost_stays_under_full_scale():
    bands = [parametric_eq.band("peak", 1000, 15, 1.0)] * 6
    args = parametric_eq.filter_args("custom", bands)
    assert parametric_eq.headroom_db("custom", bands) < 0 and args[-1] == parametric_eq.LIMITER
    done = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-f", "lavfi", "-i", "aevalsrc=sin(2*PI*1000*t)*0.9:s=48000:d=1",
         "-af", ",".join(args + ["astats"]), "-f", "null", "-"],
        check=True, capture_output=True, text=True, timeout=60)
    assert float(done.stderr.rsplit("Peak level dB:", 1)[1].split()[0]) <= -0.5
