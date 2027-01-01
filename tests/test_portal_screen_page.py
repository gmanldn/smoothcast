"""The self-hosted screen page and dashboard panel stay valid and offline."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_screen_page
import portal_screens


def _scripts(html: str) -> list[str]:
    return re.findall(r"<script>(.*?)</script>", html, flags=re.S)


def test_pages_are_self_contained_and_never_use_innerhtml():
    pages = {
        "screen": portal_screen_page.screen_page().decode(),
        "panel": portal_screen_page.panel_html(),
        "dashboard": portal._page().decode(),
    }
    for name, html in pages.items():
        # Only markup can pull in a subresource; scripts may build links at runtime.
        markup = re.sub(r"<script>.*?</script>", "", html, flags=re.S)
        assert not re.search(r"(?:src|href)=[\"']https?://", markup), name
        assert "innerHTML" not in html and "document.write" not in html, name
        assert "eval(" not in html, name
    assert "__MIMES__" not in pages["screen"]


def test_dashboard_embeds_the_panel_once_before_the_scripts_it_hooks():
    html = portal._page().decode()
    assert html.count('id="screensPanel"') == 1
    assert "window.scRenderScreens&&window.scRenderScreens(s)" in html
    assert html.index("</main>") > html.index('id="screensPanel"')


def test_every_capability_the_page_probes_is_known_to_the_server():
    html = portal_screen_page.screen_page().decode()
    listed = re.search(r"const MIMES=(\[.*?\]);", html).group(1)
    mimes = set(re.findall(r'"([a-z]+/[a-z0-9.+-]+)"', listed))
    assert mimes == set(portal_screens.KNOWN_MIMES)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("name", ["screen", "panel"])
def test_page_scripts_parse(name, tmp_path):
    html = (portal_screen_page.screen_page().decode() if name == "screen"
            else portal_screen_page.panel_html())
    for index, script in enumerate(_scripts(html)):
        target = tmp_path / f"{name}{index}.js"
        target.write_text(script, encoding="utf-8")
        result = subprocess.run(["node", "--check", str(target)],
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr


def test_wake_lock_pip_and_dim_hint_contract():
    html = portal_screen_page.screen_page().decode()
    assert 'navigator.wakeLock.request("screen")' in html
    assert 'addEventListener("visibilitychange"' in html and "keepAwake()" in html
    assert 'id="pipButton"' in html and "document.pictureInPictureEnabled" in html
    assert "For an iPad on a stand, turn on Guided Access" in html


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_direct_decode_fallback_route_survives_seek_recovery_and_next_item(tmp_path):
    html = portal_screen_page.screen_page().decode()
    script = _scripts(html)[0]
    state_and_load = script[script.index("const RECOVERY_ERROR="):script.index("async function tryPlay(")]
    helpers = [line for line in script.splitlines()
               if line.startswith(("function position(", "function seekTo(", "function stopPlayback("))]
    recovery = script[script.index("function canRecover("):script.index("function wake(")]
    route_code = "\n".join([state_and_load, *helpers, recovery])
    harness = f'''\
let requests=[];
let current={{url:"https://host/play?id=first&mode=direct",fallback:"https://host/play?id=first&mode=transcode"}};
const READY="Ready",video={{src:"",currentTime:0,paused:false,
  load(){{requests.push(this.src)}},play(){{}},pause(){{this.paused=true}},
  removeAttribute(){{this.src=""}},addEventListener(){{}}}};
function clearTimeout(){{}}
function tryPlay(){{}}
function safe(fn){{try{{return fn()}}catch(_){{}}}}
function show(){{}}
function setSlate(){{}}
function banner(){{}}
function report(){{}}
{route_code}
load(current.url,0,false);video.currentTime=38;
load(current.fallback,position(),true);
seekTo(90);video.currentTime=5;recover();
current={{url:"https://host/play?id=second&mode=direct",fallback:"https://host/play?id=second&mode=transcode"}};
load(current.url,0,false);
console.log(JSON.stringify(requests));
'''
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    import json
    requests = json.loads(result.stdout)
    assert requests[0] == "https://host/play?id=first&mode=direct"
    assert requests[1:4] == [
        "https://host/play?id=first&mode=transcode&start=38",
        "https://host/play?id=first&mode=transcode&start=90",
        "https://host/play?id=first&mode=transcode&start=95",
    ]
    assert requests[4] == "https://host/play?id=second&mode=direct"


def test_idle_screen_shows_self_hosted_join_qr_and_safe_short_address():
    html = portal_screen_page.screen_page().decode()
    assert '<div class="stage" id="slate" hidden>' in html
    assert 'src="/join-qr.png"' in html
    assert 'id="joinAddress"' in html
    assert '$("joinAddress").textContent=location.host' in html
    assert "joinAddress\").innerHTML" not in html
    # Playing view and login remain independent from the idle QR slate.
    assert '<div id="player" hidden>' in html
    assert 'id="loginView" hidden' in html


def test_idle_join_code_is_a_corner_badge_when_queued_and_large_when_queue_empty():
    html = portal_screen_page.screen_page().decode()
    assert "#slate.corner .join-qr{position:fixed" in html
    assert "#slate.empty .join-qr img{width:min(320px" in html
    assert "function slateLayout(queueEmpty)" in html
    # False => something is queued (corner); true => nothing queued (large);
    # absent => keep the default centred layout.
    assert 'toggle("corner",queueEmpty===false)' in html
    assert 'toggle("empty",queueEmpty===true)' in html
    assert "slateLayout(d.queue_empty)" in html


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_poll_loop_resyncs_before_applying_orders_after_a_mailbox_gap():
    script = _scripts(portal_screen_page.screen_page().decode())[0]
    start = script.index("async function loop(){")
    loop_code = script[start:script.index("function banner(", start)]
    harness = f"""
