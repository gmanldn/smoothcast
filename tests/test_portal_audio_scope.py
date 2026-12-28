"""Audio live scope and Video scopes (#9518): markup, boundaries and the measuring maths."""
from __future__ import annotations

import html.parser
import re
import shutil
import subprocess

import pytest

import portal
import portal_audio_scope as scope
import portal_pane_builds
import portal_video_scopes as vscopes


def _math(script: str, checks: str) -> str:
    """Run the script's pure measuring helpers in Node; its error output, empty when every check held."""
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the measuring maths")
    block = re.search(r"/\*math\*/(.*?)/\*end math\*/", script, re.S).group(1)
    result = subprocess.run(["node", "-"], input='const assert=require("node:assert/strict");' + block + checks,
                            capture_output=True, text=True, timeout=20)
    return result.stderr if result.returncode else ""


class _Controls(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self.text: list[str] = []
        self.code = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.code = tag in ("style", "script")
        if tag in ("button", "select", "input", "figure") or (tag == "div" and "title" in values):
            self.rows.append(values)
        self.text.extend(v for k, v in attrs if k in ("title", "aria-label") and v)

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.code = False

    def handle_data(self, data):
        if not self.code:
            self.text.append(data)


def test_scope_is_carried_inert_and_joins_the_audio_tab_and_its_build_hash():
    html = scope.panel_html()
    assert html.count('<template id="audioScopeTemplate">') == 1 and html.index("<template") < html.index('id="audioScope"') < html.index("</template>")
    page = portal._page().decode()
    assert page.count('id="audioScopeTemplate"') == 1 and page.index('id="audioPanel"') < page.index('id="audioScopeTemplate"')
    assert 'panel.append(template.content.cloneNode(true))' in scope.SCRIPT
    import portal_audio_panel
    assert portal_pane_builds._digest(portal_audio_panel.panel_html() + html) == portal_pane_builds.pane_builds()["audioPanel"]


def test_every_scope_control_and_display_explains_itself_in_plain_words():
    for markup in (scope.panel_html(), vscopes.monitor_extras_html() + vscopes.scopes_html()):
        parsed = _Controls()
        parsed.feed(markup)
        assert parsed.rows and all("Use it when" in (row.get("title") or "") for row in parsed.rows if "title" in row or row.get("id"))
        jargon = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)
        assert [text for text in parsed.text if jargon.search(text)] == []


def test_the_scope_only_listens_and_never_reroutes_sends_or_saves():
    script = scope.SCRIPT
    assert "captureStream()" in script and "mozCaptureStream" not in script     # Firefox's variant takes the sound away
    assert "createMediaElementSource" not in script                              # never re-route the element
    assert "mute.gain.value=0;mute.connect(ctx.destination)" in script          # analysers end in silence
    for banned in ("fetch(", "post(", "XMLHttpRequest", "WebSocket", "localStorage", "scSave", "hostSetting"):
        assert banned not in script, banned
    assert script.count("new Ctor(") == 1 and script.index("new Ctor(") > script.index('listen.addEventListener("click"')  # only on a press
    assert "ctx.suspend()" in script and '"data-room-blade"' in script          # idle while the tab is hidden


def test_audio_measurements_are_right_for_known_signals():
    assert _math(scope.SCRIPT, r"""
const tone=(n,f,a,ph=0)=>Float32Array.from({length:n},(_,i)=>a*Math.sin(2*Math.PI*f*i/48000+ph));
const near=(a,b,tol=0.02)=>assert.ok(Math.abs(a-b)<=tol,a+" vs "+b);
const same=M.stats(tone(4800,1000,0.5),tone(4800,1000,0.5));
near(same.width,1);near(same.balance,0);near(M.db(same.peakL),-6.02,0.05);near(M.db(same.rmsL),-9.03,0.05);
near(M.stats(tone(4800,1000,0.5),tone(4800,1000,0.5,Math.PI)).width,-1);        // out of phase
near(M.stats(tone(4800,1000,0.5),tone(4800,1000,0.5,Math.PI/2)).width,0,0.03);  // wide
near(M.stats(tone(4800,1000,0.25),tone(4800,1000,0.5)).balance,6.02,0.05);      // right louder
const silent=M.stats(new Float32Array(1024),new Float32Array(1024));
assert.equal(silent.width,null);assert.equal(silent.balance,null);assert.equal(M.db(silent.peakL),-Infinity);
assert.equal(M.fmt(-Infinity),"−∞");assert.equal(M.fmt(-23.94),"−23.9");
near(M.loudness(1),-0.691,0.001);assert.equal(M.loudness(0),-Infinity);
assert.equal(M.note(440),"A4");assert.equal(M.note(261.63),"C4");assert.equal(M.note(50),"G1");assert.equal(M.note(5),"");
assert.equal(M.hz(50),"50 Hz");assert.equal(M.hz(1000),"1.00 kHz");assert.equal(M.hz(12500),"12.5 kHz");
near(M.logX(20,640),0);near(M.logX(20000,640),640,0.001);near(M.logX(632.46,640),320,0.05);
assert.equal(M.fall(-10,-3,0.5),-3);assert.equal(M.fall(-10,-40,0.5),-10.5);   // rises at once, falls slowly
""") == ""


