"""Self-hosted HTML for room screens: the ``/screen`` page and the dashboard panel.

No external assets, fonts or CDNs: both pages are served by the room itself.
Text reaches the DOM only through ``textContent``/attributes, never ``innerHTML``.
"""
from __future__ import annotations

import re

import design_tokens
import portal_reduce_motion
import smoothcast_assets
import ui_tokens
import version

KNOWN_MIMES_JS = (
    '["video/mp4","video/webm","video/x-matroska","video/ogg","audio/mpeg",'
    '"audio/mp4","audio/aac","audio/flac","audio/ogg","audio/wav"]'
)


STANDALONE_BUTTON_CSS = r"""
/* Standalone /screen and /nodes share the room's canonical button roles. */
button:not(.ghost):not(.update-btn){
  background:linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end));color:var(--entry-text)
}
:is(button.ghost,.home-link,.home-btn,.update-btn){
  background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text)
}
:is(button,.home-link,.home-btn,.update-btn){
  border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);
  box-shadow:0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent);
  transition:opacity .3s,filter 160ms ease,box-shadow 160ms ease
}
:is(button,.home-link,.home-btn,.update-btn):focus-visible{
  outline:3px solid var(--button-focus);outline-offset:3px
}
:is(button,.home-link,.home-btn,.update-btn):hover:not(:disabled):not([aria-disabled=true]){
  filter:brightness(1.07);box-shadow:0 0 12px color-mix(in srgb,var(--button-glow) 40%,transparent)
}
button:not(.ghost):not(.update-btn):disabled,button.ghost:disabled,button.update-btn:disabled{
  background:var(--button-disabled);color:var(--button-disabled-text);box-shadow:none;filter:none;opacity:1
}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
  button:not(.ghost):not(.update-btn){background:var(--entry-fill)}
  :is(button.ghost,.home-link,.home-btn,.update-btn){background:var(--button-glass-from)}
  :is(button,.home-link,.home-btn,.update-btn),:is(button,.home-link,.home-btn,.update-btn):hover:not(:disabled):not([aria-disabled=true]){box-shadow:none;filter:none}
  button:not(.ghost):not(.update-btn):disabled,button.ghost:disabled,button.update-btn:disabled{
    background:var(--button-disabled);color:var(--button-disabled-text)
  }
}
@media(prefers-reduced-motion:reduce){
  :is(button,.home-link,.home-btn,.update-btn){transition:none}
}
html[data-sc-reduce-motion] :is(button,.home-link,.home-btn,.update-btn){transition:none}
"""


def screen_page(*, pin_required: bool = True, client_schema: int = 0, client_build: str = "") -> bytes:
    """The standalone screen page. ``client_schema`` and ``client_build`` are the room's
    current page identity: joining is a browser write, and the room refuses browser
    writes that do not say which build they came from."""
    return (_SCREEN_HTML.replace("__MIMES__", KNOWN_MIMES_JS)
            .replace("__SC_SCREEN_SCHEMA__", str(int(client_schema)))
            .replace("__SC_SCREEN_BUILD__", client_build if re.fullmatch(r"[0-9A-Za-z.+_-]{0,64}", client_build) else "")
            .replace("__SC_MOTION_KEY__", portal_reduce_motion.PREFERENCE_KEY)
            .replace("__SC_MOTION_ATTR__", portal_reduce_motion.ATTRIBUTE)
            .replace("__SCREEN_PIN_LABEL_ATTRS__", "" if pin_required else " hidden")
            .replace("__SCREEN_PIN_INPUT_ATTRS__", " required" if pin_required else " hidden disabled")
            .replace("__SC_VERSION__", version.identity_label())
            .replace("__SC_SCREEN_JOIN_BRAND__", smoothcast_assets.brand_svg("scScreenJoin"))
            .replace("__SC_SCREEN_START_BRAND__", smoothcast_assets.brand_svg("scScreenStart"))
            .replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
            .replace("/*STANDALONE_BUTTONS*/", STANDALONE_BUTTON_CSS)).encode("utf-8")


def panel_html() -> str:
    """Dashboard section + script, composed inside the joined room grid."""
    return _PANEL_HTML


