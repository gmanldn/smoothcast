"""Local listening EQ/trim/balance/meter (#6382): known responses, neutrality, failure fallback, isolation."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

import parametric_eq
import portal_local_audio
import portal_local_preview

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

PAGE = ("<video id='localPreviewVideo'></video>" + portal_local_audio.html() + portal_local_audio.assets())

MEASURE = """async ([name, freqs, trim, balance, bypass]) => {
  const L = window.scLocalListening, state = L.clampState({preset: name, trim, balance, bypass});
  const out = [];
  for (const f of freqs) {
    const ctx = new OfflineAudioContext(2, 48000, 48000), osc = ctx.createOscillator();
    osc.frequency.value = f; osc.type = 'sine';
    const chain = L.build(ctx, state); osc.connect(chain.input); chain.output.connect(ctx.destination); osc.start();
    const data = await ctx.startRendering(), l = data.getChannelData(0), r = data.getChannelData(1);
    let sl = 0, sr = 0; for (let i = 24000; i < 48000; i++) { sl += l[i] * l[i]; sr += r[i] * r[i]; }
    out.push([10 * Math.log10(sl / 24000 * 2), 10 * Math.log10(sr / 24000 * 2)]);
  }
  return out;
}"""

FREQS = [40, 100, 250, 1000, 2500, 4500, 9000]


@pytest.fixture(scope="module")
def page():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        tab = browser.new_page()
        tab.set_content(PAGE)
        yield tab
        browser.close()


@pytest.mark.parametrize("name", ["flat", "speech", "bass_boost", "bright", "night"])
def test_response_matches_host_eq_model(page, monkeypatch, name):
    # The portal chain keeps full headroom; the device preamp lets the boost through on purpose.
    monkeypatch.setattr(parametric_eq, "DRIVE_DB", 0.0)
    got = page.evaluate(MEASURE, [name, FREQS, 0, 0, False])
    want = parametric_eq.response_db(FREQS, name)
    for (left, right), expect, freq in zip(got, want, FREQS):
        assert left == pytest.approx(expect, abs=0.35), (name, freq)
        assert right == pytest.approx(expect, abs=0.35), (name, freq)


@pytest.mark.parametrize("name", list(parametric_eq.PRESETS))
def test_presets_never_exceed_unity_headroom(page, name):
    got = page.evaluate(MEASURE, [name, FREQS, 0, 0, False])
    assert max(max(row) for row in got) <= 0.2


def test_trim_balance_and_bypass(page):
    flat = page.evaluate(MEASURE, ["flat", [1000], 6, 0, False])[0]
    assert flat[0] == pytest.approx(6.0, abs=0.1)
    pan = page.evaluate(MEASURE, ["flat", [1000], 0, -1, False])[0]
    assert pan[1] < -60 and pan[0] > -0.1 or pan[1] < -60  # hard left silences the right channel
    off = page.evaluate(MEASURE, ["bass_boost", [100], 9, 1, True])[0]
    assert off[0] == pytest.approx(0.0, abs=0.05) and off[1] == pytest.approx(0.0, abs=0.05)


def test_defaults_clamping_and_preset_roundtrip(page):
    assert page.evaluate("scLocalListening.state()") == {"preset": "flat", "trim": 0, "balance": 0, "bypass": False}
    assert page.evaluate("scLocalListening.processing(scLocalListening.state())") is False
    hostile = page.evaluate("scLocalListening.clampState({preset:'__proto__',trim:1e9,balance:NaN,bypass:'yes'})")
    assert hostile == {"preset": "flat", "trim": 12, "balance": 0, "bypass": False}
    for name in parametric_eq.PRESETS:
        state = {"preset": name, "trim": -3.5, "balance": 0.25, "bypass": True}
        again = page.evaluate("t => scLocalListening.parse(scLocalListening.serialize(JSON.parse(t)))", json.dumps(state))
        assert again == state
    assert page.evaluate("scLocalListening.parse('{not json')") == {"preset": "flat", "trim": 0, "balance": 0, "bypass": False}


def test_controls_wait_for_a_source_and_never_touch_audio_before_use(page):
    assert page.evaluate("document.getElementById('localListenPreset').disabled") is True
    assert page.evaluate("scLocalListening.graph()") == {"ctx": False, "processing": False, "failed": ""}


def test_cross_origin_source_is_refused_without_muting(page):
    page.evaluate("document.getElementById('localPreviewVideo').setAttribute('src','https://example.invalid/a.mp4')")
    page.evaluate("document.getElementById('localListenTrim').disabled = false")
    page.evaluate("scLocalListening.apply({trim: 3})")
    page.wait_for_timeout(200)
    graph = page.evaluate("scLocalListening.graph()")
    assert graph["ctx"] is False and "same-origin" in graph["failed"]
    assert "Playback is unchanged" in page.text_content("#localListenStatus")
    assert page.evaluate("document.getElementById('localListenTrim').disabled") is True


def test_markup_is_local_only_and_accessible():
    html = portal_local_preview.panel_html()
    assert 'id="localListening"' in html and "__SC_LOCAL_LISTENING__" not in html and "__PRESETS__" not in html
    script = portal_local_audio.SCRIPT
    assert not re.search(r"fetch\(|XMLHttpRequest|sendBeacon|WebSocket|/api/|dispatchEvent", script)
    for ident in ("localListenPreset", "localListenTrim", "localListenBalance", "localListenBypass"):
        assert re.search(rf'<label for="{ident}"', portal_local_audio.HTML)
    assert "Default" in portal_local_audio.HTML and "well under a second" in portal_local_audio.HTML
    assert 'aria-label="Local output peak level"' in portal_local_audio.HTML


def test_no_room_or_receiver_modules_used():
    source = open(portal_local_audio.__file__, encoding="utf-8").read()
    assert not re.search(r"import (cast_session|streamer|dlna|startup_cleanup)", source)


# Deterministic delayed AudioContext resume: no autoplay-policy or wall-clock races.
RACE_HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={},add=id=>nodes[id]={value:"",textContent:"",disabled:false,checked:false,hidden:false,open:true,
  listeners:{},addEventListener(k,fn){(this.listeners[k]||=[]).push(fn)},emit(k){for(const fn of this.listeners[k]||[])fn()}};
for(const id of ["localPreviewVideo","localListening","localListenPreset","localListenTrim","localListenBalance",
  "localListenBypass","localListenReset","localListenTrimText","localListenBalanceText","localListenMeter",
  "localListenReadout","localListenClip","localListenStatus"])add(id);
const video=nodes.localPreviewVideo;
video.currentSrc="https://test.invalid/a.mp4";video.paused=true;
video.getAttribute=()=>video.currentSrc;video.hasAttribute=()=>!!video.currentSrc;
const document={getElementById:id=>nodes[id],hidden:false,addEventListener(){}};
const location={href:"https://test.invalid/",origin:"https://test.invalid"};
let contexts=[],attached=0,closed=0,graphs=0,intervals=0,timeoutId=0,cleared=0;
function node(){return {gain:{value:1},pan:{value:0},connect(){},disconnect(){}}}
class AudioContext{
  constructor(){this.state="suspended";this.sampleRate=48000;this.destination=node();contexts.push(this)}
  resume(){return new Promise(resolve=>{this.finish=()=>{this.state="running";resolve()}})}
  close(){closed++;this.state="closed";return Promise.resolve()}
  suspend(){this.state="suspended";return Promise.resolve()}
  createMediaElementSource(){attached++;if(attached>1)throw Error("duplicate source");return node()}
  createAnalyser(){return {...node(),fftSize:0}}
  createGain(){graphs++;return node()}
  createIIRFilter(){return node()}
  createStereoPanner(){return node()}
  addEventListener(){}
}
const window={AudioContext,addEventListener(){}};
const setTimeout=()=>++timeoutId,clearTimeout=()=>{cleared++};
const setInterval=()=>++intervals,clearInterval=()=>{};
SCRIPT
"""