def test_picture_measurements_and_tuning_are_right_for_known_frames():
    assert _math(vscopes.SCRIPT, r"""
const frame=(n,fn)=>{const d=new Uint8ClampedArray(n*4);for(let i=0;i<n;i++){const [r,g,b]=fn(i);d.set([r,g,b,255],i*4)}return d};
const black=P.measure(frame(1000,()=>[0,0,0])),white=P.measure(frame(1000,()=>[255,255,255]));
assert.equal(black.mean,0);assert.equal(black.black,1);assert.equal(black.white,0);assert.equal(black.hist.y[0],1000);
assert.equal(white.mean,1);assert.equal(white.white,1);assert.equal(white.hist.r[63],1000);assert.equal(white.sat,0);
const ramp=P.measure(frame(256,i=>[i,i,i]));
assert.ok(Math.abs(ramp.mean-0.5)<0.01&&ramp.low<0.02&&ramp.high>0.98&&ramp.sat===0);
assert.equal(P.measure(frame(10,()=>[255,0,0])).sat,1);
assert.deepEqual(P.tune(ramp),{brightness:0,contrast:1,saturation:1});          // a good picture is left alone
const flat=P.tune(P.measure(frame(256,i=>[90+i/4,90+i/4,90+i/4])));             // grey and flat: add contrast only
assert.ok(flat.contrast>1&&flat.contrast<=1.4&&flat.brightness===0);
const dark=P.tune(P.measure(frame(256,i=>[i/4,i/4,i/4])));                       // dark: lift, within limits
assert.ok(dark.brightness>0&&dark.brightness<=0.4);
const night=P.tune(P.measure(frame(256,i=>[i/12,i/12,i/12])));                   // night stays night
assert.ok(night.brightness<=0.4&&night.contrast<=1.4);
assert.ok(P.tune(P.measure(frame(256,i=>[200+i/5,200+i/5,200+i/5]))).brightness<0);   // washed out: bring down
assert.equal(P.tune(P.measure(frame(64,()=>[200,40,40]))).saturation,0.9);       // garish: calm
assert.equal(P.tune(P.measure(frame(64,()=>[120,110,105]))).saturation,1.2);     // faded: strengthen
assert.equal(P.tune(black).saturation,1);                                        // black and white is not "faded"
for(const m of [black,white,ramp]){const t=P.tune(m);assert.ok(t.brightness>=-0.5&&t.brightness<=0.5&&t.contrast>=0.5&&t.contrast<=1.5)}
assert.equal(P.hex(255,0,16),"#FF0010");assert.equal(P.pct(0.456),"46%");
""") == ""


def test_video_scopes_touch_only_this_devices_picture_and_only_on_a_press():
    script = vscopes.SCRIPT
    for banned in ("fetch(", "post(", "scSave", "hostSetting", "localStorage", "toDataURL"):
        assert banned not in script, banned
    assert set(re.findall(r'get\("(localPicture)"\+name\)', script)) == {"localPicture"}
    assert script.count('fire(input,"input")') == 1 and script.index('fire(input,"input")') > script.index('tune?.addEventListener("click"')
    assert 'if(!scopes||!ready())return;' in script        # no measuring while hidden or idle