const log=[];let seq=1,screenId="s1",started=true,stopped=false,polling=false,failures=0,current={{item:"aaa"}};
const POLL_TIMEOUT=1,READY="Ready";
const answers=[
  {{seq:20,queue_empty:false,resync:{{from:17}},
    orders:[{{kind:"play",seq:18,item:"bbb"}},{{kind:"pause",seq:19}}]}},
  {{seq:21,queue_empty:false,orders:[{{kind:"seek",seq:21,value:5}}]}}];
async function api(method,path){{log.push("poll "+path.split("?")[1].split("&")[0]);
  const d=answers.shift();if(!answers.length)stopped=true;return d}}
function stopPlayback(){{log.push("stop-local");current=null}}
function apply(o){{log.push("apply "+o.kind+"@"+o.seq)}}
function banner(){{}}function setSlate(){{}}function slateLayout(){{}}
function relogin(){{}}async function register(){{}}
{loop_code}
loop().then(()=>console.log(JSON.stringify({{log,seq}})));
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    import json
    got = json.loads(result.stdout)
    # Stale playback is torn down once, before B's order; nothing is applied to A.
    assert got["log"] == [
        "poll since=1", "stop-local", "apply play@18", "apply pause@19",
        "poll since=19", "apply seek@21",
    ]
    assert got["seq"] == 21


_PLAYER = r"""
const READY="Ready",screenId="screen",csrf="token";
let now=100000,serial=0,playSeq=0,current=null,lastReport=0,lastState="";
let fallbackTried=false;
const timers=new Map(),handlers={},loads=[],reports=[],banners=[];
Date.now=()=>now;
function setTimeout(fn,delay){const id=++serial;timers.set(id,[now+delay,fn]);return id}
function clearTimeout(id){timers.delete(id)}
function advance(ms){
  const until=now+ms;
  while(timers.size){
    const [id,[when,fn]]=[...timers].sort((a,b)=>a[1][0]-b[1][0])[0];
    if(when>until)break;
    now=when;timers.delete(id);fn();
  }
  now=until;
}
const video={src:"",currentTime:0,readyState:2,volume:1,paused:true,style:{},
  load(){this.currentTime=0;this.error=null;loads.push(this.src)},
  play(){this.paused=false},pause(){this.paused=true;emit("pause")},
  removeAttribute(){this.src=""},addEventListener(name,fn){handlers[name]=fn}};
function emit(name){if(handlers[name])handlers[name]()}
const document={addEventListener(){}};
function $(id){return {textContent:"",hidden:true}}
function banner(text){if(text)banners.push(text)}
function show(){}function setSlate(){}function wake(){}function safe(fn){fn()}
let api=async(method,path,body)=>{reports.push(body)};
"""
_PLAYER_ORDERS = r"""
function play(seq,start=0){
  apply({kind:"play",seq,url:"/play?item="+seq,start,route:{mode:"transcode"}});
}
function networkError(){video.error={code:2};emit("error")}
async function drain(){for(let i=0;i<8;i++)await Promise.resolve()}
"""


