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
    import portal_screen_captions  # first use: keep these off the start-up import path
    import portal_screen_karaoke_js
    import portal_screen_prepare_js
    import portal_screen_sing
    import portal_screen_song
    import portal_screen_sound
    return (_SCREEN_HTML.replace("/*KARAOKE_JS*/\n", portal_screen_karaoke_js.KARAOKE_JS)
            .replace("/*KARAOKE_CSS*/\n", portal_screen_karaoke_js.CSS + portal_screen_sing.CSS)
            .replace("<!--KARAOKE_VIEW-->", portal_screen_karaoke_js.VIEW)
            .replace("<!--KARAOKE_OPEN-->", portal_screen_karaoke_js.OPEN)
            .replace("<!--KARAOKE_PANEL-->", portal_screen_karaoke_js.PANEL)
            .replace("<!--SING_LANE-->", portal_screen_sing.LANE)
            .replace("<!--SING_PANEL-->", portal_screen_sing.PANEL)
            .replace("<!--SONG_PANEL-->", portal_screen_song.PANEL)
            .replace("<!--PREPARE_PANEL-->", portal_screen_prepare_js.PANEL)
            .replace("/*PREPARE_CSS*/\n", portal_screen_prepare_js.CSS)
            .replace("/*PREPARE_JS*/\n", portal_screen_prepare_js.PREPARE_JS)
            .replace("__MIMES__", KNOWN_MIMES_JS)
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
            .replace("/*STANDALONE_BUTTONS*/", STANDALONE_BUTTON_CSS)
            .replace("<!--SING_CARD-->", portal_screen_sing.CARD)
            .replace("</body></html>", portal_screen_sound.SCRIPT + portal_screen_song.SCRIPT + portal_screen_sing.SCRIPT + portal_screen_captions.PART + "</body></html>")).encode("utf-8")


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
/*KARAOKE_CSS*/
/*PREPARE_CSS*/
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
/* Home and the version strip lie above the video tools, so the tools go below them: a
   lyric button under the strip could be seen but not pressed. */