_SCREEN_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark light"><meta name="theme-color" content="#141A21" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="#F5F7F8" media="(prefers-color-scheme: light)">
<title>SmoothCast Screen</title>
<script id="scScreenMotion">(()=>{
  const key="__SC_MOTION_KEY__",attr="__SC_MOTION_ATTR__",root=document.documentElement;
  function apply(){
    try{
      if(localStorage.getItem(key)==="1")root.setAttribute(attr,"1");
      else root.removeAttribute(attr);
    }catch(_){}
  }
  apply();
  window.addEventListener("storage",event=>{
    try{if(event.storageArea===localStorage&&(event.key===key||event.key===null))apply()}catch(_){}
  });
})();</script>
<style>/*TOKENS*/
:root{font:var(--sc-type-body)/1.4 var(--sc-font-family)}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--text);overflow:hidden;-webkit-tap-highlight-color:transparent}
[hidden]{display:none!important}
.stage{position:fixed;inset:0;display:grid;justify-items:center;align-items:start;align-items:safe center;overflow:auto;padding:max(20px,env(safe-area-inset-top)) max(20px,env(safe-area-inset-right)) max(20px,env(safe-area-inset-bottom)) max(20px,env(safe-area-inset-left))}
.card{width:min(30rem,100%);background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-lg);padding:28px;box-shadow:none}
.brand{display:flex;align-items:center;gap:var(--sc-space-md);margin-bottom:6px}
.logo{width:40px;height:40px;border-radius:var(--sc-radius-sm);background:var(--media-surface);display:grid;place-items:center}
.logo svg{width:30px;height:30px}
h1{font-size:1.4rem;margin:0;letter-spacing:-.025em;font-weight:800}p{color:var(--muted);line-height:1.5;margin:.5rem 0}
label{display:block;margin:var(--sc-space-lg) 0 6px;font-size:.9rem;color:var(--muted)}
input{width:100%;min-height:52px;font:inherit;color:var(--text);background:var(--input);border:1px solid var(--border);border-radius:var(--sc-radius-md);padding:10px 14px}
#pin{letter-spacing:.3em;font-size:1.3rem;text-align:center}
button{font:inherit;font-weight:700;min-height:52px;border:0;border-radius:var(--sc-radius-md);padding:0 var(--sc-space-xl);color:var(--on-accent);background:var(--accent);cursor:pointer;width:100%;margin-top:18px}
button:disabled{opacity:.65;cursor:wait}
button.ghost{background:var(--nav);color:var(--on-nav);width:auto;margin:0;min-height:44px;padding:0 var(--sc-space-lg)}
button:focus-visible,input:focus-visible{outline:3px solid var(--focus);outline-offset:3px}
.err{color:var(--danger);min-height:1.4em;margin:.6rem 0 0}
.big{font-size:clamp(1.6rem,5vw,2.6rem);font-weight:750;letter-spacing:-.03em;margin:0;display:flex;align-items:center;justify-content:center;gap:.6rem}
.slate{text-align:center;max-width:44rem}
.join-qr{margin:24px auto 0;max-width:min(26rem,90vw);display:grid;justify-items:center;gap:var(--sc-space-xs)}
.join-qr img{display:block;width:min(180px,36vw);height:auto;aspect-ratio:1;background:var(--qr-paper);border:8px solid var(--qr-paper);border-radius:var(--sc-radius-sm)}
.join-qr strong{color:var(--text);overflow-wrap:anywhere}
/* Idle with items still queued: small corner code. Queue empty: large centred code (#420). */
#slate.corner .join-qr{position:fixed;right:max(16px,env(safe-area-inset-right));bottom:max(16px,env(safe-area-inset-bottom));margin:0;max-width:11rem;font-size:.8rem;text-align:center}
#slate.corner .join-qr img{width:min(96px,24vw);border-width:5px}
#slate.corner .join-qr p{margin:0}
#slate.empty .join-qr{max-width:min(40rem,94vw)}
#slate.empty .join-qr img{width:min(320px,42vh,70vw)}
#slate.empty .join-qr p{font-size:clamp(1.1rem,2.4vw,1.6rem)}
.dot{display:inline-block;flex:none;width:.7rem;height:.7rem;border-radius:50%;background:var(--accent);box-shadow:0 0 0 0 color-mix(in srgb,var(--accent) 40%,transparent);animation:pulse 2.4s infinite}
.dot.bad{background:var(--danger);animation:none}.dot.warn{background:var(--focus);animation:none}
@keyframes pulse{70%{box-shadow:0 0 0 12px transparent}100%{box-shadow:0 0 0 0 transparent}}
#player{position:fixed;inset:0;background:rgb(0,0,0)}
video{width:100%;height:100%;object-fit:contain;background:rgb(0,0,0)}
#audioArt{position:absolute;inset:0;display:grid;place-items:center;align-content:center;gap:18px;background:radial-gradient(circle at 50% 35%,var(--vote),var(--bg) 70%);padding:24px;text-align:center}
.bars{display:flex;gap:7px;align-items:flex-end;height:64px}.bars i{width:9px;border-radius:5px;background:var(--accent);height:20%;animation:eq 1.1s ease-in-out infinite}
.bars i:nth-child(2){animation-delay:.15s}.bars i:nth-child(3){animation-delay:.3s}.bars i:nth-child(4){animation-delay:.45s}.bars i:nth-child(5){animation-delay:.6s}
.paused .bars i{animation-play-state:paused}
@keyframes eq{50%{height:100%}}
@media(prefers-reduced-motion:reduce){.bars i,.dot{animation:none}}
html[__SC_MOTION_ATTR__] .bars i,html[__SC_MOTION_ATTR__] .dot{animation:none}
#karaokeView{position:absolute;inset:auto 5% 24%;display:grid;justify-items:center;gap:var(--sc-space-sm);pointer-events:none;text-align:center}
#karaokeView p{margin:0;max-width:100%;overflow-wrap:anywhere;background:var(--media-surface);color:var(--media-text);border-radius:var(--sc-radius-sm);padding:var(--sc-space-sm) var(--sc-space-lg)}
#karaokeLine{font-size:clamp(1.4rem,5vw,3.6rem);font-weight:800;line-height:1.25}
#karaokeNext{font-size:clamp(1rem,2.6vw,1.8rem);opacity:.85}
#karaokeLine .sung{color:var(--accent);text-decoration:underline;text-underline-offset:.12em}
#karaokeCadence{width:min(100%,42rem);box-sizing:border-box;background:var(--media-surface);color:var(--media-text);border-radius:var(--sc-radius-sm);padding:var(--sc-space-xs) var(--sc-space-lg);text-align:center}
#karaokeCadenceRail{height:34px;position:relative;margin:0 10px 2px;border-bottom:2px solid var(--media-text)}
#karaokeBall{position:absolute;left:var(--cadence-x,0%);bottom:0;width:18px;height:18px;border:2px solid var(--media-text);border-radius:50%;background:var(--accent);transform:translate(-50%,var(--cadence-y,0px));box-shadow:0 0 9px var(--accent)}
#karaokeCadenceLabel{font-size:.75rem;font-variant-numeric:tabular-nums}
@media(prefers-reduced-motion:reduce){#karaokeBall{transform:translate(-50%,0)}}
html[__SC_MOTION_ATTR__] #karaokeBall{transform:translate(-50%,0)}
#karaokeControls{display:flex;align-items:center;gap:var(--sc-space-xs);flex-wrap:wrap;justify-content:flex-end}
#karaokePitchView{position:absolute;inset:16% 5% auto;text-align:center;pointer-events:none}
#karaokePitchView output{display:inline-block;background:var(--media-surface);color:var(--media-text);border-radius:var(--sc-radius-sm);padding:var(--sc-space-xs) var(--sc-space-lg);font-size:clamp(1rem,3vw,1.8rem);font-variant-numeric:tabular-nums}
#karaokePitchGuide{width:6rem;max-width:100%;font:inherit}
#karaokeStatus{font-size:.85rem;background:var(--media-surface);color:var(--media-text);padding:var(--sc-space-xs)}
#hud{position:absolute;left:0;right:0;bottom:0;padding:var(--sc-space-lg) max(var(--sc-space-xl),env(safe-area-inset-right)) max(20px,env(safe-area-inset-bottom)) max(var(--sc-space-xl),env(safe-area-inset-left));background:var(--media-surface);color:var(--media-text);transition:opacity .3s}
#hud.hide{opacity:0;pointer-events:none}
#hud .title{font-size:1.15rem;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#hud .meta{display:flex;justify-content:space-between;gap:var(--sc-space-md);color:var(--media-text);font-size:.9rem;margin-top:6px}
.bar{height:6px;border-radius:3px;background:rgba(255,255,255,.2);margin-top:10px;overflow:hidden}.bar>i{display:block;height:100%;width:0;background:var(--accent)}
#banner{position:absolute;top:max(76px,calc(env(safe-area-inset-top) + 62px));left:50%;transform:translateX(-50%);background:var(--media-surface);color:var(--media-text);border:1px solid var(--media-text);border-radius:var(--sc-radius-pill);padding:var(--sc-space-sm) var(--sc-space-lg);font-size:.9rem;max-width:90vw;text-align:center}
#tools{position:absolute;top:max(14px,env(safe-area-inset-top));right:max(14px,env(safe-area-inset-right));display:flex;gap:var(--sc-space-sm);transition:opacity .3s}
#tools.hide{opacity:0;pointer-events:none}#tools.hide:focus-within{opacity:1;pointer-events:auto}
/* #591: Home back to the room on every view; during untouched video it fades
   with the other tools and returns on any pointer, key or focus. */
.home-link{position:fixed;z-index:40;top:max(14px,env(safe-area-inset-top));left:max(14px,env(safe-area-inset-left));display:inline-flex;align-items:center;gap:var(--sc-space-sm);min-height:44px;padding:0 18px 0 13px;border-radius:var(--sc-radius-pill);background:var(--accent);color:var(--on-accent);font-weight:750;text-decoration:none;box-shadow:0 8px 22px rgba(0,0,0,.35);transition:opacity .3s}
.home-link svg{width:22px;height:22px;fill:currentColor}
.home-link.hide{opacity:0;pointer-events:none}.home-link:focus-visible{opacity:1;pointer-events:auto;outline:3px solid var(--focus);outline-offset:3px}
.screen-version{position:fixed;z-index:40;top:max(24px,calc(env(safe-area-inset-top) + 10px));left:calc(max(14px,env(safe-area-inset-left)) + 118px);max-width:calc(100vw - 150px);font-size:.74rem;font-weight:650;color:var(--muted);background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-pill);padding:3px 9px;white-space:normal;line-height:1.2;text-align:center;transition:opacity .3s}
.screen-version.hide{opacity:0}
/* Reserve the corner so Home and the version never cover a card or the slate. */
.stage{padding-top:max(80px,calc(env(safe-area-inset-top) + 70px))}
/* On a phone, keep video tools clear of the Home/version strip. */
@media(max-width:600px){
  #tools{top:max(68px,calc(env(safe-area-inset-top) + 54px));flex-wrap:wrap;justify-content:flex-end;max-width:calc(100% - 28px)}
  #banner{top:max(172px,calc(env(safe-area-inset-top) + 158px));width:max-content;max-width:calc(100% - 28px);overflow-wrap:anywhere;border-radius:var(--sc-radius-md)}
  .card{padding:20px}
}
@media(prefers-reduced-motion:reduce){#hud,#tools,.home-link,.screen-version{transition:none}}
html[__SC_MOTION_ATTR__] #hud,html[__SC_MOTION_ATTR__] #tools,html[__SC_MOTION_ATTR__] .home-link,html[__SC_MOTION_ATTR__] .screen-version{transition:none}
@media(forced-colors:active){.home-link{border:2px solid ButtonText}}
/* #4444: lean-back (10-foot) focus for TV browsers: an always-visible ring and larger
   targets on wide screens, so a remote can drive /screen without a pointer. */
a:focus-visible{outline:3px solid var(--focus);outline-offset:3px}
@media(min-width:900px){button,.home-link{min-height:56px;font-size:1rem}#hud .title{font-size:1.35rem}}
/*STANDALONE_BUTTONS*/
</style></head><body>
<a class="home-link" id="homeLink" href="/" title="Back to the SmoothCast room"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24"><path d="M12 3.2 2.6 11a1 1 0 0 0 1.3 1.5l.8-.7V20a1 1 0 0 0 1 1h4.3v-5.5h4v5.5h4.3a1 1 0 0 0 1-1v-8.2l.8.7a1 1 0 1 0 1.3-1.5z"/></svg><span>Home</span></a><span class="sc-version screen-version" id="scVersion" aria-label="Host version __SC_VERSION__">__SC_VERSION__</span>
<div class="stage" id="loginView" hidden><form class="card" id="loginForm" autocomplete="off">
<div class="brand"><div class="logo" aria-hidden="true">__SC_SCREEN_JOIN_BRAND__</div><h1>Make this a SmoothCast screen</h1></div>
<p>Play movies and music from the room on this device. Nothing to install.</p>
<label for="name">Name this screen</label><input id="name" maxlength="32" placeholder="Living room TV" required>
<label for="pin"__SCREEN_PIN_LABEL_ATTRS__>House PIN shown in SmoothCast</label><input id="pin" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="one-time-code"__SCREEN_PIN_INPUT_ATTRS__>
<p class="err" id="loginError" role="alert"></p><button id="loginSubmit" type="submit">Join the room</button></form></div>

<div class="stage" id="startView" hidden><div class="card">
<div class="brand"><div class="logo" aria-hidden="true">__SC_SCREEN_START_BRAND__</div><h1 id="startName">Screen</h1></div>
<p>One tap lets this browser play sound and video when the room sends it something. You can leave it running; it reconnects by itself.</p>
<p class="err" id="startError" role="alert"></p><button id="startButton" type="button">Start screen</button></div></div>

<div class="stage" id="slate" hidden><div class="slate">
<p class="big"><span class="dot" id="dot"></span><span id="slateName">Screen</span></p>
<p id="slateText" role="status" aria-live="polite">Ready. Pick something in the room to play it here.</p>
<div class="join-qr" aria-label="Join this SmoothCast room">
<img src="/join-qr.png" width="180" height="180" alt="Scan this QR code to join the room on your phone">
<p>Or open <strong id="joinAddress"></strong> on the same Wi-Fi network.</p>
</div>
<p><button class="ghost" id="fsSlate" type="button">Full screen</button></p></div></div>

<div id="player" hidden><video id="video" playsinline preload="auto"></video>
<div id="audioArt" hidden><div class="bars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div><p class="big" id="audioTitle"></p></div>
<div id="karaokePitchView" hidden><output id="karaokePitchReadout" aria-label="Estimated live vocal pitch"></output></div><div id="karaokeView" hidden aria-label="Karaoke lyrics"><div id="karaokeCadence" hidden><div id="karaokeCadenceRail" aria-hidden="true"><i id="karaokeBall"></i></div><span id="karaokeCadenceLabel">Lyric timing guide</span></div><p id="karaokeLine"></p><p id="karaokeNext"></p></div>
<div id="banner" role="status" aria-live="polite" hidden></div>
<div id="tools"><button class="ghost" id="karaokeLoad" type="button" title="Load a timed LRC lyric file on this screen only">Karaoke…</button><input type="file" id="karaokeFile" accept=".lrc,text/plain" hidden>
<div id="karaokeControls" hidden><button class="ghost" id="karaokeEarlier" type="button" title="Show lyrics 0.25 seconds earlier">−¼ s</button><button class="ghost" id="karaokeLater" type="button" title="Show lyrics 0.25 seconds later">+¼ s</button><button class="ghost" id="karaokeAlign" type="button" title="Align the next displayed lyric to this exact playback position (within five seconds)">Align next line</button><button class="ghost" id="karaokeSave" type="button" title="Download a separate LRC copy with the corrected line and word timings">Save timing…</button><button class="ghost" id="karaokeCadenceToggle" type="button" aria-pressed="true" title="Show or hide the lyric timing ball; word timing is used only when supplied in the lyric file">Timing ball</button><button class="ghost" id="karaokeReset" type="button" title="Restore the timing from the lyric file">Reset timing</button><button class="ghost" id="karaokeClear" type="button">Close lyrics</button></div><span id="karaokeStatus" role="status" hidden></span><button class="ghost" id="karaokePitchToggle" type="button" title="Use this browser’s microphone for local pitch analysis only; no recording or monitoring">Pitch tuner…</button><label id="karaokePitchReference" hidden>Guide Hz <input id="karaokePitchGuide" type="number" min="75" max="1000" step="0.1" placeholder="Auto note" title="Optional fixed reference frequency, not the song melody"></label><span id="karaokePitchStatus" role="status" hidden></span><button class="ghost" id="fsButton" type="button">Full screen</button><button class="ghost" id="pipButton" type="button" hidden>Picture in picture</button></div>
<div id="hud"><div class="title" id="hudTitle"></div><div class="bar"><i id="hudBar"></i></div>
<div class="meta"><span id="hudState"></span><span id="hudTime"></span></div></div></div>

<script>
const MIMES=__MIMES__;
const READY="Ready. Pick something in the room to play it here.";
const $=id=>document.getElementById(id);
// Short address is text, never HTML; the QR contains the bound numeric endpoint.
$("joinAddress").textContent=location.host;
let csrf="",screenId="",seq=0,playSeq=0,current=null,started=false,polling=false,stopped=false;
let joining=false,starting=false;
let failures=0,hideTimer=null,wakeLock=null,fallbackTried=false;
const video=$("video");
const safe=(fn)=>{try{return fn()}catch(_){return undefined}};
const store={get:k=>safe(()=>localStorage.getItem(k))||"",set:(k,v)=>safe(()=>localStorage.setItem(k,v))};
function show(...ids){for(const id of["loginView","startView","slate","player"])$(id).hidden=!ids.includes(id)}
function clock(s){s=Math.max(0,Math.floor(Number(s)||0));const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s%60).padStart(2,"0")}
function capabilities(){return MIMES.filter(m=>{const el=m.startsWith("video")?video:document.createElement("audio");return !!safe(()=>el.canPlayType(m))})}
const REQUEST_TIMEOUT=8000,POLL_TIMEOUT=12000;
async function requestJSON(path,options,timeout=REQUEST_TIMEOUT){
  const controller=new AbortController();
  let timer;
  const deadline=new Promise((_,reject)=>{
    timer=setTimeout(()=>{
      reject(Error("The room did not respond. Check your connection and try again."));
      controller.abort();
    },timeout);
  });
  try{return await Promise.race([deadline,(async()=>{
    const r=await fetch(path,{...options,signal:controller.signal});
    let d={};try{d=await r.json()}catch(err){if(r.ok)throw err}
    if(!r.ok)throw Object.assign(Error(d.error||"The SmoothCast computer could not finish that. Check your connection and try again."),{status:r.status});
    return d;
  })()])}
  finally{clearTimeout(timer)}
}
async function api(method,path,body,timeout=REQUEST_TIMEOUT){
  const headers={};if(body!==undefined)headers["Content-Type"]="application/json";if(method!=="GET")headers["X-CSRF-Token"]=csrf;
  return requestJSON(path,{method,credentials:"same-origin",cache:"no-store",headers,body:body===undefined?undefined:JSON.stringify(body)},timeout)
}
async function login(e){
  e.preventDefault();if(joining)return;joining=true;
  const button=$("loginSubmit");button.disabled=true;button.textContent="Joining…";
  $("loginError").textContent="";const name=$("name").value.trim(),pin=$("pin").disabled?"":$("pin").value.trim();
  try{const d=await requestJSON("/api/login",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-SmoothCast-Client-Schema":"__SC_SCREEN_SCHEMA__","X-SmoothCast-Client-Build":"__SC_SCREEN_BUILD__"},body:JSON.stringify({pin,name})});
    if(!d.csrf)throw Error("Invalid room response. Please try again.");csrf=d.csrf;store.set("sc_screen_name",name);$("pin").value="";await enter(name)}
  catch(err){$("loginError").textContent=err.message||"Could not join. Please try again."}
  finally{joining=false;button.disabled=false;button.textContent="Join the room"}}
async function enter(name){
  $("startName").textContent=name;$("slateName").textContent=name;$("startError").textContent="";show("startView");
  if(started)await begin();}
async function register(){
  const name=$("slateName").textContent||"Screen";
  const d=await api("POST","/api/screens",{name,capabilities:capabilities(),claim:safe(()=>sessionStorage.getItem("sc_screen_id"))||undefined});
  reportSlot=null;screenId=d.screen.id;seq=d.screen.seq;playSeq=d.screen.play_seq;$("slateName").textContent=d.screen.name;
  safe(()=>sessionStorage.setItem("sc_screen_id",screenId))}
async function begin(){
  if(starting||started)return;
  starting=true;const button=$("startButton");button.disabled=true;button.textContent="Connecting…";
  $("startError").textContent="";
  try{await register()}
  catch(err){if(err.status===401||err.status===403){relogin();return}
    $("startError").textContent="Could not start this screen. Check your connection and try again.";
    return}
  finally{starting=false;button.disabled=false;button.textContent="Start screen"}
  started=true;stopped=false;show("slate");setSlate(READY,"ok");keepAwake();loop();heartbeat()}
function relogin(){reportSlot=null;csrf="";screenId="";started=false;globalThis.scKaraokeSync?.();show("loginView");$("loginError").textContent="Your session ended. Join the room again."}
function slateLayout(queueEmpty){$("slate").classList.toggle("corner",queueEmpty===false);$("slate").classList.toggle("empty",queueEmpty===true)}
function setSlate(text,tone){$("slateText").textContent=text;$("dot").className="dot"+(tone==="bad"?" bad":tone==="warn"?" warn":"")}
const DIM_HINT="Your browser may still dim the screen. For an iPad on a stand, turn on Guided Access in its Settings to keep it awake.";
function dimHint(){if(store.get("sc_dim_hint"))return;store.set("sc_dim_hint","1");banner(DIM_HINT);setTimeout(()=>{if($("banner").textContent===DIM_HINT)banner("")},9000)}
async function keepAwake(){if(!("wakeLock"in navigator)){dimHint();return}try{wakeLock=await navigator.wakeLock.request("screen");wakeLock.addEventListener("release",()=>{wakeLock=null})}catch(_){dimHint()}}
if(safe(()=>document.pictureInPictureEnabled&&video.requestPictureInPicture)){$("pipButton").hidden=false;$("pipButton").addEventListener("click",e=>{e.stopPropagation();safe(()=>document.pictureInPictureElement?document.exitPictureInPicture():video.requestPictureInPicture())})}
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&started&&!wakeLock)keepAwake()});
async function loop(){
  if(polling)return;polling=true;
  while(started&&!stopped){
    try{const d=await api("GET",`/api/screens/${screenId}/poll?since=${seq}&wait=8`,undefined,POLL_TIMEOUT);
      if(failures){failures=0;banner("");if(!current)setSlate(READY,"ok")}
      if(d.resync){seq=d.resync.from;stopPlayback()}
      for(const o of d.orders){if(o.seq>seq){seq=o.seq;apply(o)}}
      slateLayout(d.queue_empty)
    }catch(err){
      if(err.status===401||err.status===403){polling=false;return relogin()}
      if(err.status===404){try{await register();continue}catch(registerError){if(registerError.status===401||registerError.status===403){polling=false;return relogin()}}}
      failures++;banner("Reconnecting to the room…");if(!current)setSlate("Reconnecting to the room…","warn");
      await new Promise(r=>setTimeout(r,Math.min(10000,500*2**Math.min(failures,5))))}}
  polling=false}