def _player() -> str:
    """The page's own orders, playback and recovery, around a stand-in for the video element and the clock."""
    script = _scripts(portal_screen_page.screen_page().decode())[0]
    return _PLAYER + script[script.index("function apply("):script.index("function wake(")] + _PLAYER_ORDERS


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_recovery_budget_survives_stalls_network_errors_and_pause():
    import json

    harness = _player() + r"""
(async()=>{
play(1,120);await drain();
for(let i=0;i<8;i++){
  emit("waiting");emit("stalled");emit("playing");
  networkError();advance(15000);await drain();
}
const ended={loads:loads.length,banners:[...banners],state:state(),
             roomErrors:reports.filter(r=>r.play_seq===1&&r.state==="error")};
play(2,240);
emit("waiting");advance(15000);
const nextReloads=loads.length-ended.loads-1;
emit("waiting");apply({kind:"pause",seq:3});emit("stalled");networkError();advance(20000);
const pausedReloads=loads.length-ended.loads-1-nextReloads;
video.error=null;apply({kind:"resume",seq:4});
video.currentTime=1.5;emit("timeupdate");
emit("waiting");advance(15000);emit("waiting");advance(15000);
const progressReloads=loads.length-ended.loads-1-nextReloads-pausedReloads;
emit("waiting");apply({kind:"stop",seq:5});advance(20000);
const stopped={pending:timers.size,src:video.src};
play(6);emit("waiting");play(7);
const afterReplacement=loads.length;
advance(20000);
console.log(JSON.stringify({ended,nextReloads,pausedReloads,progressReloads,
                            stopped,replacementReloads:loads.length-afterReplacement}));
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    terminal = "Playback stalled on this screen. Stop and start again."
    assert data["ended"]["loads"] == 3  # initial load plus two automatic retries
    assert data["ended"]["banners"] == [terminal]
    assert data["ended"]["state"] == "error"
    assert [report["error"] for report in data["ended"]["roomErrors"]] == [terminal]
    assert data["nextReloads"] == 1
    assert data["pausedReloads"] == 0
    assert data["progressReloads"] == 2
    assert data["stopped"] == {"pending": 0, "src": ""}
    assert data["replacementReloads"] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_a_broken_connection_goes_on_from_where_the_film_was():
    """Chromium was seen to set the clock back to 0 before it reported the broken connection."""
    import json

    harness = _player() + r"""
play(1,120);
video.currentTime=52.9;emit("timeupdate");
video.currentTime=0;networkError();
const again=loads.at(-1);
play(2,10);networkError();          // the next film never goes on from the place of the last one
console.log(JSON.stringify([again,loads.at(-1)]));
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["/play?item=1&start=172.9", "/play?item=2&start=10"]

@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_a_film_whose_conversion_broke_off_goes_on_and_says_so_when_it_cannot():
    import json

    harness = _player() + r"""
let whole=false;
api=async(method,path,body)=>{reports.push(body);return body.state==="ended"&&!whole?{ok:true,again:4}:{ok:true}};
const end=async()=>{video.ended=true;emit("ended");await drain()};
video.load=function(){this.currentTime=0;this.error=null;this.ended=false;loads.push(this.src)};
const refused=()=>{video.error={code:4};emit("error");emit("pause")};     // in this order, as Chromium does
(async()=>{
play(1);video.currentTime=26.9;emit("timeupdate");await end();
video.currentTime=9;video.readyState=4;video.paused=false;emit("timeupdate");             // the rest is converted and played
const goesOn=[loads.at(-1),state(),reports.at(-1).state];
await end();                                                            // breaks again further on
for(let i=0;i<4&&!recoveryFailed;i++){refused();advance(4000);await drain()}
const before=loads.length;advance(60000);await drain();
const gaveUp={loads:loads.slice(2),more:loads.length-before,banner:banners.at(-1),last:reports.at(-1)};
whole=true;play(2);video.currentTime=5;emit("timeupdate");await end();  // a film that really ends is left alone
console.log(JSON.stringify({goesOn,gaveUp,ended:[loads.at(-1),reports.at(-1).state]}));
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["goesOn"][:2] == ["/play?item=1&start=26.9", "playing"]
    assert data["gaveUp"]["loads"] == ["/play?item=1&start=35.9"] * 2 and data["gaveUp"]["more"] == 0
    assert data["gaveUp"]["banner"] == data["gaveUp"]["last"]["error"]
    assert "could not convert the rest of this film" in data["gaveUp"]["banner"]
    assert data["ended"] == ["/play?item=2&start=0", "ended"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_a_film_played_as_it_is_waits_for_its_server_only_once_it_has_played():
    import json

    harness = _player() + r"""