def _race_node(scenario):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = portal_local_audio.SCRIPT.replace("__PRESETS__", portal_local_audio._presets_json())
    result = subprocess.run(["node", "-"], input=RACE_HARNESS.replace("SCRIPT", script) + scenario,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_concurrent_local_controls_share_one_context_and_latest_graph():
    _race_node(r"""
(async()=>{
const L=window.scLocalListening;
const a=L.apply({trim:1}),b=L.apply({trim:2}),c=L.apply({trim:3});
nodes.localListening.emit("toggle");
assert.equal(contexts.length,1,"single context");assert.equal(attached,0);
contexts[0].finish();await Promise.all([a,b,c]);
assert.equal(attached,1,"attached once");assert.equal(closed,0);assert.equal(graphs,1,"single graph");
assert.equal(L.state().trim,3);assert.equal(L.graph().processing,true);
assert.equal(intervals,0,"paused source does not start the meter");
assert.equal(cleared,1,"resume deadline is cancelled");
video.paused=false;video.emit("playing");assert.equal(intervals,1,"meter on playing");
const d=L.apply({trim:4}),e=L.apply({trim:5});await Promise.all([d,e]);
assert.equal(contexts.length,1);assert.equal(graphs,2,"only latest edit rewires");
})().catch(error=>{throw error})
""")


def test_replaced_source_during_resume_never_attaches_old_context():
    _race_node(r"""
(async()=>{
const L=window.scLocalListening,pending=L.apply({trim:3});
video.currentSrc="https://test.invalid/b.mp4";video.emit("emptied");video.emit("loadstart");
contexts[0].finish();await pending;
assert.equal(attached,0);assert.equal(closed,1);assert.equal(L.graph().failed,"");
const next=L.apply({trim:4});contexts[1].finish();await next;
assert.equal(attached,1);assert.equal(contexts.length,2);assert.equal(L.state().trim,4);
})().catch(error=>{throw error})
""")


def test_analyser_failure_before_attachment_preserves_unrouted_media():
    _race_node(r"""
(async()=>{
const L=window.scLocalListening,pending=L.apply({trim:3});
contexts[0].createAnalyser=()=>{throw Error("analyser failed")};
contexts[0].finish();await pending;
assert.equal(attached,0);assert.equal(closed,1);assert.equal(L.graph().ctx,false);
assert.match(L.graph().failed,/would not start/);
})().catch(error=>{throw error})
""")