function banner(text){const b=$("banner");b.textContent=text;b.hidden=!text}
function apply(o){
  if(o.kind==="play"){playSeq=o.seq;current={...o,fell:false};fallbackTried=false;resetRecovery();load(o.url,o.start||0,o.route&&o.route.mode==="transcode");
    $("hudTitle").textContent=o.title;$("audioTitle").textContent=o.title;
    const audio=o.route&&o.route.kind==="audio";video.style.visibility=audio?"hidden":"visible";$("audioArt").hidden=!audio;
    show("player");globalThis.scKaraokeSync?.();banner("");wake()}
  else if(o.kind==="pause"){pauseRequested=true;cancelRecovery();video.pause()}
  else if(o.kind==="resume"){
    pauseRequested=false;
    if(transcoded&&video.error?.code===2)recover();else tryPlay();
  }
  else if(o.kind==="seek"&&current){seekTo(o.value)}
  else if(o.kind==="volume"){video.volume=o.value/100}
  else if(o.kind==="stop"){playSeq=o.seq;stopPlayback()}
  else if(o.kind==="board"&&typeof o.url==="string"&&o.url.startsWith("/superquiz/tv?")){
    // Show the SuperQuiz board. An order is followed once, so coming back here does not bounce.
    const mark=screenId+":"+o.seq;
    if(safe(()=>sessionStorage.getItem("sc_board_order"))!==mark){safe(()=>sessionStorage.setItem("sc_board_order",mark));safe(()=>sessionStorage.setItem("sc_board_resume",$("slateName").textContent));report(true,o.seq);setTimeout(()=>location.assign(o.url),200);return}
  }
  report(true,o.seq)}