api=async(method,path,body)=>{reports.push(body);return body.state==="error"&&body.tries?{ok:true,again:21}:{ok:true,lost:"GONE"}};
video.load=function(){this.currentTime=0;this.error=null;this.ended=false;loads.push(this.src)};
const refused=()=>{video.error={code:4};emit("error");emit("pause")};
const direct=seq=>apply({kind:"play",seq,item:String(seq),url:"/file?item="+seq,fallback:"/play?item="+seq,start:0,route:{mode:"direct"}});
(async()=>{
direct(1);refused();refused();await drain();                            // the server was off from the start
const off=[loads.slice(),banners.at(-1)];
loads.length=0;direct(2);video.currentTime=30;refused();emit("waiting");refused();await drain();
const waits=[banners.at(-1),state()];advance(20000);
const early=loads.length;advance(1000);
refused();advance(21000);const again=loads.slice();                     // still away: both tries are spent, 21 s apart
refused();await drain();
const end=[banners.at(-1),state(),loads.length];
api=async(method,path,body)=>body.state==="ended"?{ok:true,again:21}:{ok:true};
play(3);video.currentTime=40;loads.length=0;video.ended=true;emit("ended");await drain();
const converted=[banners.at(-1),state()];advance(20000);converted.push(loads.length);advance(1000);
console.log(JSON.stringify({off,waits,early,again,end,converted:[...converted,...loads]}));
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["off"] == [["/file?item=1", "/play?item=1&start=0"], "GONE"]
    assert data["waits"] == ["Waiting for the rest of this film…", "buffering"]
    assert data["early"] == 2 and data["again"] == ["/file?item=2"] + ["/play?item=2&start=30"] * 3
    assert data["end"] == ["GONE", "error", 4]
    assert data["converted"] == ["Waiting for the rest of this film…", "buffering", 0, "/play?item=3&start=40"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_screen_reports_coalesce_preserve_end_and_drop_the_old_registration():
    import json
    from portal_screens import ScreenRegistry

    script = _scripts(portal_screen_page.screen_page().decode())[0]
    report_start = script.find("let reportSlot=null;")
    if report_start < 0:
        report_start = script.index("async function report(")
    queue = script[report_start:script.index("function errorText(", report_start)]
    register = script[script.index("async function register("):script.index("async function begin(")]
    harness = r"""
let screenId="old",csrf="token",seq=1,playSeq=1,status="playing";
let block=true,held=[],current={duration:60},transcoded=false,lastState="",lastReport=0;
let active={},peak={},seen=[],point=0;
const video={volume:0.5};
const safe=()=>{},capabilities=()=>[];
const textNode={textContent:"TV"};
function $(id){return textNode}
function state(){return status}
function position(){return point}
function canTry(){return false}
function relogin(){throw Error("unexpected re-login")}
async function api(method,path,body){
  if(path==="/api/screens")return {screen:{id:"new",seq:0,play_seq:0,name:"TV"}};
  const key=path.split("/")[3];
  active[key]=(active[key]||0)+1;peak[key]=Math.max(peak[key]||0,active[key]);
  if(block){block=false;await new Promise(resolve=>held.push(resolve))}
  seen.push({key,body});active[key]--;
}
async function drain(){for(let i=0;i<12;i++)await Promise.resolve()}
""" + queue + register + r"""
(async()=>{
  report(true,1);
  for(let i=2;i<=51;i++){point=i;report(true,i)}
  status="paused";report(true,52);
  status="ended";report(true,53);
  held.shift()();await drain();
  const before=seen.slice();
  block=true;status="playing";report(true,54);
  status="paused";report(true,55);
  await register();
  status="playing";report(true,1);
  held.shift()();await drain();
  const after=seen.slice(before.length),offset=seen.length;
  block=true;point=10;report(true,2);
  for(let i=11;i<=20;i++){point=i;report(true,i)}
  held.shift()();await drain();
  const coalesced=seen.slice(offset);
  console.log(JSON.stringify({peak,before,after,coalesced}));
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["peak"] == {"old": 1, "new": 1}
    assert [(entry["body"]["state"], entry["body"]["ack"]) for entry in data["before"]] == [
        ("playing", 1), ("ended", 53),
    ]
    assert {(entry["key"], entry["body"]["ack"]) for entry in data["after"]} == {
        ("old", 54), ("new", 1),
    }
    assert [(entry["body"]["position"], entry["body"]["ack"]) for entry in data["coalesced"]] == [
        (10, 2), (20, 20),
    ]
    registry = ScreenRegistry()
    screen = registry.register("owner", "person", "TV", ["video/mp4"])
    registry.command(screen.id, "play", item="film", suffix=".mp4", follow=True)
    results = [registry.report(screen.id, "owner", entry["body"]) for entry in data["before"]]
    assert [reply["advance"] for reply in results] == ["", "film"]
    assert registry.snapshot()[0]["state"] == "ended"