#tools{top:max(68px,calc(env(safe-area-inset-top) + 54px));flex-wrap:wrap;justify-content:flex-end;max-width:calc(100% - 28px)}
#banner{top:max(172px,calc(env(safe-area-inset-top) + 158px));width:max-content;max-width:calc(100% - 28px);overflow-wrap:anywhere;border-radius:var(--sc-radius-md)}
@media(max-width:600px){.card{padding:20px}}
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
<!--KARAOKE_VIEW-->
<div id="banner" role="status" aria-live="polite" hidden></div>
<div id="tools"><!--KARAOKE_OPEN--><button class="ghost" id="fsButton" type="button">Full screen</button><button class="ghost" id="pipButton" type="button" hidden>Picture in picture</button></div>
<!--KARAOKE_PANEL--><!--SING_CARD-->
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
      globalThis.scSongOrder?.(d.karaoke);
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
const CUT_ERROR="The room could not convert the rest of this film. Play it again, or choose another.";
let cutOff=0;   // the film broke off: milliseconds between tries to go on with it
let transcoded=false,baseStart=0,activeUrl=null,recoverBudget=2,recoveryFailed=false;
let recoverAt=-Infinity,stallTimer=null,progressMark=0,pauseRequested=false;
function cancelRecovery(){
  clearTimeout(stallTimer);stallTimer=null;
}
function resetRecovery(){
  cancelRecovery();recoverBudget=2;recoveryFailed=false;cutOff=0;recoverAt=-Infinity;pauseRequested=false;
}
// Whether a film that has played can still be asked for again.
function canTry(){return !!current&&transcoded&&!pauseRequested&&!recoveryFailed&&recoverBudget>0&&position()>(current.start||0)+1}
// The room says that this was not the end of the film: its conversion broke off, or could not begin.
function goOn(slot,rest){
  if(!current||!transcoded||recoveryFailed||!(video.ended||video.error))return;
  slot.ended=false;slot.lastState="";cutOff=rest*1000;
  // A media server that just went away is left alone for a while: asking at once would waste a try.
  if(rest>9){banner("Waiting for the rest of this film…");cancelRecovery();scheduleRecovery(cutOff)}else recover();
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
  if(video.error)return(video.error.code===2||cutOff)&&canRecover()?"buffering":"error";
  if(video.ended)return cutOff&&stallTimer!==null?"buffering":"ended";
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
  const body={state:s,position:position(),duration:(current&&current.duration)||(isFinite(video.duration)&&!transcoded?video.duration:0),volume:Math.round(video.volume*100),play_seq:playSeq,tries:canTry()};
  if(s==="error")body.error=errorText();
  const song=globalThis.scSongReport?.();if(song)body.karaoke=song;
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
    try{const said=await api("POST","/api/screens/"+slot.id+"/report",body);
      // The room knows whether an end was one: go on with the film, or say why it cannot.
      if(slot===reportSlot&&body.play_seq===playSeq){if(said?.again)goOn(slot,said.again);else if(said?.lost)banner(said.lost)}}
    catch(err){if(slot===reportSlot&&(err.status===401||err.status===403))relogin()}
  }
  slot.sending=false;
}
function errorText(){if(recoveryFailed)return cutOff?CUT_ERROR:RECOVERY_ERROR;const c=video.error&&video.error.code;return c===3||c===4?"This device cannot decode that file":c===2?"Network problem while loading":"Playback failed"}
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
  progressMark=video.currentTime;recoverBudget=2;cutOff=0;cancelRecovery();
});
// After an error the browser pauses by itself: that must not call off the next try.
video.addEventListener("pause",()=>{if(!video.error)cancelRecovery();if(!recoveryFailed)report(true)});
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
  if(cutOff){cancelRecovery();if(recoverBudget>0)scheduleRecovery(cutOff);else recover();return}
  report(true);
});
function canRecover(){
  return current&&transcoded&&activeUrl&&!pauseRequested&&!recoveryFailed&&(cutOff||!video.ended);
}
function scheduleRecovery(delay=15000){
  if(canRecover()&&stallTimer===null)stallTimer=setTimeout(recover,delay);
}
function recover(){
  cancelRecovery();
  if(!canRecover())return;
  if(recoverBudget<=0){
    recoveryFailed=true;video.pause();banner(errorText());report(true);
    return;
  }
  // A broken connection can set the browser's clock back to 0: go on from where the film really was.
  recoverBudget--;recoverAt=Date.now();load(activeUrl,Math.max(position(),baseStart+progressMark),true);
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
  try{const d=await requestJSON("/api/session",{credentials:"same-origin",cache:"no-store",headers:{"X-SmoothCast-Client-Schema":"__SC_SCREEN_SCHEMA__","X-SmoothCast-Client-Build":"__SC_SCREEN_BUILD__"}});
    if(!d.csrf||joining||started)return;csrf=d.csrf;done();await enter(name);await begin()}
  catch(err){if(err.status===401)done()}
}
resumeFromBoard();
/*KARAOKE_JS*/
/*PREPARE_JS*/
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
#screensList .screen-song{grid-column:1/-1;width:100%}
#screensList .screen-song .queue-actions{align-items:center;margin-bottom:var(--sc-space-xs)}
#screensList .screen-song output{flex:2 1 auto;text-align:center}
#screensList .screen-song p{flex:1 0 100%;margin:0}#screensList .screen-song p:empty{display:none}
#tvCodeForm{margin-top:var(--sc-space-lg)}
#tvCodeForm .queue-actions{align-items:center;justify-content:flex-start}
#tvCodeAddress strong{overflow-wrap:anywhere;user-select:all}
#tvCode{width:9em;min-height:44px;letter-spacing:.15em}
#tvCodeForm button{min-height:44px}
</style>
<section id="screensPanel" aria-labelledby="screensPanelHeading"><div class="row"><h2 id="screensPanelHeading" class="pane-title" tabindex="-1">Screens</h2><span id="screensCount" class="muted"></span></div>
<p>Any browser can be a screen or speaker for this room — no app, no account. Open <a href="/screen" target="_blank" rel="noopener">this room's screen page</a> on a TV, tablet or laptop and enter the House PIN only if one has been set. Tap Start screen once to allow sound.</p>
<ul id="screensList"><li class="empty">No screens yet. Open the screen page on a TV, tablet or laptop to add one.</li></ul>
<p id="tvAppsTrouble" role="status" hidden></p>
<form id="tvCodeForm" hidden><h3>Sign in a Jellyfin app</h3>
<p id="tvCodeHelp">On the TV, open the Jellyfin app, choose this room and then Quick Connect. Type the six digits it shows. The app signs in as you. It then appears in the list above and can play queue items that are in your shared library folders.</p>
<p id="tvCodeAddress" hidden>If the app does not find this room, add a server and type <strong></strong></p>
<p id="tvCodeEmpty" hidden>No library folder is shared yet, so the app will have nothing to show. The host can share one in Settings, under Library and folders.</p>
<p id="tvCodeWaiting" class="muted"></p>
<label for="tvCode">Quick Connect code</label><div class="queue-actions"><input id="tvCode" inputmode="numeric" autocomplete="off" maxlength="11" required aria-describedby="tvCodeHelp"><button id="tvCodeSend" type="submit" class="secondary tiny">Sign in this TV</button></div>
<p id="tvCodeMsg" role="status" aria-live="polite"></p></form>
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
    finally{clearTimeout(timer);if(pendingScreenCommands.get(key)===command){pendingScreenCommands.delete(key);refreshScreenPending(key);sendSong(key)}}
  }
  // A remote for the song on a screen. The screen says what it can change (sc.karaoke.can).
  const KARAOKE={
    words:{least:-5,most:5,step:.25,usual:0,labels:["Words sooner","Words later"],say:v=>v?Math.abs(v)+" s "+(v>0?"later":"sooner"):"Words as written"},
    speed:{least:.5,most:1.5,step:.05,usual:1,labels:["Slower","Faster"],say:v=>v===1?"Normal speed":Math.round(100*v)+" % speed"},
    key:{least:-6,most:6,step:1,usual:0,labels:["Lower key","Higher key"],say:v=>v?Math.abs(v)+(Math.abs(v)===1?" semitone ":" semitones ")+(v>0?"higher":"lower"):"Own key"},
    voice:{least:0,most:100,step:20,usual:100,labels:["Quieter singer","Louder singer"],say:v=>"Singer "+v+" %"}};
  const wishes=new Map();      // presses not sent yet: the newest value of each setting counts
  const sent=new Map();        // sent, but not yet in what the room says: a next press goes on from there
  function sendSong(key){
    const wish=wishes.get(key);
    if(!wish||pendingScreenCommands.get(key)?.session===csrf)return;
    wishes.delete(key);sent.set(key,{at:Date.now(),values:{...sent.get(key)?.values,...wish}});void send(key,{action:"karaoke",value:wish});
  }
  const songValue=(key,name)=>wishes.get(key)?.[name]??sent.get(key)?.values[name]??screenById.get(key)?.karaoke?.[name]??KARAOKE[name].usual;
  function makeSong(key){
    const box=el("details","help screen-song"),row=el("div","queue-actions"),again=el("button","secondary tiny","Start again"),next=el("button","secondary tiny","Next song");
    again.type=next.type="button";
    again.addEventListener("click",async()=>{
      const still=screenById.get(key)?.state!=="playing";      // paused or over: from the start means that it plays
      await send(key,{action:"seek",value:0});if(still)void send(key,{action:"resume"});
    });
    next.addEventListener("click",()=>{const after=songAfter(key);if(after)void send(key,{action:"play",item:String(after.id),follow:true})});
    row.append(again,next);box.append(el("summary","","Song controls"),row);
    for(const [name,rule] of Object.entries(KARAOKE)){
      const group=el("div","queue-actions"),shown=el("output");group.dataset.setting=name;group.setAttribute("role","group");
      const press=(label,by)=>{
        const button=el("button","secondary tiny",label);button.type="button";
        button.addEventListener("click",()=>{
          const value=Math.min(rule.most,Math.max(rule.least,Math.round(100*(songValue(key,name)+by))/100));
          wishes.set(key,{...wishes.get(key),[name]:value});shown.textContent=rule.say(value);sendSong(key);
        });
        return button;
      };
      group.append(press(rule.labels[0],-rule.step),shown,press(rule.labels[1],rule.step));if(name==="key"||name==="voice")group.append(el("p","muted"));box.append(group);
    }
    return box;
  }
  function songAfter(key){const at=items.findIndex(q=>String(q.id)===screenById.get(key)?.item);return at<0?null:items[at+1]||null}
  function updateSong(box,sc){
    const key=String(sc.id),can=sc.karaoke?.can;
    box.hidden=!sc.ready||!sc.item||!can;if(box.hidden)return;
    const last=sent.get(key);
    if(last&&(Date.now()-last.at>4000||Object.entries(last.values).every(([name,value])=>sc.karaoke[name]===value)))sent.delete(key);
    const [,row,...groups]=box.children;
    row.children[0].setAttribute("aria-label","Start again on "+sc.name);
    row.children[1].disabled=!songAfter(key);row.children[1].setAttribute("aria-label","Play the next song on "+sc.name);
    for(const group of groups){
      const name=group.dataset.setting,rule=KARAOKE[name],able=can.includes(name),note=!able&&sc.karaoke[name+"_note"]||"";group.hidden=!able&&!note;
      group.children[0].disabled=group.children[2].disabled=!able;
      group.setAttribute("aria-label",rule.labels.join(" or ")+" on "+sc.name);
      const text=rule.say(songValue(key,name));if(group.children[1].textContent!==text)group.children[1].textContent=text;
      if(group.children[3]&&group.children[3].textContent!==note)group.children[3].textContent=note;
    }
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
    actions.append(pick,play,toggle,stop);li.append(box,actions,makeSong(key));
    return li;
  }
  function updateScreenRow(li,sc){
    const key=String(sc.id),[box,actions]=li.children,[head,info]=box.children,[pick,play,toggle,stop]=actions.children;
    head.textContent=sc.name+(sc.app?"":sc.video?" · screen":" · speaker");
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
    if(li.children[2])updateSong(li.children[2],sc);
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

  // Jellyfin apps: asked for once each time this pane is opened and stays open, and again only while they are switched on.
  const tvForm=document.getElementById("tvCodeForm");
  if(tvForm){
    const tvCode=document.getElementById("tvCode"),tvMsg=document.getElementById("tvCodeMsg"),tvWaiting=document.getElementById("tvCodeWaiting");
    const TV_EVERY=5000,TV_STAYS=400,tvTrouble=document.getElementById("tvAppsTrouble");let tvShown=false,tvTimer=0,tvAsking=false,tvSending=false;
    const askTvCodes=async()=>{
      clearTimeout(tvTimer);
      if(!tvShown||tvAsking)return;
      tvAsking=true;
      try{
        if(!document.hidden){
          const r=await fetch("/api/screens/quick-connect",{credentials:"same-origin",signal:AbortSignal.timeout(COMMAND_TIMEOUT)});
          const d=r.ok?await r.json():{};
          tvForm.hidden=!d.on;
          tvTrouble.hidden=!d.trouble;tvTrouble.textContent=d.trouble||"";
          document.getElementById("tvCodeEmpty").hidden=!d.empty;
          const tvAddress=document.getElementById("tvCodeAddress");
          tvAddress.hidden=!d.address;tvAddress.lastElementChild.textContent=d.address||"";
          const waiting=d.on?d.waiting.map(w=>w.device+" ("+w.app+")").join(", "):"";
          tvWaiting.textContent=waiting?"Showing a code now: "+waiting:"No TV is showing a code yet.";
        }
      }catch(_){}
      finally{tvAsking=false}
      if(tvShown&&!(tvForm.hidden&&tvTrouble.hidden))tvTimer=setTimeout(askTvCodes,TV_EVERY);
    };
    new IntersectionObserver(seen=>{tvShown=seen[seen.length-1].isIntersecting;clearTimeout(tvTimer);if(tvShown)tvTimer=setTimeout(askTvCodes,TV_STAYS)}).observe(document.getElementById("screensPanel"));
    tvForm.addEventListener("submit",async event=>{
      event.preventDefault();
      if(tvSending)return;
      tvSending=true;tvMsg.textContent="Signing in the TV…";
      try{
        const r=await fetch("/api/screens/quick-connect",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},
          body:JSON.stringify({code:tvCode.value}),signal:AbortSignal.timeout(COMMAND_TIMEOUT)});
        const d=await r.json();if(!r.ok)throw Error(d.error||"The TV could not be signed in.");
        tvCode.value="";tvMsg.textContent=d.device+" is signing in as "+d.name+".";void askTvCodes();
      }catch(err){tvMsg.textContent=err.name==="TimeoutError"?"No answer from the room. Try again.":err.message}
      finally{tvSending=false}
    });
  }

})();
</script>
"""