const RECOVERY_ERROR="Playback stalled on this screen. Stop and start again.";
let transcoded=false,baseStart=0,activeUrl=null,recoverBudget=2,recoveryFailed=false;
let recoverAt=-Infinity,stallTimer=null,progressMark=0,pauseRequested=false;
function cancelRecovery(){
  clearTimeout(stallTimer);stallTimer=null;
}
function resetRecovery(){
  cancelRecovery();recoverBudget=2;recoveryFailed=false;recoverAt=-Infinity;pauseRequested=false;
}
function load(url,start,convert){
  activeUrl=url;transcoded=!!convert;baseStart=start||0;progressMark=0;cancelRecovery();
  const src=convert?url+(url.includes("?")?"&":"?")+"start="+encodeURIComponent(baseStart):url;
  video.src=src;video.load();
  if(!convert&&baseStart){video.addEventListener("loadedmetadata",()=>{safe(()=>{video.currentTime=baseStart})},{once:true})}
  tryPlay()}
async function tryPlay(){if(pauseRequested||recoveryFailed)return;try{await video.play()}catch(err){if(err&&err.name==="NotAllowedError"){banner("Tap the screen to start playback")}}}
function position(){return transcoded?baseStart+(video.currentTime||0):(video.currentTime||0)}
function seekTo(t){if(recoveryFailed)return;t=Math.max(0,Number(t)||0);if(transcoded){load(activeUrl,t,true)}else{safe(()=>{video.currentTime=t})}}
function stopPlayback(){current=null;globalThis.scKaraokeSync?.();activeUrl=null;transcoded=false;baseStart=0;resetRecovery();video.pause();video.removeAttribute("src");video.load();show("slate");setSlate(READY,"ok")}
document.addEventListener("click",()=>{if(current&&video.paused&&!$("banner").hidden)tryPlay();wake()});
function state(){
  if(!current)return"idle";if(recoveryFailed)return"error";if(pauseRequested)return"paused";
  if(video.error)return video.error.code===2&&canRecover()?"buffering":"error";
  if(video.ended)return"ended";
  if(video.paused)return video.readyState<3&&video.currentTime===0?"loading":"paused";
  return video.readyState<3?"buffering":"playing"}
let reportSlot=null;
function report(force,ack){
  if(!screenId||!csrf)return;
  if(!reportSlot||reportSlot.id!==screenId||reportSlot.session!==csrf){
    reportSlot={id:screenId,session:csrf,generation:playSeq,ack:0,ended:false,
                lastState:"",lastReport:0,terminal:[],pending:null,sending:false};
  }
  const slot=reportSlot,s=state(),now=Date.now();
  if(slot.generation!==playSeq){
    slot.generation=playSeq;slot.ended=false;slot.lastState="";slot.terminal=[];slot.pending=null;
  }
  if(ack!==undefined)slot.ack=Math.max(slot.ack,ack);
  if(slot.ended&&s!=="ended"&&ack===undefined)return;
  if(!force&&s===slot.lastState&&now-slot.lastReport<2000)return;
  slot.lastReport=now;slot.lastState=s;slot.ended=s==="ended";
  const body={state:s,position:position(),duration:(current&&current.duration)||(isFinite(video.duration)&&!transcoded?video.duration:0),volume:Math.round(video.volume*100),play_seq:playSeq};
  if(s==="error")body.error=errorText();
  if(s==="ended"||s==="error"){
    // A terminal transition supersedes progress but must reach the room
    // in order, even when a previous POST is still waiting for a reply.
    slot.pending=null;
    const index=slot.terminal.findIndex(item=>item.state===s);
    if(index===-1)slot.terminal.push(body);else slot.terminal[index]=body;
  }else slot.pending=body;
  if(!slot.sending)void flushReports(slot);
}
async function flushReports(slot){
  slot.sending=true;
  while(slot===reportSlot&&(slot.terminal.length||slot.pending)){
    const body=slot.terminal.length?slot.terminal.shift():slot.pending;
    if(body===slot.pending)slot.pending=null;
    if(slot.ack)body.ack=slot.ack;
    try{await api("POST","/api/screens/"+slot.id+"/report",body)}
    catch(err){if(slot===reportSlot&&(err.status===401||err.status===403))relogin()}
  }
  slot.sending=false;
}
function errorText(){if(recoveryFailed)return RECOVERY_ERROR;const c=video.error&&video.error.code;return c===3||c===4?"This device cannot decode that file":c===2?"Network problem while loading":"Playback failed"}
let beat=null;function heartbeat(){if(!beat)beat=setInterval(()=>{if(started)report(false);hud()},1000)}
function hud(){
  if(!current)return;const dur=current.duration||(isFinite(video.duration)&&!transcoded?video.duration:0),pos=position();
  $("hudBar").style.width=dur?Math.min(100,pos/dur*100)+"%":"0";
  $("hudTime").textContent=clock(pos)+(dur?" / "+clock(dur):"");
  const s=state();$("hudState").textContent=s==="playing"?"Playing":s==="paused"?"Paused":s==="buffering"||s==="loading"?"Loading…":s==="ended"?"Finished":"";
  $("audioArt").classList.toggle("paused",s!=="playing")}
video.addEventListener("playing",()=>{
  if(!recoveryFailed&&!pauseRequested){banner("");report(true)}
});
video.addEventListener("timeupdate",()=>{
  if(!canRecover()||video.paused||video.seeking||video.currentTime-progressMark<1)return;
  // Measure playback within this load. Reload and seek offsets cannot count
  // as forward playback or replenish the retry budget.
  progressMark=video.currentTime;recoverBudget=2;cancelRecovery();
});
video.addEventListener("pause",()=>{cancelRecovery();if(!recoveryFailed)report(true)});
video.addEventListener("ended",()=>{cancelRecovery();if(!recoveryFailed)report(true)});
video.addEventListener("waiting",()=>{if(!recoveryFailed)report(true);scheduleRecovery()});
video.addEventListener("stalled",()=>scheduleRecovery());
video.addEventListener("error",()=>{
  if(!current||pauseRequested||recoveryFailed)return;
  // Direct play failed on codecs the browser could not decode: let the host convert.
  if(!transcoded&&current.fallback&&!fallbackTried){fallbackTried=true;banner("Converting for this screen…");load(current.fallback,position(),true);return}
  if(transcoded&&video.error&&video.error.code===2){
    const delay=4000-(Date.now()-recoverAt);
    if(delay<=0)recover();else scheduleRecovery(delay);
    return;
  }
  report(true);
});
function canRecover(){
  return current&&transcoded&&activeUrl&&!pauseRequested&&!recoveryFailed&&!video.ended;
}
function scheduleRecovery(delay=15000){
  if(canRecover()&&stallTimer===null)stallTimer=setTimeout(recover,delay);
}
function recover(){
  cancelRecovery();
  if(!canRecover())return;
  if(recoverBudget<=0){
    recoveryFailed=true;video.pause();banner(RECOVERY_ERROR);report(true);
    return;
  }
  recoverBudget--;recoverAt=Date.now();load(activeUrl,position(),true);
}
function wake(){const hud=$("hud"),tools=$("tools"),home=$("homeLink"),ver=$("scVersion");hud.classList.remove("hide");tools.classList.remove("hide");home.classList.remove("hide");ver.classList.remove("hide");clearTimeout(hideTimer);
  hideTimer=setTimeout(()=>{if(!video.paused&&!$("player").hidden){hud.classList.add("hide");tools.classList.add("hide");home.classList.add("hide");ver.classList.add("hide")}},3500)}
document.addEventListener("pointermove",wake);
// One keydown listener keeps the full-screen shortcut and adds #4444 lean-back navigation.
document.addEventListener("keydown",e=>{
  wake();
  const tag=e.target&&e.target.tagName;
  const typing=tag==="INPUT"||tag==="TEXTAREA"||tag==="SELECT"||!!(e.target&&e.target.isContentEditable);
  if(e.altKey||e.ctrlKey||e.metaKey||e.shiftKey)return;
  if(!e.repeat&&!typing&&tag!=="BUTTON"&&(!$("slate").hidden||!$("player").hidden)&&(e.key==="f"||e.key==="F")){e.preventDefault();fullscreen();return}
  if(typing)return;
  if(e.key==="ArrowRight"||e.key==="ArrowDown"){if(navStep(1,e.key==="ArrowDown"))e.preventDefault()}
  else if(e.key==="ArrowLeft"||e.key==="ArrowUp"){if(navStep(-1,e.key==="ArrowUp"))e.preventDefault()}
  else if(e.key==="Escape"){
    if(document.fullscreenElement){document.exitFullscreen()}
    else if(document.activeElement&&document.activeElement!==document.body){document.activeElement.blur()}
    else{return}
    e.preventDefault();
  }
  else if(e.key==="Enter"&&(!document.activeElement||document.activeElement===document.body)){if(navStep(1))e.preventDefault()}
});
function fullscreen(){const el=document.documentElement;if(document.fullscreenElement){document.exitFullscreen()}else if(el.requestFullscreen){el.requestFullscreen().catch(()=>{})}}
$("fsButton").addEventListener("click",e=>{e.stopPropagation();fullscreen()});$("fsSlate").addEventListener("click",fullscreen);
// #4444: lean-back D-pad navigation for TV browsers. Arrow keys move focus across the
// visible primary controls, Enter activates the focused control (native button/link
// behaviour) and Escape exits full screen or clears focus. Hidden views are skipped so
// no invisible control can trap the remote.
function navControls(){
  if(typeof document.querySelectorAll!=="function")return [];
  return [...document.querySelectorAll("a[href],button,input,select")]
    .filter(el=>!el.disabled&&!el.hidden&&el.tabIndex>=0
      &&getComputedStyle(el).visibility==="visible"
      &&typeof el.getClientRects==="function"&&el.getClientRects().length>0
      &&((el.classList&&el.classList.contains("home-link"))
        ||(typeof el.closest==="function"&&!!el.closest("#loginView,#startView,#slate,#tools,#hud,#player"))));
}
function navStep(dir,vertical=false){
  const list=navControls();
  if(!list.length)return false;
  const at=list.indexOf(document.activeElement);
  let i=at<0?(dir>0?0:list.length-1):(at+dir+list.length)%list.length;
  if(at>=0){
    const from=list[at].getBoundingClientRect();
    let best=Infinity;
    for(let n=0;n<list.length;n++){
      if(n===at)continue;
      const rect=list[n].getBoundingClientRect();
      const dx=(rect.left+rect.right-from.left-from.right)/2;
      const dy=(rect.top+rect.bottom-from.top-from.bottom)/2;
      const forward=dir*(vertical?dy:dx);
      if(forward<=0)continue;
      // Prefer nearby controls along the intended axis. At an edge, retain
      // the original circular focus order so every control remains reachable.
      const score=forward+2*Math.abs(vertical?dx:dy);
      if(score<best){best=score;i=n}
    }
  }
  list[i].focus();
  return true;
}
$("startButton").addEventListener("click",begin);
$("loginForm").addEventListener("submit",login);
window.addEventListener("pagehide",()=>{if(screenId&&csrf)safe(()=>fetch(`/api/screens/${screenId}`,{method:"DELETE",credentials:"same-origin",keepalive:true,headers:{"X-CSRF-Token":csrf}}))});
$("name").value=store.get("sc_screen_name");show("loginView");
// Coming back from the SuperQuiz board: the room session is still good, so no PIN again.
async function resumeFromBoard(){
  const name=safe(()=>sessionStorage.getItem("sc_board_resume"));
  if(!name)return;
  const done=()=>safe(()=>sessionStorage.removeItem("sc_board_resume"));
  try{const d=await requestJSON("/api/session",{credentials:"same-origin",cache:"no-store"});
    if(!d.csrf||joining||started)return;csrf=d.csrf;done();await enter(name);await begin()}
  catch(err){if(err.status===401)done()}
}
resumeFromBoard();
// #9594: screen-local timed lyrics. Never upload, fetch or guess vocal timing.
function parseKaraokeLrc(text){
  if(typeof text!=="string"||text.length>524288)return [];
  const stamp=/^(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?$/;
  const seconds=value=>{const m=stamp.exec(value);return m?60*Number(m[1])+Number(m[2])+Number("0."+(m[3]||"0")):null};
  const rawLines=text.replace(/^\uFEFF/,"").split(/\r\n|\r|\n/),lines=[];
  let offset=0,wordBudget=20000;
  for(const raw of rawLines){
    const m=/^\[offset:([+-]?\d{1,6})\]$/i.exec(raw.trim());
    if(m)offset=Math.max(-60,Math.min(60,Number(m[1])/1000));
  }
  for(const raw of rawLines){
    let body=raw.trim(),times=[];
    while(body.startsWith("[")){
      const m=/^\[([^\]]+)\]/.exec(body);if(!m)break;
      const t=seconds(m[1]);if(t===null)break;
      times.push(t);body=body.slice(m[0].length);
      if(times.length>=5000)break;
    }
    if(!times.length)continue;
    body=body.trim();
    const parts=body.split(/<(\d{1,3}:[0-5]\d(?:[.:]\d{1,3})?)>/),words=[];
    if(parts[0])words.push({t:times[0],text:parts[0]});
    for(let i=1;i+1<parts.length;i+=2)if(parts[i+1])words.push({t:seconds(parts[i]),text:parts[i+1]});
    const timed=parts.length>1&&words.every((w,i)=>w.t>=times[0]&&(!i||w.t>=words[i-1].t));
    const plain=parts.filter((_,i)=>i%2===0).join("").slice(0,500);
    const eligible=timed&&words.reduce((n,w)=>n+w.text.length,0)<=500;
    for(const t of times){
      if(lines.length>=5000)break;
      const useWords=eligible&&words.length<=wordBudget;
      if(useWords)wordBudget-=words.length;
      lines.push({t:Math.max(0,t+offset),text:plain,words:useWords?words.map(w=>({t:Math.max(0,w.t+t-times[0]+offset),text:w.text})):[]});
    }
    if(lines.length>=5000)break;
  }
  return lines.sort((a,b)=>a.t-b.t);
}
// The next displayed line is the only target: never guess which lyric was sung.
function karaokeAlign(lines,pos,delay){
  if(!Number.isFinite(pos)||pos<0||!Number.isFinite(delay))return null;
  const next=lines[karaokeAt(lines,pos,delay).line+1];
  if(!next)return null;
  const correction=pos-next.t;
  return Math.abs(correction)<=5?correction:null;
}
// Save a separate, portable copy. Refuse timing the LRC parser cannot round-trip.
function karaokeExport(lines,delay){
  if(!lines.length||!Number.isFinite(delay)||Math.abs(delay)>5)return null;
  const stamp=t=>{
    const ms=Math.round((t+delay)*1000);
    if(!Number.isSafeInteger(ms)||ms<0||ms>=60000000)return null;
    const pad=(n,w)=>String(n).padStart(w,"0");
    return pad(Math.floor(ms/60000),2)+":"+pad(Math.floor(ms/1000)%60,2)+"."+pad(ms%1000,3);
  };
  const output=[];
  for(const row of lines){
    const first=stamp(row.t);if(first===null)return null;
    let body=row.text;
    if(row.words.length){
      const words=[];
      for(const word of row.words){
        const at=stamp(word.t);if(at===null)return null;
        words.push("<"+at+">"+word.text);
      }
      body=words.join("");
    }
    output.push("["+first+"]"+body);
  }
  const text=output.join("\n")+"\n";
  if(new TextEncoder().encode(text).length>524288)return null;
  return text;
}
// Bounded monophonic fundamental estimator (YIN-style cumulative difference).
// A low periodicity error is evidence of a periodic signal, not a singer identity.
function karaokePitch(samples,rate){
  if(!samples||samples.length>4096||samples.length<256||!Number.isFinite(rate)||rate<8000||rate>96000)return null;
  const stride=Math.max(1,Math.floor(rate/12000)),hz=rate/stride;
  const n=Math.floor(samples.length/stride),x=new Float64Array(n);
  let mean=0;
  for(let i=0;i<n;i++){
    let sum=0;for(let j=0;j<stride;j++){const v=samples[i*stride+j];if(!Number.isFinite(v))return null;sum+=v}
    x[i]=sum/stride;mean+=x[i];
  }
  mean/=n;let energy=0;
  for(let i=0;i<n;i++){x[i]-=mean;energy+=x[i]*x[i]}
  if(Math.sqrt(energy/n)<0.006)return null;
  const lo=Math.max(2,Math.floor(hz/1000)),hi=Math.min(Math.ceil(hz/75),Math.floor(n/2)-1);
  if(hi<=lo+2)return null;
  const span=n-hi,d=new Float64Array(hi+1);let running=0;
  d[0]=1;
  for(let lag=1;lag<=hi;lag++){
    let diff=0;for(let j=0;j<span;j++){const delta=x[j]-x[j+lag];diff+=delta*delta}
    running+=diff;d[lag]=running>0?diff*lag/running:1;
  }
  let best=-1;
  for(let lag=lo;lag<hi;lag++)if(d[lag]<0.15){
    while(lag+1<hi&&d[lag+1]<d[lag])lag++;
    best=lag;break;
  }
  if(best<=1||best>=hi)return null;
  const a=d[best-1],b=d[best],c=d[best+1],curve=a-2*b+c;
  const delta=curve>1e-12?Math.max(-0.5,Math.min(0.5,0.5*(a-c)/curve)):0;
  const frequency=hz/(best+delta);
  return frequency>=75&&frequency<=1000?{hz:frequency,periodicity:1-b}:null;
}
function karaokePitchNote(hz,reference){
  if(!Number.isFinite(hz)||hz<75||hz>1000)return null;
  const midi=Math.round(69+12*Math.log2(hz/440)),names=["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"];
  const target=Number.isFinite(reference)&&reference>=75&&reference<=1000?reference:440*2**((midi-69)/12);
  return {note:names[midi%12]+(Math.floor(midi/12)-1),cents:1200*Math.log2(hz/target)};
}
function karaokeAt(lines,pos,delay=0){
  if(!Number.isFinite(pos)||!Number.isFinite(delay))return {line:-1,word:-1};
  const t=pos-Math.max(-5,Math.min(5,delay));
  function last(items){let lo=0,hi=items.length;while(lo<hi){const mid=(lo+hi)>>>1;if(items[mid].t<=t)lo=mid+1;else hi=mid}return lo-1}
  const line=last(lines);return {line,word:line<0?-1:last(lines[line].words)};
}
// A timing guide, not beat detection: only authored lyric onsets are evidence.
// Positions are word slots; elapsed time between them follows the source clock.
function karaokeCadence(lines,pos,delay){
  if(!Number.isFinite(pos)||!Number.isFinite(delay)||pos<0||!lines.length)return null;
  const t=pos-Math.max(-5,Math.min(5,delay)),at=karaokeAt(lines,pos,delay);
  const row=lines[at.line],next=lines[at.line+1];
  const entry=(when,kind,progress=0)=>{
    const remaining=when-t;
    if(remaining<0||remaining>1.5)return null;
    return {kind,progress,lift:Math.sin(Math.PI*(1-remaining/1.5)),remaining};
  };
  if(!row)return next?.text?entry(next.t,"line-entry"):null;
  const words=row.words;
  if(words.length&&row.text){
    const first=words[at.word],following=words[at.word+1];
    const last=words.length-1,slot=i=>last?i/last:0.5;
    if(!first&&following)return entry(following.t,"word-entry",slot(0));
    if(first&&following&&(!next||following.t<next.t)){
      const interval=following.t-first.t;
      if(interval>0&&interval<=2.5){
        const phase=Math.max(0,Math.min(1,(t-first.t)/interval));
        return {kind:"word-timed",anchor:slot(at.word),progress:slot(at.word)+phase*(slot(at.word+1)-slot(at.word)),
          lift:Math.sin(Math.PI*phase),remaining:following.t-t};
      }
      if(interval>2.5)return entry(following.t,"word-entry",slot(at.word+1));
    }
    // No fabricated end time for the final word. Mark its onset briefly.
    if(first&&t-first.t<0.25)return {kind:"word-onset",progress:slot(at.word),lift:0,remaining:0};
  }
  // Plain LRC provides only a line onset. Do not interpolate fictional words.
  if(!words.length&&row.text&&t-row.t<0.25)return {kind:"line-onset",progress:0.5,lift:0,remaining:0};
  return next?.text?entry(next.t,"line-entry"):null;
}
(()=>{
  const picker=$("karaokeFile"),load=$("karaokeLoad"),view=$("karaokeView"),controls=$("karaokeControls"),
        line=$("karaokeLine"),next=$("karaokeNext"),note=$("karaokeStatus");
  if(!picker||!load||!view||!controls||!line||!next||!note)return;
  let owner=null,session="",lines=[],delay=0,revision=0,painted="",guideEnabled=true,frame=null;
  const cadence=$("karaokeCadence"),ball=$("karaokeBall"),cadenceLabel=$("karaokeCadenceLabel"),guideToggle=$("karaokeCadenceToggle");
  function stopFrame(){if(frame!==null){cancelAnimationFrame(frame);frame=null}}
  const reduced=()=>Boolean(document.documentElement?.hasAttribute("data-sc-reduce-motion")||
    (typeof matchMedia==="function"&&matchMedia("(prefers-reduced-motion: reduce)").matches));
  function drawCadence(){
    if(!cadence||!ball||!cadenceLabel)return;
    const visible=guideEnabled&&owner===current&&session===csrf&&lines.length&&!video.ended&&!document.hidden;
    const state=visible?karaokeCadence(lines,position(),delay):null;
    cadence.hidden=!state;
    if(!state)return;
    const still=reduced();
    ball.style.setProperty("--cadence-x",(100*(still?(state.anchor??state.progress):state.progress)).toFixed(2)+"%");
    ball.style.setProperty("--cadence-y",still?"0px":(-14*state.lift).toFixed(2)+"px");
    const label=state.kind.endsWith("entry")?(state.kind==="word-entry"?"Next word":"Next line")+" · "+state.remaining.toFixed(1)+" s"
      :state.kind==="line-onset"?"Line entry · line timing only":"Word-timed guide";
    if(cadenceLabel.textContent!==label)cadenceLabel.textContent=label;
  }
  function scheduleCadence(){
    drawCadence();
    if(!guideEnabled||!owner||!session||owner!==current||session!==csrf||!lines.length||video.paused||video.ended||document.hidden||reduced()){stopFrame();return}
    if(frame===null&&typeof requestAnimationFrame==="function")frame=requestAnimationFrame(()=>{frame=null;scheduleCadence()});
  }
  function message(text){note.textContent=text;note.hidden=!text}
  function clear(){
    revision++;lines=[];delay=0;painted="";picker.value="";
    stopFrame();if(cadence)cadence.hidden=true;
    controls.hidden=true;view.hidden=true;line.textContent="";next.textContent="";message("");
  }
  function sync(){
    globalThis.scKaraokePitchSync?.();
    if(owner!==current||session!==csrf){clear();owner=current;session=csrf}
    scheduleCadence();
    if(!owner||!session||!lines.length||video.ended){view.hidden=true;return}
    const at=karaokeAt(lines,position(),delay),key=at.line+":"+at.word;
    view.hidden=false;
    if(key===painted)return;
    painted=key;
    const row=lines[at.line];
    line.textContent=row?row.text:"";
    if(row&&row.words.length){
      line.textContent="";
      row.words.forEach((w,i)=>{const span=document.createElement("span");span.textContent=w.text;
        if(i<=at.word)span.className="sung";line.append(span)});
    }
    line.hidden=!row||!row.text;
    next.textContent=lines[at.line+1]?.text||"";next.hidden=!next.textContent;
  }
  globalThis.scKaraokeSync=sync;
  load.addEventListener("click",event=>{event.stopPropagation();sync();if(owner&&session)picker.click()});
  picker.addEventListener("change",async()=>{
    sync();const file=picker.files?.[0],ticket=++revision,track=owner,token=session;
    picker.value="";
    if(!file||!track||!token)return;
    if(file.size>524288){message("Choose a timed LRC file under 512 KiB.");return}
    try{
      const parsed=parseKaraokeLrc(await file.text());
      if(ticket!==revision||current!==track||csrf!==token)return;
      if(!parsed.length){message("No timed lyrics found. Choose a timestamped LRC file.");return}
      lines=parsed;delay=0;painted="";controls.hidden=false;message("Lyrics timing: 0.00 s");sync();
    }catch(_){if(ticket===revision&&current===track&&csrf===token)message("Could not read the lyric file.")}
  });
  function setDelay(value){sync();if(!lines.length)return;delay=Math.max(-5,Math.min(5,value));message("Lyrics timing: "+(delay>0?"+":"")+delay.toFixed(2)+" s");sync()}
  function nudge(delta){setDelay(delay+delta)}
  $("karaokeEarlier").addEventListener("click",e=>{e.stopPropagation();nudge(-0.25)});
  $("karaokeLater").addEventListener("click",e=>{e.stopPropagation();nudge(0.25)});
  $("karaokeAlign").addEventListener("click",e=>{
    e.stopPropagation();sync();if(!lines.length)return;
    const corrected=karaokeAlign(lines,position(),delay);
    if(corrected===null){message("No next lyric within five seconds of its original timing.");return}
    setDelay(corrected);
  });
  $("karaokeSave").addEventListener("click",e=>{
    e.stopPropagation();sync();if(!lines.length)return;
    const data=karaokeExport(lines,delay);
    if(data===null){message("Adjusted lyrics cannot be saved in LRC format. Try a smaller timing correction.");return}
    const link=document.createElement("a"),url=URL.createObjectURL(new Blob([data],{type:"text/plain;charset=utf-8"}));
    link.href=url;link.download="karaoke-adjusted.lrc";
    document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
  });
  guideToggle?.addEventListener("click",e=>{
    e.stopPropagation();guideEnabled=!guideEnabled;guideToggle.setAttribute("aria-pressed",String(guideEnabled));scheduleCadence();
  });
  document.addEventListener?.("visibilitychange",sync);
  $("karaokeReset").addEventListener("click",e=>{e.stopPropagation();setDelay(0)});
  $("karaokeClear").addEventListener("click",e=>{e.stopPropagation();clear()});
  for(const event of ["timeupdate","seeking","seeked","loadedmetadata","playing","pause","ended","emptied"])video.addEventListener(event,sync);
  sync();
})();
// Explicit opt-in pitch practice, independent of playback and the lyric file.
(()=>{
  if(typeof navigator==="undefined"||typeof window==="undefined")return;
  const toggle=$("karaokePitchToggle"),view=$("karaokePitchView"),readout=$("karaokePitchReadout"),
    guide=$("karaokePitchGuide"),reference=$("karaokePitchReference"),status=$("karaokePitchStatus");
  if(!toggle||!view||!readout||!guide||!reference||!status)return;
  let active=null;
  const message=text=>{status.textContent=text;status.hidden=!text};
  const stopTracks=stream=>{for(const track of stream?.getTracks()||[])track.stop()};
  function stop(text=""){
    const run=active;active=null;
    if(run){clearInterval(run.timer);stopTracks(run.stream);if(run.context)void run.context.close().catch(()=>{})}
    toggle.textContent="Pitch tuner…";reference.hidden=true;view.hidden=true;readout.textContent="";message(text);
  }
  function owns(run){return active===run&&run.item===current&&run.session===csrf&&!document.hidden&&!video.ended}
  function sync(){if(active&&!owns(active))stop()}
  globalThis.scKaraokePitchSync=sync;
  function sample(run){
    if(!owns(run)){sync();return}
    try{
      const track=run.stream.getAudioTracks()[0];
      if(!track||track.readyState!=="live"){stop("Audio input ended.");return}
      if(track.muted||run.context.state!=="running"){readout.textContent="Input unavailable";return}
      run.analyser.getFloatTimeDomainData(run.samples);
      const pitch=karaokePitch(run.samples,run.context.sampleRate);
      if(!pitch){readout.textContent="No clear note";return}
      const target=guide.valueAsNumber, note=karaokePitchNote(pitch.hz,target);
      const fixed=Number.isFinite(target)&&target>=75&&target<=1000;
      if(!note)return;
      const cents=Math.round(note.cents);
      readout.textContent=note.note+" · "+pitch.hz.toFixed(1)+" Hz · "+(cents>0?"+":"")+cents+" cents "+(fixed?"to guide":"to nearest note");
    }catch(_){stop("Pitch analysis stopped.")}
  }
  toggle.addEventListener("click",async event=>{
    event.stopPropagation();sync();
    if(active){stop("Pitch tuner stopped.");return}
    if(!current||!csrf||document.hidden||video.ended)return;
    const Audio=window.AudioContext||window.webkitAudioContext;
    if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia||!Audio){
      message("Pitch tuner needs a secure browser with microphone access.");return;
    }
    const run={item:current,session:csrf};active=run;toggle.textContent="Cancel pitch tuner";
    message("Waiting for microphone permission. Audio stays on this device.");
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false},video:false});
      if(!owns(run)){stopTracks(stream);if(active===run)stop();return}
      run.stream=stream;run.context=new Audio();
      await run.context.resume();
      if(!owns(run)){if(active===run)stop();return}
      const analyser=run.analyser=run.context.createAnalyser();
      analyser.fftSize=run.context.sampleRate>48000?4096:2048;
      run.samples=new Float32Array(analyser.fftSize);
      run.source=run.context.createMediaStreamSource(stream);run.source.connect(analyser); // never connect to destination
      for(const track of stream.getAudioTracks())track.addEventListener("ended",()=>{if(active===run)stop("Audio input ended.")});
      toggle.textContent="Stop pitch tuner";reference.hidden=false;view.hidden=false;
      message("Local pitch only. Choose a fixed guide or use the nearest note.");
      sample(run);if(active===run)run.timer=setInterval(()=>sample(run),100);
    }catch(_){if(active===run)stop("Microphone unavailable or permission declined.")}
  });
  document.addEventListener("visibilitychange",sync);
  window.addEventListener("pagehide",()=>stop());
  for(const event of ["ended","emptied"])video.addEventListener(event,sync);
})();
</script></body></html>
"""

_PANEL_HTML = r"""
<style>
#screensList .queue-actions{width:100%}
#screensList select{flex:1 1 100%;min-height:44px;max-width:100%;font:inherit;color:inherit;background:var(--input);border:1px solid var(--border);border-radius:var(--sc-radius-sm);padding:0 10px}
#screensList .queue-actions button{min-height:44px;min-width:44px;flex:1 1 auto}
#screensList .state-error{color:var(--danger)}
#screensList li[aria-busy="true"] button{cursor:wait}
#screensList button[aria-disabled="true"]{opacity:.65}
</style>
<section id="screensPanel" aria-labelledby="screensPanelHeading"><div class="row"><h2 id="screensPanelHeading" class="pane-title" tabindex="-1">Screens</h2><span id="screensCount" class="muted"></span></div>
<p>Any browser can be a screen or speaker for this room — no app, no account. Open <a href="/screen" target="_blank" rel="noopener">this room's screen page</a> on a TV, tablet or laptop and enter the House PIN only if one has been set. Tap Start screen once to allow sound.</p>
<ul id="screensList"><li class="empty">No screens yet. Open the screen page on a TV, tablet or laptop to add one.</li></ul>
<details class="help"><summary>How to use and control browser screens</summary><div class="help-body"><p><strong>Set up a screen:</strong> open the screen page on the device that will play sound or video, join with a name and the House PIN if required, then choose Start screen on that device.</p><p><strong>Choose from queue</strong> selects an item already in Up Next. <strong>Play</strong> starts it on that individual screen, not the main room TV. Pause, Resume and Stop affect only the named screen.</p><p>If a screen is not responding, controls remain unavailable until it reconnects. Add new media using the room's Find or Add files sections first.</p></div></details>
<p id="screensMsg" class="muted" role="status" aria-live="polite"></p></section>
<script>
(function(){
  const list=document.getElementById("screensList"),count=document.getElementById("screensCount"),msg=document.getElementById("screensMsg");
  if(!list)return;
  let items=[],seq=0,queueOptionsKey="";const choice=Object.create(null);
  const pendingScreenCommands=new Map();
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const clock=s=>{s=Math.max(0,Math.floor(Number(s)||0));return Math.floor(s/60)+":"+String(s%60).padStart(2,"0")};
  const COMMAND_TIMEOUT=8000;
  async function send(id,body){
    const key=String(id),session=csrf;
    if(pendingScreenCommands.get(key)?.session===session)return;
    const controller=new AbortController(),command={session};let timer;
    const owns=()=>csrf===session&&pendingScreenCommands.get(key)===command;
    pendingScreenCommands.set(key,command);refreshScreenPending(key);
    const name=screenById.get(key)?.name||"Screen";
    msg.textContent="Sending command to "+name+"…";
    try{
      const deadline=new Promise((_,reject)=>{
        timer=setTimeout(()=>{
          reject(Error("No confirmation from "+name+". Check its current state before trying again."));
          controller.abort();
        },COMMAND_TIMEOUT);
      });
      await Promise.race([deadline,(async()=>{
        const r=await fetch(`/api/screens/${encodeURIComponent(key)}/command`,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":session},signal:controller.signal,
          body:JSON.stringify({...body,command_id:`s${Date.now().toString(36)}-${(++seq).toString(36)}`})});
        const d=await r.json();if(!r.ok)throw Error(d.error||"Screen command failed");
      })()]);
      if(owns())msg.textContent=name+": command received; checking its state.";
    }catch(err){if(owns())msg.textContent=err.message||"No confirmation. Check the screen state before trying again."}
    finally{clearTimeout(timer);if(pendingScreenCommands.get(key)===command){pendingScreenCommands.delete(key);refreshScreenPending(key)}}
  }
  function updateScreenPlayButton(play,pick,ready){play.disabled=!ready||!pick.value}
  const label={idle:"Ready",loading:"Loading",playing:"Playing",paused:"Paused",buffering:"Buffering",ended:"Finished",error:"Problem"};
  const screenById=new Map();
  function markScreenPending(li,id){
    const busy=pendingScreenCommands.get(id)?.session===csrf;
    li.setAttribute("aria-busy",String(busy));
    for(const button of Array.from(li.children[1]?.children||[]).slice(1))button.setAttribute("aria-disabled",String(busy||!!button.disabled));
  }
  function refreshScreenPending(id){
    const row=Array.from(list.children).find(li=>li.dataset?.screenId===id);
    if(row)markScreenPending(row,id);
  }
  function makeScreenRow(sc){
    const key=String(sc.id),li=el("li","queue-item"),box=el("div");
    li.dataset.screenId=key;
    box.append(el("strong"),el("div","muted"));
    const actions=el("div","queue-actions"),pick=el("select");
    const play=el("button","tiny","Play"),toggle=el("button","secondary tiny","Pause"),stop=el("button","secondary tiny","Stop");
    pick.addEventListener("change",()=>{
      choice[key]=pick.value;
      updateScreenPlayButton(play,pick,!!screenById.get(key)?.ready);markScreenPending(li,key);
    });
    play.type="button";play.title="Play the selected shared-queue item on this screen, not the room TV";
    play.addEventListener("click",()=>{
      const current=screenById.get(key);
      if(!current?.ready){msg.textContent="Screen is not responding.";return}
      if(pick.value&&items.some(q=>String(q.id)===pick.value))void send(key,{action:"play",item:pick.value,follow:true});
      else msg.textContent="Pick something from the queue first.";
    });
    toggle.type="button";toggle.title="Pause or resume playback on this screen only";
    toggle.addEventListener("click",()=>{
      const current=screenById.get(key);
      if(current?.ready&&current.item)void send(key,{action:current.state==="paused"?"resume":"pause"});
    });
    stop.type="button";stop.title="Stop this screen without stopping the host TV";
    stop.addEventListener("click",()=>{
      const current=screenById.get(key);
      if(current?.ready&&current.item)void send(key,{action:"stop"});
    });
    actions.append(pick,play,toggle,stop);li.append(box,actions);
    return li;
  }
  function updateScreenRow(li,sc){
    const key=String(sc.id),[box,actions]=li.children,[head,info]=box.children,[pick,play,toggle,stop]=actions.children;
    head.textContent=sc.name+(sc.video?" · screen":" · speaker");
    info.className="muted"+(sc.state==="error"?" state-error":"");
    info.textContent=!sc.ready?"Not responding":(label[sc.state]||sc.state)+(sc.title?" — "+sc.title:"")+
      (sc.duration?" · Position "+clock(sc.position)+" · Length "+clock(sc.duration):"")+
      (sc.mode==="transcode"?" · converted by host":"")+
      (sc.state==="error"&&sc.error?" · "+sc.error:"");
    if(li.dataset.optionsKey!==queueOptionsKey){
      li.dataset.optionsKey=queueOptionsKey;
      const none=el("option","","Choose from queue");none.value="";
      const options=[none];
      for(const q of items){const o=el("option","",q.title);o.value=String(q.id);options.push(o)}
      pick.replaceChildren(...options);
    }
    const selection=String(choice[key]||"");
    const selected=items.some(q=>String(q.id)===selection)?selection:"";
    if(!selected)choice[key]="";
    if(pick.value!==selected)pick.value=selected;
    pick.setAttribute("aria-label","Choose what to play on "+sc.name);
    play.setAttribute("aria-label","Play selected queue item on "+sc.name);
    updateScreenPlayButton(play,pick,!!sc.ready);
    toggle.textContent=sc.state==="paused"?"Resume":"Pause";
    toggle.setAttribute("aria-label",(sc.state==="paused"?"Resume":"Pause")+" playback on "+sc.name);
    toggle.disabled=!sc.item||!sc.ready;
    stop.setAttribute("aria-label","Stop playback on "+sc.name);
    stop.disabled=!sc.item||!sc.ready;
    markScreenPending(li,key);
  }
  window.scRenderScreens=function(s){
    const screens=Array.isArray(s.screens)?s.screens:[];items=Array.isArray(s.queue)?s.queue:[];
    queueOptionsKey=JSON.stringify(items.map(q=>[q.id,q.title]));
    screenById.clear();for(const sc of screens)screenById.set(String(sc.id),sc);
    count.textContent=screens.length?screens.length+" connected":"";
    const focused=list.contains(document.activeElement)?document.activeElement:null;
    if(!screens.length){
      if(list.children.length!==1||list.firstElementChild?.className!=="empty")list.replaceChildren(el("li","empty","No screens yet. Open the screen page on a TV, tablet or laptop to add one."));
      if(focused)document.getElementById("screensPanelHeading").focus({preventScroll:true});
      for(const key of Object.keys(choice))delete choice[key];
      return;
    }
    const existing=new Map(Array.from(list.children).filter(li=>li.dataset?.screenId)
      .map(li=>[li.dataset.screenId,li]));
    const rows=[];
    for(const sc of screens){
      const key=String(sc.id),li=existing.get(key)||makeScreenRow(sc);
      updateScreenRow(li,sc);rows.push(li);
    }
    if(list.firstElementChild?.className==="empty")list.replaceChildren(...rows);
    else{
      rows.forEach((row,index)=>{
        const current=list.children[index]||null;
        if(current!==row)list.insertBefore(row,current);
      });
      for(const child of Array.from(list.children))if(!rows.includes(child))child.remove();
    }
    for(const key of Object.keys(choice))if(!screenById.has(key))delete choice[key];
    if(focused){
      if(list.contains(focused)){
        if(document.activeElement!==focused)focused.focus({preventScroll:true});
      }else document.getElementById("screensPanelHeading").focus({preventScroll:true});
    }
  };

})();
</script>
"""
