"""Client script of the room page (#689): split out of portal.py, served inline."""
from __future__ import annotations

# Placeholders such as __SC_BUILD__ are replaced by portal.py.
JS = r"""
const PAGE_BUILD="__SC_BUILD__",CLIENT_SCHEMA=Number("__SC_SCHEMA__");
const SHORTCUTS=typeof __SC_SHORTCUTS__==="undefined"?[]:__SC_SHORTCUTS__,shortcutMap=new Map(SHORTCUTS.map(entry=>[entry.key,entry]));
let stalePage=false,shortcutState=null,rejoining=false;
function showUpdateNotice(){
  if(stalePage)return;
  stalePage=true;
  window.scLocalPreview?.reset();
  stopPlayhead();
  roomEvents.stop();
  void syncRemoteWakeLock();
  document.getElementById("updateNotice").hidden=false;
  document.getElementById("login").hidden=true;
  // A new build cannot recreate File objects or safely replay draft writes.
  // Keep the old page available for copying input and explicit recovery.
  if(!uploading&&!casting&&!document.getElementById("videoFile")?.files?.length&&!window.scHasDrafts?.()){
    window.scSaveDrafts?.();
    window.scBootShow?.();
    location.reload();return;
  }
  document.getElementById("reloadNow").focus?.({preventScroll:true});
  if(window.scBootReady)window.scBootReady();
}
window.scReloadAfterUpdate=showUpdateNotice;
document.getElementById("reloadNow").addEventListener("click",()=>{
  if((uploading||casting||document.getElementById("videoFile")?.files?.length||window.scHasDrafts?.())&&
      !window.confirm("Reloading may discard selected files or unsaved changes. Reload anyway?"))return;
  window.scSaveDrafts?.();window.scBootShow?.();location.reload();
});
function reloadForChangedBuild(data){
  // Error responses without build metadata (including older hosts) are not
  // proof of a version change. A same-build expiry must still require login.
  if(typeof data?.build!=="string"||!data.build||!Number.isInteger(data.client_schema))return false;
  if(data.build===PAGE_BUILD&&data.client_schema===CLIENT_SCHEMA)return false;
  showUpdateNotice();return true;
}
function matchingBuild(data){
  if(data?.build===PAGE_BUILD&&data.client_schema===CLIENT_SCHEMA)return true;
  showUpdateNotice();return false;
}
const clientHeaders={"X-SmoothCast-Client-Schema":String(CLIENT_SCHEMA),"X-SmoothCast-Client-Build":PAGE_BUILD};
let rateDelayUntil=0;
// 429 helpers: honour Retry-After (whole seconds, capped so a bad header cannot park the page).
function retryAfterSeconds(r){return Math.min(60,Math.max(1,Math.ceil(Number(r.headers.get("Retry-After"))||1)))}
function waitCopy(seconds){return "Try again in "+seconds+" s."}
const STALE_PAGE_COPY="This page is out of date. Reload it to keep controlling the room.";
const FAILED_REQUEST_COPY="The SmoothCast computer could not finish that. Check your connection and try again.";
const OFFLINE_COPY="Can't reach SmoothCast. Check your phone is still on the same Wi-Fi as the computer; rejoin it if not.";
const pendingControls=new Map(),editingControls=new Set();
let csrf="",busy=false,uploading=false,cancelUpload=false,casting=false,pendingUpload=null,batchFiles=null,batchIndex=0,batchAdded=0,batchTotal=0,batchQueueOnly=true,activeUploadController=null,queueRevision=0,queueCommandSeq=0;const $=id=>document.getElementById(id),showError=(id,msg)=>$(id).textContent=msg;

const roomInviteLink=location.origin+"/";
$("roomLinkText").value=roomInviteLink;
$("roomLinkCopy").addEventListener("click",async()=>{
  try{
    if(!navigator.clipboard?.writeText)throw Error("Clipboard unavailable");
    await navigator.clipboard.writeText($("roomLinkText").value);
    $("roomLinkStatus").textContent="Room link copied. Share it with someone on the same Wi-Fi.";
  }catch(_){
    $("roomLinkText").focus();
    $("roomLinkText").select();
    $("roomLinkStatus").textContent="Link selected. Copy it manually and share it on the same Wi-Fi.";
  }
});

async function post(path,body){
  if(stalePage)throw Error(STALE_PAGE_COPY);
  // A missing action response must not indefinitely block every room control.
  const joining=path==="/api/login";
  const updating=path==="/api/update";
  const controller=joining||updating||["/api/action","/api/profile","/api/room/rename","/api/settings"].includes(path)?new AbortController():null;
  const deadline=controller?setTimeout(()=>controller.abort(),joining?5000:updating?20000:10000):null;
  try{
    const r=await fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},body:JSON.stringify(body),...(controller?{signal:controller.signal}:{})});
    const d=await r.json();
    if(d.code==="client_reload_required"){showUpdateNotice();throw Error(d.error||STALE_PAGE_COPY)}
    if(r.status===429){const retryAfter=retryAfterSeconds(r);rateDelayUntil=Date.now()+retryAfter*1000;throw Object.assign(Error((path==="/api/action"?"Too many controls at once. ":"Too many requests at once. ")+waitCopy(retryAfter)),{status:429,retryAfter})}
    if(!r.ok)throw Error(d.error||(path==="/api/update"&&typeof d.message==="string"&&d.message)||FAILED_REQUEST_COPY);
    return d;
  }catch(error){
    if(controller?.signal.aborted&&joining)throw Error("Joining timed out. Try again.");
    if(controller?.signal.aborted&&updating)throw Error("Update response timed out. Checking the running update status; the request may have succeeded.");
    if(controller?.signal.aborted)throw Error(path==="/api/profile"?"Name update timed out; check your current name and retry.":path==="/api/room/rename"?"Room rename timed out; check the displayed room name before retrying.":path==="/api/settings"?"Setting update timed out; reload Preferences to confirm its value.":"Command response timed out; playback may have changed. Check Now Playing before retrying.");
    throw error;
  }finally{if(deadline!==null)clearTimeout(deadline)}
}
const keepScreenOn=$("keepScreenOn");
let remoteWakeLock=null,requestingWakeLock=false,remoteDimHintSeen=false;
try{
  keepScreenOn.checked=localStorage.getItem("sc_keep_screen_on")==="1";
  remoteDimHintSeen=localStorage.getItem("sc_remote_dim_hint")==="1";
}catch(_){}
function wantsRemoteWakeLock(){
  return keepScreenOn.checked&&!!csrf&&!stalePage&&!document.hidden;
}
async function syncRemoteWakeLock(){
  if(!wantsRemoteWakeLock()){
    const lock=remoteWakeLock;
    remoteWakeLock=null;
    if(lock&&!lock.released){try{await lock.release()}catch(_){}}
    return;
  }
  if(requestingWakeLock||(remoteWakeLock&&!remoteWakeLock.released))return;
  requestingWakeLock=true;
  try{
    const lock=await navigator.wakeLock.request("screen");
    if(!wantsRemoteWakeLock()){await lock.release();return}
    remoteWakeLock=lock;
    lock.addEventListener("release",()=>{
      if(remoteWakeLock===lock)remoteWakeLock=null;
    });
  }catch(_){
    if(wantsRemoteWakeLock()&&!remoteDimHintSeen){
      remoteDimHintSeen=true;
      $("remoteDimHint").hidden=false;
      try{localStorage.setItem("sc_remote_dim_hint","1")}catch(_){}
    }
  }finally{requestingWakeLock=false}
}
keepScreenOn.addEventListener("change",()=>{
  try{localStorage.setItem("sc_keep_screen_on",keepScreenOn.checked?"1":"0")}catch(_){}
  if(!keepScreenOn.checked)$("remoteDimHint").hidden=true;
  return syncRemoteWakeLock();
});
const PIN_REQUIRED="__PIN_REQUIRED__"!=="0";
const HOST_CLIENT="__HOST_CLIENT__"==="1";  // copy only; login() still checks the address and PIN (#3421)
const loginButton=$("loginForm").querySelector("button");
function showJoinedName(value){
  const name=typeof value==="string"&&value.trim()?value.trim():"Guest";
  $("joinedAs").textContent="Joined as "+name;
}
function configureOpenJoin(){
  // This is presentation only; the host still decides whether a PIN is required.
  $("pinRow").hidden=true;
  $("pin").required=false;
  $("pin").value="";
  const owner=typeof HOST_CLIENT!=="undefined"&&HOST_CLIENT;  // lifted-helper harnesses model guests
  $("loginHint").textContent=owner?"You are on the computer that runs SmoothCast. You can change this name later.":"Enter your name to join the house.";
  loginButton.textContent=owner?"Open SmoothCast":"Join";
}
if(!PIN_REQUIRED)configureOpenJoin();
else $("loginHint").textContent="Your device must be on the same Wi-Fi. Joining needs the House PIN.";
function enterRoom(d){
  if(csrf!==d.csrf)resetSmartUpload();
  csrf=d.csrf;
  try{localStorage.setItem("sc_name",d.participant.name)}catch(_){}
  $("displayName").value=d.participant.name;
  showJoinedName(d.participant.name);
  $("login").hidden=true;
  void syncRemoteWakeLock();
  void restoreUpload();
  // The cached card can hydrate Live, but holds no Queue or other pane data.
  const anchor=location.hash.slice(1);
  const liveRoute=!anchor||anchor==="roomTop"||$(anchor)?.closest("#homePanel");
  if(!lastRoomStatusAt&&liveRoute){let snap=null;try{snap=readLiveSnapshot(localStorage.getItem(LIVE_SNAPSHOT_KEY),Date.now())}catch(_){}
    if(snap&&paintLiveSnapshot(snap))showJoinedRoom()}
  refresh();
}
$("loginForm").addEventListener("submit",async e=>{
  e.preventDefault();
  if(loginButton.disabled)return;
  loginButton.disabled=true;
  showError("error","");
  try{
    const d=await post("/api/login",{pin:$("pin").value.trim(),name:$("name").value.trim()});
    if(!matchingBuild(d))return;
    $("pin").value="";
    enterRoom(d);
  }catch(err){showError("error",err.message);if(window.scBootReady)window.scBootReady()}
  finally{loginButton.disabled=false}
});
// Only an authoritative 401 can resolve to Join Room. Offline, malformed
// and transient HTTP responses keep the readiness barrier and retry.
const SESSION_RESTORE_RETRY_MS=[500,1000,2000,3000];
let lastRestoreEpoch="",restoreInFlight=false,restoreTimer=null;
async function fetchSession(){
  const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),5000);
  try{
    const response=await fetch("/api/session",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
    return {response,data:await response.json()};
  }finally{clearTimeout(deadline)}
}
(()=>{
  async function restoreSession(){
    for(let attempt=0;;attempt++){
      try{
        const {response,data}=await fetchSession();
        if(data&&reloadForChangedBuild(data))return true;
        if(response.status===401&&data){
          lastRestoreEpoch=typeof data.stream_epoch==="string"?data.stream_epoch:"";
          return false;
        }
        if(response.ok&&data?.ok&&data.csrf&&data.participant){
          if(!matchingBuild(data))return true;
          enterRoom(data);return true;
        }
      }catch(_){}
      if(attempt>=SESSION_RESTORE_RETRY_MS.length)return null;
      await new Promise(resolve=>setTimeout(resolve,SESSION_RESTORE_RETRY_MS[attempt]));
    }
  }
  function restore(){
    clearTimeout(restoreTimer);
    if(restoreInFlight||csrf||stalePage)return;
    if(document.hidden){restoreTimer=setTimeout(restore,4000);return}
    restoreInFlight=true;
    restoreSession().then(async restored=>{
      if(restored===true)return;
      if(restored===null){restoreTimer=setTimeout(restore,4000);return}
      let saved="",epoch="";
      try{saved=localStorage.getItem("sc_name")||"";epoch=sessionStorage.getItem("sc_room_epoch")||""}catch(_){}
      // Preserve the existing open-room autojoin for older clients; a known
      // same-run expiry/revocation must never silently recreate access.
      if(!PIN_REQUIRED&&saved&&(!epoch||(lastRestoreEpoch&&epoch!==lastRestoreEpoch))){
        try{
          const d=await post("/api/login",{pin:"",name:saved});
          if(matchingBuild(d))enterRoom(d);
          return;
        }catch(error){if(!stalePage)showError("error",error.message)}
      }
      $("login").hidden=false;
      if(window.scBootReady)window.scBootReady();
    }).finally(()=>{restoreInFlight=false});
  }
  window.scRetrySession=restore;
  restore();
})();
// An update restarts the portal and drops every session. A tab that was already joined to an
// open room rejoins with its saved name instead of asking again; an expiry or host revoke
// (same server run) still needs a fresh login (#2279, #317).
function rejoinName(){
  let saved="";try{saved=localStorage.getItem("sc_name")||""}catch(_){}
  return PIN_REQUIRED||!roomSnapshotEpoch||rejoining?"":saved;
}
async function rejoinAfterRestart(saved){
  rejoining=true;
  const held=csrf;csrf="";
  try{
    const {response:probe,data:info}=await fetchSession();
    if(reloadForChangedBuild(info))return true;
    if(probe.ok&&info?.ok&&info.csrf&&info.participant){enterRoom(info);return true}
    if(probe.status!==401||typeof info?.stream_epoch!=="string"){csrf=held;return null}
    // A valid cookie can survive a control-plane transition even in a PIN room.
    // A new login, however, is only allowed by the existing open-room rule.
    if(PIN_REQUIRED||!saved||!roomSnapshotEpoch||info.stream_epoch===roomSnapshotEpoch){csrf=held;return false}
    const d=await post("/api/login",{pin:"",name:saved});
    if(!matchingBuild(d))return true;
    enterRoom(d);
    return true;
  }catch(_){csrf=held;return null}
  finally{rejoining=false}
}
function expireSession(){
  stopPlayhead();playhead=null;transportRollback=null;
  csrf="";resetSmartUpload();forgetLiveSnapshot();renderRecoveryStrip(true);
  window.scLocalPreview?.reset();
  resetProfileEdit();
  resetRoomNameEdit();
  roomEvents.stop();
  void syncRemoteWakeLock();
  shortcutState=null;
  pendingControls.clear();
  statusFailures=0;
  $("dashboard").hidden=true;
  $("uploadCard").hidden=true;
  $("login").hidden=false;
  loginButton.disabled=uploading;
  if(activeUploadController)activeUploadController.abort();
  if(!uploading)resetUploadBatch();
  showError("errorDash","");
  showError("error",PIN_REQUIRED
    ?"Room access expired. Enter the current PIN to reconnect."
    :"Room access expired. Enter your name to rejoin.");
  $(PIN_REQUIRED?"pin":"name").focus();
  if(window.scBootReady)window.scBootReady();
}
function clock(s){if(s==null||!Number.isFinite(s))return "--:--";s=Math.floor(Math.max(0,s));const h=Math.floor(s/3600),m=Math.floor((s%3600)/60),sec=s%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(sec).padStart(2,"0")}`:`${m}:${String(sec).padStart(2,"0")}`}
// Format only recognisable dot-separated episode release names; preserve original in tooltip.
// #2076: only dotted release names that end in a quality tag are rewritten; anything else is shown as given.
function nowPlayingTitle(title){const text=String(title||"");
  const episode=/^(.+?)\.S(\d{2,3})E(\d{2,3})((?:\.[^.]+){0,6}?)\.(?:\d{3,4}p|WEB(?:Rip|-DL)|HDTV|BluRay|BDRip|DVDRip|HDRip|REPACK|PROPER)(?:[.\s-]|$)/i.exec(text);
  if(episode&&episode[1].includes(".")){const name=episode[4].slice(1).replace(/\./g," ");return episode[1].replace(/\./g," ")+" · S"+episode[2]+" E"+episode[3]+(name?" · "+name:"")}
  const film=/^(.+?)\.\(?((?:19|20)\d{2})\)?\.(?:\d{3,4}p|WEB(?:Rip|-DL)|HDTV|BluRay|BDRip|DVDRip|HDRip|REPACK|PROPER|RERIP|UHD)(?:[.\s-]|$)/i.exec(text);
  if(film&&/^[^.\s]/.test(film[1]))return film[1].replace(/\./g," ")+" ("+film[2]+")";
  // A bracketed technical tag is also release syntax; do not strip ordinary subtitles.
  // The original sender label remains available in the tooltip and technical details.
  const bracketed=/^(.+?)[ ._]+\(?((?:19|20)\d{2})\)?[ ._]+(?:\[(?:480p|576p|720p|1080p|2160p|4320p|4k|WEB[- ._]?DL|WEB[- ._]?Rip|Blu[- ._]?Ray|HDTV|DVDRip|HEVC|x26[45])\]|\((?:480p|576p|720p|1080p|2160p|4320p|4k|WEB[- ._]?DL|WEB[- ._]?Rip|Blu[- ._]?Ray|HDTV|DVDRip|HEVC|x26[45])\))(?:[.\s_-]|$)/i.exec(text);
  if(bracketed&&!/[\/\\@]|:(?!\s)/.test(text)&&!/\b(?:extended|director.s.cut|theatrical.cut|unrated|remastered|bootleg[ ._-]+cut)\b|[\[(]\s*bootleg\s*[\])]/i.test(text))return bracketed[1].replace(/[._]+/g," ").trim()+" ("+bracketed[2]+")";
  const release=/^(.+?)[ ._]+\(?((?:19|20)\d{2})\)?[ ._]+(?:\d{3,4}p|WEB(?:Rip|-DL)|HDTV|BluRay|BDRip|DVDRip|HDRip)(?:[.\s_-]|$)/i.exec(text);
  return release?release[1].replace(/[._]+/g," ").trim()+" ("+release[2]+")":text}
// Live card view (#2076): an EXTERNAL cast (another app on the receiver) drives the same
// card, clock and transport as SmoothCast playback, gated by what the receiver allows.
// status.external fields may be null; a missing block still names the cast honestly.
function liveView(s){if(!s||String(s.state||"").toUpperCase()!=="EXTERNAL")return s;
  const x=s.external&&typeof s.external==="object"?s.external:null,num=v=>typeof v==="number"&&Number.isFinite(v)&&v>=0?v:null,str=v=>typeof v==="string"&&v.trim()?v.trim():"";
  const app=x?str(x.app):"",title=(x?str(x.title):"")||str(s.title)||"Another app is playing",receiver=(x?str(x.receiver):"")||str(s.receiver);
  const art=x?str(x.art):"",sameOrigin=art.startsWith("/")&&!art.startsWith("//")&&!art.includes("\\");
  const v={...s,external_view:true,external_app:app,external_art:sameOrigin?art:"",external_provenance:x?str(x.duration_provenance):"",
    active:true,preparing:false,title,receiver:receiver||s.receiver,media_kind:null,media_details:"",media_size:"",
    can_preview:false,preview_id:null,cover_id:typeof s.cover_id==="string"?s.cover_id:null,cover_title:str(s.cover_title)||title,cover_year:s.cover_year||null,queue_playing_id:null};
  if(!x)return {...v,state:"EXTERNAL",state_label:"External · "+(app||"another app"),position:0,duration:0,length_label:"",can_play_pause:false,can_stop:false,can_seek:false};
  const paused=x.paused===true,duration=num(x.duration),position=num(x.position),volume=num(x.volume);
  const buffering=x.buffering===true||position===null,rate=num(x.rate);
  // A buffering receiver or unknown position never advances the displayed clock.
  return {...v,state:paused?"PAUSED":buffering?"BUFFERING":"PLAYING",state_label:"External · "+(paused?"Paused":buffering?"Buffering":"Playing"),
    position:position===null?0:position,duration:duration===null?0:duration,rate:rate!==null&&rate>=0.05&&rate<=4?rate:1,length_label:str(x.duration_label),
    can_play_pause:x.can_pause===true,can_stop:x.can_stop===true,can_seek:x.can_seek===true&&duration!==null&&duration>0,
    volume:volume===null?null:Math.round(Math.min(100,volume))}}
function renderNowIdentity(s,titleCopy){
  const clean=nowPlayingTitle(titleCopy),release=!!s.active&&clean!==titleCopy;
  const suffix=/^(.+) \(((?:19[2-9]|20[0-4])\d)\)$/.exec(clean);
  const reportedYear=Number.isInteger(s.cover_year)&&s.cover_year>=1920&&s.cover_year<=2049?s.cover_year:null;
  const separate=!!(s.active&&suffix&&(release||reportedYear===Number(suffix[2]))&&(!reportedYear||reportedYear===Number(suffix[2])));
  const headline=separate?suffix[1]:clean;
  monitorText("title",headline);const titleNode=$("title");if(titleNode.title!==titleCopy)titleNode.title=titleCopy;
  monitorText("glanceTitle",clean);
  const summary=$("nowSummary"),parts=[];
  if(s.active){
    if(separate)parts.push(suffix[2]);else if(reportedYear&&!suffix)parts.push(String(reportedYear));
    const duration=s.duration,label=typeof s.length_label==="string"?s.length_label:"";
    if(typeof duration==="number"&&Number.isFinite(duration)&&duration>0){
      const seconds=Math.floor(duration),h=Math.floor(seconds/3600),m=Math.floor(seconds%3600/60);
      const runtime=h?h+"h"+(m?" "+m+"m":""):m?m+"m":Math.max(1,seconds)+"s";
      const estimated=["provider","estimate"].includes(s.external_provenance)||/\bestimated\b/i.test(label);
      parts.push(runtime+(estimated?" (estimated)":""));
    }else if(/^\d{1,3}:\d{2}(?::\d{2})? film runtime \(estimated\)$/.test(label)){
      parts.push(label); // catalogue runtime is not a seekable mirror timeline
    }
  }
  if(summary){const value=parts.join(" · ");if(summary.textContent!==value)summary.textContent=value;summary.hidden=!value}
  const f=$("nowFilename"),t=$("nowTech");
  if(f){const value=release?titleCopy:"";if(f.textContent!==value)f.textContent=value;f.hidden=!value}
  if(t){
    const tokens=release?(titleCopy.match(/\b(?:\d{3,4}p|4K|BluRay|WEB[- .]?DL|WEBRip|HDR10|HDR|HEVC|[xH][. ]?26[45]|10bit|DDP[ .]?5[ .]1)\b/gi)||[]):[];
    const values=[...new Set(tokens.map(x=>x.toUpperCase().replace(/^H[. ]?265$|^X265$/,"HEVC").replace(/^H[. ]?264$|^X264$/,"H.264")))];
    const signature=JSON.stringify(values);
    if(t.dataset.signature!==signature){
      t.dataset.signature=signature;
      t.replaceChildren(...values.map(value=>{const badge=document.createElement("span");badge.textContent=value;return badge}));
    }
    t.hidden=!values.length;
  }
}
function projectPosition(s,ageMs,sinceMs){const p=Number(s.position),d=Number(s.duration),dur=Number.isFinite(d)&&d>0?d:0;if(!Number.isFinite(p)||p<0)return 0;if(s.state!=="PLAYING")return dur?Math.min(p,dur):p;const rate=s.rate,speed=typeof rate==="number"&&Number.isFinite(rate)&&rate>=0.05&&rate<=4?rate:1;const lead=Math.min(Math.max(0,Number(ageMs)||0)+Math.max(0,Number(sinceMs)||0),21600000)/1000,v=p+lead*speed;return dur?Math.min(v,dur):v}
// #4000: playheadHold keeps an optimistic seek/pause/play painted until a pushed frame agrees
// (or the hold expires, the media changes, or the command fails); playheadRaf is the frame-synced tick.
let playhead=null,paintedAt=-1,playheadTimer=null,playheadRaf=0,playheadHold=null;
function stopPlayhead(){if(playheadTimer!==null){clearTimeout(playheadTimer);playheadTimer=null}if(playheadRaf){if(typeof cancelAnimationFrame==="function")cancelAnimationFrame(playheadRaf);playheadRaf=0}}
// #2076: the ~30fps timeline runs only while the Now Playing card is on screen;
// another room blade keeps the slow elapsed tick, which re-arms the fast one on return.
function playbackOnScreen(){const blade=$("dashboard")?.dataset?.roomBlade;return !blade||blade==="homePanel"}
function schedulePlayhead(){
  if(playheadTimer!==null||playheadRaf||!playhead||document.hidden||!csrf||stalePage||playhead.s.state!=="PLAYING")return;
  const duration=Number(playhead.s.duration)||0;
  if(duration>0&&paintedAt>=duration)return;
  const fast=duration>0&&playbackOnScreen();
  // #4000: on screen, paint once per display frame; the chain ends when paused, hidden, ended or off screen.
  if(fast&&typeof requestAnimationFrame==="function"){playheadRaf=requestAnimationFrame(()=>{playheadRaf=0;if(document.hidden||!csrf||stalePage)return;paintPlayhead();schedulePlayhead()});return}
  playheadTimer=setTimeout(()=>{playheadTimer=null;if(document.hidden||!csrf||stalePage)return;paintPlayhead();schedulePlayhead()},fast?33:250);
}
// #4000 ruling 1: our own cast runs from 0:00 the moment it is accepted (starting_age_ms is
// the host's time since then, so every starting frame agrees); the receiver confirms afterwards.
function startingView(s){if(!s||s.starting!==true||s.external_view||!s.active)return s;
  const age=Number(s.starting_age_ms),p=Number(s.position);
  return {...s,state:"PLAYING",position:(Number.isFinite(p)&&p>0?p:0)+(Number.isFinite(age)&&age>0?age/1000:0)}}
function trackPlayhead(s,local){
  // Refresh the authoritative anchor, not the timer. Frequent SSE snapshots
  // must not continually postpone the next local projection tick.
  if(!local)s=startingView(s);
  const now=performance.now(),age=Number(s.snapshot_age_ms)||0,prev=playhead,hold=playheadHold;
  const shown=prev?playheadPosition(now):null,next=projectPosition(s,age,0);
  if(!local&&hold){
    // #4000: a frame from before the receiver applied our command (or still buffering it) must not
    // jump back; one that agrees within 1.5 s confirms it; other media, expiry or disagreement after it wins.
    const same=s.title===hold.title&&s.session_id===hold.session&&["PLAYING","PAUSED","BUFFERING"].includes(s.state);
    const agrees=same&&s.state===hold.state&&shown!==null&&Math.abs(next-shown)<=1.5;
    if(same&&!agrees&&now<hold.until){paintedAt=-1;paintPlayhead();schedulePlayhead();return}
    playheadHold=null;
  }
  // Small corrections while playing glide over 600 ms instead of jumping (drift correction).
  const off=!local&&prev&&shown!==null&&s.state==="PLAYING"&&prev.s.state==="PLAYING"&&s.title===prev.s.title&&Math.abs(shown-next)<=1.5?shown-next:0;
  playhead={s,age,at:now,off};
  paintedAt=-1;paintPlayhead();
  const duration=Number(s.duration)||0;
  if(s.state!=="PLAYING"||document.hidden||!csrf||stalePage||(duration>0&&paintedAt>=duration))stopPlayhead();
  else schedulePlayhead();
}
function paintPlayhead(){if(!playhead)return;const pos=playheadPosition(performance.now());const dur=Number(playhead.s.duration)||0;if(Math.abs(pos-paintedAt)<(dur>0?0.03:0.2)&&!(dur>0&&pos>=dur&&paintedAt<dur))return;paintedAt=pos;const value=Math.min(pos,dur||pos),pr=$("progress");if(dur>0||playhead.s.state!=="PLAYING"){if(pr.value!==value||pr.hasAttribute?.("value")===false)pr.value=value}if(!editingControls.has("seek")){const elapsed=$("elapsed"),seek=$("seek"),label=clock(pos);if(elapsed.textContent!==label)elapsed.textContent=label;if(Number(seek.value)!==value)seek.value=value;seek.style?.setProperty("--sc-seek-fill",dur>0?Math.min(100,Math.max(0,value/dur*100))+"%":"0%")}}
// The projected source second plus any drift correction still gliding out (600 ms).
function playheadPosition(now){const since=now-playhead.at,off=Number(playhead.off)||0,pos=projectPosition(playhead.s,playhead.age,since);return off&&since<600?Math.max(0,pos+off*(1-since/600)):pos}
let queueRenderKey=null,queuePressed=false,deferredQueue=null,queueState=[],queueLimit=100,queueTotal=0;
// #324: the Up Next row that is playing now, from status; kept here because Show more and deferred renders reuse queueState.
let queuePlayingId=null;
const selectedQueueIds=new Set();
let queueBulkRemoving=false;
let pendingQueueAnnouncement=null;
const queueElement=$("queue");
function updateQueueBulkControls(){
  const button=$("removeSelectedQueue");
  if(!button)return;
  const count=selectedQueueIds.size;
  const invalid=count===0||count>1000||queueBulkRemoving;
  button.disabled=invalid;
  const label=`Remove selected (${count})`;
  const earlier=$("moveSelectedEarlier"),later=$("moveSelectedLater");
  const chosen=queueState.map(item=>selectedQueueIds.has(String(item.id)));
  if(earlier)earlier.disabled=invalid||!chosen.some((yes,i)=>yes&&i>0&&!chosen[i-1]);
  if(later)later.disabled=invalid||!chosen.some((yes,i)=>yes&&i+1<chosen.length&&!chosen[i+1]);
  if(button.textContent!==label)button.textContent=label;
  const visible=queueState.slice(0,queueLimit).map(item=>String(item.id));
  const selectAll=$("selectVisibleQueue"),clear=$("clearQueueSelection"),status=$("queueSelectionCount");
  if(selectAll)selectAll.disabled=queueBulkRemoving||!visible.some(id=>!selectedQueueIds.has(id));
  if(clear)clear.disabled=queueBulkRemoving||count===0;
  const summary=count>1000?"Select at most 1,000 items per edit":count?count+" selected · "+visible.length+" shown":"No items selected";
  if(status&&status.textContent!==summary)status.textContent=summary;
  for(const checkbox of queueElement.querySelectorAll?.("[data-queue-select]")||[]){
    checkbox.checked=selectedQueueIds.has(checkbox.dataset.queueSelect);
    checkbox.disabled=queueBulkRemoving;
  }
}
$("selectVisibleQueue")?.addEventListener("click",()=>{
  if(queueBulkRemoving)return;
  for(const item of queueState.slice(0,queueLimit))selectedQueueIds.add(String(item.id));
  updateQueueBulkControls();
});
$("clearQueueSelection")?.addEventListener("click",()=>{
  if(queueBulkRemoving)return;
  selectedQueueIds.clear();
  updateQueueBulkControls();
});
queueElement.addEventListener("change",event=>{
  const checkbox=event.target;
  const row=checkbox?.closest?.("[data-queue-id]");
  const id=checkbox?.dataset?.queueSelect;
  if(!row||!id)return;
  if(checkbox.checked)selectedQueueIds.add(id);
  else selectedQueueIds.delete(id);
  updateQueueBulkControls();
});
$("removeSelectedQueue").addEventListener("click",()=>void removeSelectedQueueItems());
$("moveSelectedEarlier")?.addEventListener("click",()=>void editSelectedQueue("queue_move","earlier"));
$("moveSelectedLater")?.addEventListener("click",()=>void editSelectedQueue("queue_move","later"));
async function removeSelectedQueueItems(){
  return editSelectedQueue("queue_remove");
}
async function editSelectedQueue(action,direction){
  const ids=queueState.map(item=>String(item.id)).filter(id=>selectedQueueIds.has(id));
  if(!ids.length||ids.length>1000||queueBulkRemoving||!csrf||stalePage)return;
  const removing=action==="queue_remove";
  if(removing&&!window.confirm(`Remove ${ids.length} selected item${ids.length===1?"":"s"} from Up Next for everyone? Current playback is unchanged.`))return;
  const revision=queueRevision;
  queueBulkRemoving=true;
  updateQueueBulkControls();
  $("queueFeedback").textContent=removing?"Removing selected items…":"Moving selected items together…";
  try{
    const body={action,ids,queue_revision:revision,
      queue_command_id:"bulk-"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)};
    if(!removing)body.direction=direction;
    const result=await post("/api/action",body);
    if(removing)for(const id of ids)selectedQueueIds.delete(id);
    $("queueFeedback").textContent=result.message||"Selected queue change accepted.";
  }catch(error){
    $("queueFeedback").textContent="Selected queue change was not confirmed: "+error.message;
  }finally{
    queueBulkRemoving=false;
    updateQueueBulkControls();
    void refresh();
  }
}
function announceQueueMove(){
  const pending=pendingQueueAnnouncement;
  if(!pending||!pending.accepted||!pending.updated)return;
  const position=queueState.findIndex(item=>String(item.id)===pending.id);
  if(position<0||position===pending.position)return;
  $("queueFeedback").textContent=pending.title+" moved to position "+(position+1)+
    " of "+queueState.length+" in Up Next.";
  pendingQueueAnnouncement=null;
}
function queueAction(button){
  if(queueBulkRemoving)return;
  const row=button.closest("[data-queue-id]");
  if(!row)return;
  const id=row.dataset.queueId;
  const index=queueState.findIndex(item=>String(item.id)===id);
  if(index<0){showError("errorDash","That queue item is no longer here");return}
  const item=queueState[index];
  const verb={vote:"Vote",play:"Requesting playback", "move-earlier":"Move earlier", "move-later":"Move later",next:"Move to play next",remove:"Remove"}[button.dataset.queueAction];
  const feedback=$("queueFeedback");
  const moving=["move-earlier","move-later","next"].includes(button.dataset.queueAction);
  if(moving){
    const position=button.dataset.queueAction==="next"?0:
      Math.max(0,Math.min(queueState.length-1,index+(button.dataset.queueAction==="move-earlier"?-1:1)));
    if(position===index){
      if(feedback)feedback.textContent=(item.title||"Selected item")+
        (button.dataset.queueAction==="next"?" is already first in Up Next.":" is already in that position.");
      return;
    }
    pendingQueueAnnouncement={id,title:item.title||"Selected item",position:index,revision:queueRevision,
      accepted:false,updated:false};
    if(feedback)feedback.textContent="Moving "+pendingQueueAnnouncement.title+" from position "+
      (index+1)+" of "+queueState.length+" to position "+(position+1)+". Updating Up Next…";
  }else if(feedback&&verb)feedback.textContent=verb+" · "+(item.title||"selected item")+" · sending request…";
  switch(button.dataset.queueAction){
    case "vote":return act("queue_vote",!item.voted,{id});
    case "play":return act("queue_play",undefined,{id});
    case "move-earlier":return act("queue_move",undefined,{id,position:Math.max(0,index-1)});
    case "move-later":return act("queue_move",undefined,{id,position:Math.min(queueState.length-1,index+1)});
    case "next":return act("queue_next",undefined,{id});
    case "remove":return act("queue_remove",undefined,{id});
  }
}
queueElement.addEventListener("click",event=>{
  const button=event.target?.closest?.("[data-queue-action]");
  if(button&&queueElement.contains(button))queueAction(button);
});
// A drag uses the revision seen when it began, never a newer revision with
// a stale target index. Keyboard and touch retain the existing move buttons.
let queueDrag=null,queueDropRow=null;
function clearQueueDrop(){
  if(queueDropRow)queueDropRow.classList.remove("drag-target");
  queueDropRow=null;
}
queueElement.addEventListener("dragstart",event=>{
  const handle=event.target?.closest?.("[data-queue-drag]");
  const row=handle?.closest?.("[data-queue-id]");
  if(!row||queueBulkRemoving||!csrf||stalePage||!event.dataTransfer){event.preventDefault();return}
  queueDrag={id:row.dataset.queueId,revision:queueRevision};
  queueElement.dataset.dragging="true";
  event.dataTransfer.effectAllowed="move";
  event.dataTransfer.setData("text/plain","SmoothCast queue item");
});
queueElement.addEventListener("dragover",event=>{
  if(!queueDrag)return;
  const row=event.target?.closest?.("[data-queue-id]");
  if(!row||row.dataset.queueId===queueDrag.id){clearQueueDrop();return}
  event.preventDefault();
  event.dataTransfer.dropEffect="move";
  if(queueDropRow!==row){clearQueueDrop();queueDropRow=row;row.classList.add("drag-target")}
});
queueElement.addEventListener("dragleave",event=>{
  if(queueDropRow&&!queueDropRow.contains(event.relatedTarget))clearQueueDrop();
});
function finishQueueDrag(){queueDrag=null;delete queueElement.dataset.dragging;clearQueueDrop()}
// The original row may have been replaced by an authoritative queue update.
// A document-level dragend releases the transient layout state in either case.
document.addEventListener("dragend",finishQueueDrag);
queueElement.addEventListener("drop",event=>{
  if(!queueDrag)return;
  event.preventDefault();
  const drag=queueDrag;finishQueueDrag();
  const row=event.target?.closest?.("[data-queue-id]");
  if(!row||queueBulkRemoving)return;
  if(drag.revision!==queueRevision){
    $("queueFeedback").textContent="Up Next changed while dragging. Try the move again.";
    return;
  }
  const from=queueState.findIndex(item=>String(item.id)===drag.id);
  const position=queueState.findIndex(item=>String(item.id)===row.dataset.queueId);
  if(from<0||position<0||from===position)return;
  $("queueFeedback").textContent="Moving item to position "+(position+1)+"…";
  void act("queue_move",undefined,{id:drag.id,position,queue_revision:drag.revision});
});
queueElement.addEventListener("pointerdown",event=>{
  if(event.target?.closest?.("[data-queue-action]"))queuePressed=true;
});
function releaseQueuePointer(){
  if(!queuePressed)return;
  queuePressed=false;
  const pending=deferredQueue;
  deferredQueue=null;
  if(pending)renderQueue(pending.rows,pending.revision);
}
// Click follows pointerup, so retain the pressed button until its click runs.
document.addEventListener("pointerup",()=>setTimeout(releaseQueuePointer,0));
document.addEventListener("pointercancel",releaseQueuePointer);
function mediaKindLabel(kind){return kind==="audio"?"Audio":kind==="video"?"Video":""}
function renderQueue(items,revision=queueRevision){
  const queue=queueElement,rows=Array.isArray(items)?items:[];
  if(queuePressed){deferredQueue={rows,revision};return}
  queueRevision=revision;
  queueState=rows;
  const queueIds=new Set(rows.map(item=>String(item.id)));
  for(const id of selectedQueueIds)if(!queueIds.has(id))selectedQueueIds.delete(id);
  updateQueueBulkControls();
  if(pendingQueueAnnouncement&&revision>pendingQueueAnnouncement.revision){
    const position=rows.findIndex(item=>String(item.id)===pendingQueueAnnouncement.id);
    if(position>=0&&position!==pendingQueueAnnouncement.position)
      pendingQueueAnnouncement.updated=true;
  }
  const playingIndex=queuePlayingId===null?-1:rows.findIndex(item=>String(item.id)===queuePlayingId),upNextIndex=playingIndex+1;
  const playbackState=queue.dataset?.playbackState||"";
  const key=queueLimit+"|"+playingIndex+"|"+playbackState+JSON.stringify(rows.map(item=>[
    item.id,item.title,item.duration,item.votes,item.voted,item.contributor,item.source_kind,item.media_kind,item.crawl&&item.crawl.state,item.transfer_receipt,
  ]));
  if(key===queueRenderKey){announceQueueMove();return}
  const focused=document.activeElement;
  const focusedRow=focused?.closest?.("[data-queue-id]");
  const focusTarget=focusedRow&&focused.dataset?.queueAction
    ?{id:focusedRow.dataset.queueId,action:focused.dataset.queueAction}:null;
  queueRenderKey=key;
  const oldRows=new Map(Array.from(queue.children)
    .filter(row=>row.dataset?.queueId).map(row=>[row.dataset.queueId,row]));
  const nodes=[];
  const set=(node,key,value)=>{if(node[key]!==value)node[key]=value};
  const attr=(node,key,value)=>{if(node.getAttribute(key)!==value)node.setAttribute(key,value)};
  if(!rows.length){
    const empty=document.createElement("li");
    empty.className="empty";
    empty.textContent="Queue is empty. Add media above.";
    nodes.push(empty);
  }else rows.slice(0,queueLimit).forEach((item,index)=>{
    const itemTitle=typeof item.title==="string"&&item.title?item.title:"Video";
    const id=String(item.id||"");
    let li=oldRows.get(id);
    if(!li){
      li=document.createElement("li");
      li.className="queue-item";
      li.dataset.queueId=id;
      const text=document.createElement("div");
      text.append(document.createElement("strong"),document.createElement("div"));
      text.children[1].className="muted";
      const chip=document.createElement("span");chip.className="chip";text.append(chip);
      const actions=document.createElement("div");
      actions.className="queue-actions";
      for(const action of ["vote","play","move-earlier","move-later","next","remove"]){
        const button=document.createElement("button");
        button.dataset.queueAction=action;
        actions.append(button);
      }
      const inspect=document.createElement("div");inspect.className="queue-row-inspect";
      li.append(text,actions,inspect);li.tabIndex=0;
      const select=document.createElement("input");
      select.type="checkbox";
      select.className="queue-select";
      select.dataset.queueSelect=id;
      text.append(select);
      const position=document.createElement("span");
      position.className="queue-position";position.setAttribute("aria-hidden","true");
      text.append(position);
    }
    set(li.children[0].children[4],"textContent",String(index+1).padStart(2,"0"));
    li.children[0].children[4].dataset.queueDrag="1";
    li.children[0].children[4].draggable=true;
    li.children[0].children[4].title="Drag this handle to change the item’s position in Up Next.";
    attr(li,"aria-posinset",String(index+1));
    attr(li,"aria-setsize",String(rows.length));
    const titleNode=li.children[0].children[0];
    set(titleNode,"textContent",itemTitle);
    titleNode.dataset.queueDrag="1";
    titleNode.draggable=true;
    titleNode.title="Drag this title to reorder Up Next, or use Move up and Move down. "+itemTitle;
    set(li.children[0].children[1],"textContent",[item.votes?"▲ "+item.votes+" vote"+(item.votes===1?"":"s"):"",mediaKindLabel(item.media_kind),
      item.duration?clock(item.duration):"",item.crawl&&item.crawl.state==="ready"?"Ready":item.crawl&&["indexing","waiting","queued"].includes(item.crawl.state)?"Indexing":"",
      item.contributor?"Added by "+item.contributor:"",
      {upload:"File upload",library:"Shared library",link:"Link download",local:"Local media"}[item.source_kind]||""].filter(Boolean).join(" · "));
    const playing=index===playingIndex;
    const facts=[["Type",mediaKindLabel(item.media_kind)||"Unknown"],["Length",item.duration?clock(item.duration):"Unknown"],["Source",({upload:"Upload",library:"Shared library",link:"Link",local:"Local"}[item.source_kind]||"Unknown")],["Contributor",item.contributor||"Not recorded"],["Preparation",item.crawl?.state||"Not reported"]];
    if(item.transfer_receipt)facts.push(...queueTransferFacts({...item.transfer_receipt,kind:item.media_kind},null,"Accepted by queue").filter(([name])=>name!=="Type"));
    appendQueueFacts(li.children[2],facts);
    li.dataset.expanded=playing||["indexing","waiting","queued"].includes(item.crawl?.state)?"true":"false";
    set(li.children[0].children[2],"textContent",playing?({PAUSED:"Paused",BUFFERING:"Buffering",PLAYING:"Playing now"}[playbackState]||"Current item"):index===upNextIndex?"Up next":"Queued");
    set(li.children[0].children[2],"hidden",false);
    set(li.children[0].children[2],"title",playing?"This is the active queue item; playback controls are on Live.":index===upNextIndex?"First in line after current playback ends.":"Waiting in the shared queue until earlier items finish.");
    set(li.children[0].children[1],"title","Known media type, duration, preparation state, votes and contributor; missing facts are omitted.");
    attr(li,"aria-current",playing?"true":"false");
    const selector=li.children[0].children[3];
    selector.dataset.queueSelect=id;
    attr(selector,"aria-label","Select "+itemTitle+" for queue management");
    selector.title="Select this item for a bulk move or removal; selection itself does not change the queue.";
    selector.disabled=queueBulkRemoving;
    selector.checked=selectedQueueIds.has(id);
    const buttons=li.children[1].children;
    const labels=[
      (item.voted?"Remove vote for":"Vote for")+" "+itemTitle,
      "Play "+itemTitle+" now",
      "Move "+itemTitle+" earlier in Up Next",
      "Move "+itemTitle+" later in Up Next",
      "Play "+itemTitle+" next",
      "Remove "+itemTitle+" from Up Next",
    ];
    const captions=[item.voted?"Voted":"Vote","▶ Play","↑ Move up","↓ Move down","Play next","Remove"];
    const tips=[
      item.voted?"Withdraw your vote; the playback order does not change automatically.":"Show you want this item played; voting does not automatically reorder it.",
      "Request immediate playback on the selected screen; this may replace current playback.",
      index===0?"Already first in the queue.":"Move this item one position earlier in the shared queue.",
      index===rows.length-1?"Already last in the queue.":"Move this item one position later in the shared queue.",
      index===upNextIndex?"Already first after current playback.":"Move this item to play after the current item.",
      "Remove this item from the shared queue; this is not the upload cancellation control."
    ];
    Array.from(buttons).forEach((button,i)=>{
      set(button,"textContent",captions[i]);
      attr(button,"aria-label",labels[i]);
      set(button,"title",tips[i]);
      set(button,"className","tiny"+(i===0?" vote"+(item.voted?" on":""):"")
        +([2,3,4,5].includes(i)?" secondary":""));
      set(button,"disabled",(i===2&&index===0)||(i===3&&index===rows.length-1)||(i===4&&index===upNextIndex));
      // Play now would restart the playing item and the host refuses Play next on it.
      set(button,"hidden",playing&&(i===1||i===4));
    });
    nodes.push(li);
  });
  if(rows.length>queueLimit){
    let more=Array.from(queue.children).find(row=>row.className==="queue-more");
    if(!more){
      more=document.createElement("li");
      more.className="queue-more";
      const button=document.createElement("button");
      button.type="button";
      button.className="secondary";
      button.dataset.queueMore="1";
      button.title="Show the next 100 accepted items without changing queue order.";
      button.addEventListener("click",()=>{
      queueLimit+=100;
      queueRenderKey=null;
      renderQueue(queueState,queueRevision);
      const total=Math.max(queueState.length,queueTotal);
      const shown=Math.min(queueLimit,queueState.length);
      const countText=queueState.length?(shown<total?`${shown} of ${total} shown`:`${total} waiting`):"";
      $("queueCount").textContent=countText;
      queueElement.querySelectorAll("[data-queue-id]")[queueLimit-100]?.querySelector("button")?.focus();
      $("queueFeedback").textContent="Showing "+Math.min(queueLimit,queueState.length)+" of "+queueState.length+" Up Next items.";
      });
      more.append(button);
    }
    set(more.children[0],"textContent","Show "+Math.min(100,rows.length-queueLimit)+" more of "+(rows.length-queueLimit)+" remaining");
    nodes.push(more);
  }
  // A vote or metadata change must not detach every queue row.
  const existingQueueRows=Array.from(queue.children).filter(node=>!node.dataset?.incomingId);
  const structural=existingQueueRows.length!==nodes.length||nodes.some((node,i)=>existingQueueRows[i]!==node);
  if(structural)queue.replaceChildren(...nodes);
  paintIncoming();
  if(structural&&focusTarget){
    const row=nodes.find(item=>item.dataset?.queueId===focusTarget.id);
    const target=row&&Array.from(row.children[1].children)
      .find(item=>item.dataset.queueAction===focusTarget.action);
    (target||queue).focus({preventScroll:true});
  }
  announceQueueMove();
}
let statusRequest=null,statusTimer=null,statusFailures=0,lastRoomStatusAt=0;
function scheduleRefresh(){
  clearTimeout(statusTimer);
  if(!csrf||stalePage||document.hidden||roomEvents.healthy())return;
  const delay=statusFailures?Math.min(30000,2000*2**statusFailures+Math.random()*500):2000;
  statusTimer=setTimeout(refresh,Math.max(delay,rateDelayUntil-Date.now()));
}
function makeRoomEvents(env){
  let source=null,retry=null,watch=null,failures=0,last=0,healthy=false,retryEpoch=0;
  const delays=[1000,2000,4000,8000,15000];
  function stop(){
    retryEpoch++;env.clearTimeout(retry);retry=null;env.clearInterval(watch);watch=null;
    const previous=source;source=null;healthy=false;
    if(previous)previous.close();
  }
  function fail(es){
    // Late callbacks from a closed connection cannot tear down its replacement.
    if(source!==es)return;
    stop();if(!env.canRun())return;
    const epoch=retryEpoch;
    retry=env.setTimeout(()=>{
      if(epoch!==retryEpoch)return;
      retry=null;start();
    },delays[Math.min(failures++,4)]);
    env.fallback();
  }
  function start(){
    if(!env.EventSource||source||retry!==null||!env.canRun())return;
    const es=new env.EventSource("/api/events");source=es;last=env.now();
    es.addEventListener("state",e=>{
      if(source!==es||!env.canRun())return;
      let d;try{d=JSON.parse(e.data)}catch(_){return}
      if(!d||typeof d.state!=="object"||!d.state)return;
      // Healthy means the frame was usable, not just that bytes arrived.
      try{if(env.apply(d)===false){stop();return}}catch(_){fail(es);return}
      if(source!==es)return;
      last=env.now();healthy=true;failures=0;
    });
    es.onerror=()=>fail(es);
    watch=env.setInterval(()=>{if(source===es&&env.now()-last>30000)fail(es)},5000);
  }
  return {start,stop,healthy:()=>healthy};
}
const roomEvents=makeRoomEvents({
  EventSource:typeof EventSource==="function"?EventSource:null,
  apply:d=>applyStatus(d),
  canRun:()=>!!csrf&&!stalePage&&!document.hidden,
  fallback:()=>scheduleRefresh(),
  setTimeout:(f,ms)=>setTimeout(f,ms),clearTimeout:id=>clearTimeout(id),
  setInterval:(f,ms)=>setInterval(f,ms),clearInterval:id=>clearInterval(id),
  now:()=>Date.now()
});
// Raw markup is also executed by headless browser contract tests before
// server-side placeholders are substituted. Treat that as no preset data.
const ROOM_ACCENTS=(()=>{try{return JSON.parse(__SC_ACCENTS__)}catch(_){return {}}})();
let appliedAccent="";
function applyAccentPreset(value){
  const preset=Object.hasOwn(ROOM_ACCENTS,value)?value:"default";
  const colours=ROOM_ACCENTS[preset];
  if(!colours||preset===appliedAccent)return;
  appliedAccent=preset;
  const root=document.documentElement.style;
  for(const scheme of ["dark","light"]){
    root.setProperty("--sc-user-accent-"+scheme,colours[scheme].accent);
    root.setProperty("--sc-user-on-accent-"+scheme,colours[scheme].on_accent);
  }
}
let roomSnapshotEpoch="",roomSnapshotVersion=-1;
// A delayed poll or SSE frame must never roll a newer same-run film state back.
function acceptRoomSnapshot(d){const epoch=d&&d.stream_epoch,ver=d&&d.state&&d.state.snapshot_version;if(typeof epoch!=="string"||!epoch||epoch.length>64||!Number.isSafeInteger(ver)||ver<0)return true;if(epoch!==roomSnapshotEpoch){roomSnapshotEpoch=epoch;roomSnapshotVersion=ver;return true}if(ver<roomSnapshotVersion)return false;roomSnapshotVersion=ver;return true}
function playbackToggleCopy(state){
  if(state==="PLAYING"||state==="BUFFERING")return ["Pause","Pause playback on the TV or speaker for everyone"];
  if(state==="PAUSED")return ["Resume","Resume playback on the TV or speaker for everyone"];
  return ["Play / pause","Toggle playback on the TV or speaker for everyone"];
}
// With nothing playing, the main Play starts Up Next from the top (#3553). When it
// cannot, it stays visibly disabled and says why, never silently.
function upNextStart(s){
  const queue=Array.isArray(s&&s.queue)?s.queue:[];
  if(!s||s.active||s.preparing)return null;
  if(s.busy)return {ok:false,why:"SmoothCast is finishing another command."};
  if(!queue.length||typeof queue[0].id!=="string")return {ok:false,why:"Add something to Up Next, then press Play."};
  if(!(typeof s.receiver==="string"&&s.receiver.trim()))return {ok:false,why:"Choose a TV or speaker first, then press Play."};
  return {ok:true,id:queue[0].id,why:"Press Play to start Up Next on "+s.receiver.trim()+"."};
}
function renderPlaybackToggle(state){
  const button=document.querySelector('[data-action="play_pause"]');
  if(!button)return;
  const start=upNextStart(typeof shortcutState==="undefined"?null:shortcutState);
  const [label,description]=start?["Play",start.ok?"Start Up Next on the TV or speaker for everyone":start.why]:playbackToggleCopy(state);
  if(button.textContent!==label)button.textContent=label;
  if(button.title!==description)button.title=description;
  if(button.getAttribute("aria-label")!==description)button.setAttribute("aria-label",description);
}
function showJoinedRoom(){
  const entering=$("dashboard").hidden;
  if(entering)$("dashboard").hidden=false;
  if(entering)$("login").hidden=true;
  if($("uploadCard").hidden)$("uploadCard").hidden=false;
  if(entering&&!location.hash)$("homeHeading").focus({preventScroll:true});
  window.scRestoreDrafts?.();
  if(window.scBootReady)window.scBootReady();
}
const linkForm=$("linkForm");
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkPosting=false,linkAttempt=null,linkSignature="",youtubeSearchBusy=false;
const linkShortcut=$("openLinkAcquisition");
function openLinkAcquisition(){const panel=$("linkAcquisition");if(panel)panel.open=true}
if(linkShortcut)linkShortcut.addEventListener("click",()=>{openLinkAcquisition();$("linkInput").focus()});
function focusContributionControl(id){
  const control=$(id);
  if(control&&!control.disabled)control.focus({preventScroll:true});
}
$("openUploadEntry").addEventListener("click",()=>focusContributionControl("videoFile"));
$("openFindEntry").addEventListener("click",()=>focusContributionControl("findInput"));
document.querySelectorAll("[data-home-link]").forEach(link=>link.addEventListener("click",()=>{
  openLinkAcquisition();
  const input=$("linkInput");
  if(input)setTimeout(()=>input.focus({preventScroll:true}),0);
}));
if(location.hash==="#linkAcquisition")openLinkAcquisition();
(function(){
  const toggle=$("homeAddToggle"),group=$("homeActions");
  if(!toggle||!group)return;
  function setOpen(open,focus){
    group.hidden=!open;toggle.setAttribute("aria-expanded",open?"true":"false");
    if(open&&focus){const first=group.querySelector(".home-action");if(first)first.focus({preventScroll:true})}
    if(!open&&focus)toggle.focus({preventScroll:true});
  }
  toggle.addEventListener("click",()=>setOpen(group.hidden,group.hidden));
  group.addEventListener("click",event=>{if(event.target.closest(".home-action"))setOpen(false,false)});
  document.addEventListener("keydown",event=>{
    if(event.key==="Escape"&&!group.hidden){event.preventDefault();setOpen(false,true)}
  });
})();
window.addEventListener("hashchange",()=>{if(location.hash==="#linkAcquisition")openLinkAcquisition()});
let externalAcquire=null,externalAcquireAttempt=null,externalAcquireBusy=false;
function externalAcquireIdentity(state){
  const x=state?.state==="EXTERNAL"?state.external:null;
  if(!x)return null;
  const a=x.acquisition||{};
  return {id:typeof a.youtube_id==="string"&&/^[A-Za-z0-9_-]{11}$/.test(a.youtube_id)?a.youtube_id:null,
          query:typeof a.query==="string"&&a.query.trim()&&a.query.length<=240?a.query.trim():null,
          mirror:x.duration_provenance==="mirroring"};
}
function exactExternalMeshMatch(query,result){
  // Do not choose from truncated, stale or still-running federated searches.
  if(!result||result.partial!==false||result.next!==null||
     (Array.isArray(result.pending_origins)&&result.pending_origins.length)||!Array.isArray(result.groups))return null;
  const film=/^(.+) \(((?:19[2-9]|20[0-4])\d)\)$/.exec(query||"");
  const episode=/^(.+) S(\d{2,3})E(\d{2,3})$/.exec(query||"");
  if(!film&&!episode)return null;
  const norm=v=>typeof v==="string"?v.toLowerCase().normalize("NFKC").replace(/[^\p{L}\p{N}]+/gu," ").trim():"";
  const keys=new Set();
  for(const group of result.groups){
    if(!group||!Array.isArray(group.items))return null;
    for(const row of group.items){
      if(!row||typeof row.id!=="string"||!row.id||row.id.length>256)continue;
      const matches=film?group.type==="films"&&norm(row.title)===norm(film[1])&&row.year===Number(film[2])&&!row.show&&row.season==null&&row.episode==null:
        norm(row.show)===norm(episode[1])&&row.season===Number(episode[2])&&row.episode===Number(episode[3]);
      if(matches)keys.add(row.id);
    }
  }
  if(keys.size!==1)return null;
  const key=[...keys][0];
  return result.groups.some(group=>group.items.some(row=>row?.id===key&&Array.isArray(row.copies)&&row.copies.some(copy=>copy?.online===true)))?key:null;
}
function syncExternalAcquire(state){
  const next=externalAcquireIdentity(state);
  if(JSON.stringify(next)!==JSON.stringify(externalAcquire)){
    externalAcquire=next;externalAcquireAttempt=null;
    const status=$("externalAcquireStatus");if(status){status.hidden=true;status.textContent=""}
  }
  const button=$("identifyExternal");if(button)button.disabled=!next||externalAcquireBusy;
}
$("identifyExternal")?.addEventListener("click",async()=>{
  const current=externalAcquire,button=$("identifyExternal"),status=$("externalAcquireStatus");
  if(!current||externalAcquireBusy||!csrf)return;
  const say=message=>{if(current===externalAcquire&&status){status.hidden=false;status.textContent=message}};
  if(!current.id){
    if(!current.query){say(current.mirror?"Source identity unavailable. Connect the source tab to identify this mirrored video.":"Waiting for identifiable source metadata.");return}
    const session=csrf;
    externalAcquireBusy=true;button.disabled=true;say("Identified "+current.query+". Checking the mesh…");
    try{
      const film=/^(.+) \(((?:19[2-9]|20[0-4])\d)\)$/.exec(current.query);
      const episode=/^(.+) S(\d{2,3})E(\d{2,3})$/.exec(current.query);
      let key=null;
      if(film||episode){
        const response=await fetch("/api/search?q="+encodeURIComponent((film||episode)[1])+"&limit=50",{credentials:"same-origin"});
        if(response.ok)key=exactExternalMeshMatch(current.query,await response.json());
      }
      if(current!==externalAcquire||csrf!==session)return;
      if(key){
        if(!externalAcquireAttempt)externalAcquireAttempt="qa"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36);
        const reply=await post("/api/action",{action:"queue_add_key",key,queue_revision:queueRevision,queue_command_id:externalAcquireAttempt});
        if(csrf===session)say(reply.message||"Exact mesh copy requested. Follow progress in Queue.");
        void refresh();return;
      }
      const input=$("findInput");if(!input)return;
      say("Identified "+current.query+". No unique verified mesh copy; choose a source in Find.");
      location.hash="#findPanel";input.value=current.query;input.dispatchEvent(new Event("input"));input.focus();
    }catch(error){if(csrf===session)say(error.message||"Mesh lookup failed; retry safely.")}
    finally{externalAcquireBusy=false;button.disabled=!externalAcquire}
    return;
  }
  if(!linkCapabilities.youtube||linkStorageAvailable===false){say("Identified the exact YouTube video; no eligible download worker or storage is available.");return}
  if(!window.confirm("Download this identified video and add it to Up Next? Confirm that you are authorised to download it."))return;
  if(current!==externalAcquire)return;
  if(!externalAcquireAttempt)externalAcquireAttempt="ext-"+Date.now()+"-"+Math.random().toString(36).slice(2);
  externalAcquireBusy=true;button.disabled=true;say("Identified exact source. Requesting download…");
  const session=csrf;
  try{
    const reply=await post("/api/link-jobs",{url:"https://www.youtube.com/watch?v="+current.id,request_id:externalAcquireAttempt,authorised:true});
    if(csrf===session)say(reply.message||"Download accepted; follow progress in Queue.");
    void refresh();
  }catch(error){if(csrf===session)say(error.message||"Download request failed; retry safely.")}
  finally{externalAcquireBusy=false;button.disabled=!externalAcquire}
});
function updateLinkControls(){
  function linkWorkerExplanation(kind){
    const owner=typeof linkOwnerEnabled==="undefined"?null:linkOwnerEnabled;
    const prerequisites=typeof linkLocalPrerequisites==="undefined"?null:linkLocalPrerequisites;
    if(owner?.[kind]===false)return "Ask the host to enable guest downloads in Settings → Shared room on the SmoothCast computer.";
    const local=prerequisites?.[kind],missing=[];
    if(local?.engine===false)missing.push(kind==="youtube"?"yt-dlp":"aria2c");
    if(local?.probe===false)missing.push("FFprobe");
    if(local?.isolation===false)missing.push("isolated worker launcher");
    if(missing.length)return "No eligible worker is currently available. Host prerequisites missing at startup: "+missing.join(", ")+". Ask the host to install them on the SmoothCast computer (the launcher: Settings → Maintenance → Set up link isolation), then restart SmoothCast.";
    return "Ask the host to check the acquisition worker: Settings → Maintenance → Set up link isolation. You can keep the link here.";
  }
  const search=$("youtubeSearch"),availability=$("youtubeAvailability");
  if(search&&availability){
    const ready=linkCapabilities.youtube_search??linkCapabilities.youtube;
    search.disabled=false;
    availability.textContent=ready?"Search YouTube explicitly; your house search stays local.":"YouTube search is unavailable. "+linkWorkerExplanation("youtube");
  }
  const magnetSearch=$("magnetSearch"),magnetAvailability=$("magnetAvailability");
  if(magnetSearch&&magnetAvailability){
    magnetSearch.disabled=false;
    magnetAvailability.textContent=linkCapabilities.magnet_search?(linkCapabilities.magnet?"Search titles, artists and subjects across open films and audio.":"Search and copy magnets now; no qualified download worker available."):"Magnet discovery needs a qualified HTTPS search worker and curl. Download readiness is separate.";
  }
  const input=$("linkInput"),consent=$("linkAuthorised"),button=$("linkSubmit"),label=$("linkAvailability");
  if(!input||!consent||!button||!label)return false;
  const value=String(input.value||"").trim();
  // Advisory preflight only; the server remains the validation/policy authority.
  function classify(text){
    const fail=message=>({kind:null,message});
    if(!text)return {kind:null,message:""};
    if(text.length>1500)return fail("This link is too long. Copy the video's share link instead.");
    if(/[\s\x00-\x1f\x7f]/.test(text))return fail("Paste just one link, without surrounding text or spaces. For a title, use Find.");
    const queryValues=(query,key)=>{
      const fields=query.split("&");
      if(fields.length>80)throw Error("Too many link parameters");
      return fields.filter(Boolean).map(field=>{
        const i=field.indexOf("="),decode=x=>decodeURIComponent(x.replace(/\+/g," "));
        return i<0?[decode(field),""]:[decode(field.slice(0,i)),decode(field.slice(i+1))];
      }).filter(pair=>pair[0]===key&&pair[1]).map(pair=>pair[1]);
    };
    try{
      if(/^magnet:/i.test(text)){
        const match=/^magnet:\?([^#]+)$/.exec(text);
        if(match){
          const xt=queryValues(match[1],"xt");
          if(xt.length===1&&/^urn:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})$/i.test(xt[0]))return {kind:"magnet"};
        }
        return fail("This magnet is incomplete or unsupported. Copy a single BitTorrent v1 magnet from its source.");
      }
      const match=/^https:\/\/([^/?#]+)([^?#]*)(?:\?([^#]*))?(?:#.*)?$/.exec(text);
      if(match){
        const host=match[1].toLowerCase().replace(/:443$/,""),path=match[2],query=match[3]||"";
        const youtube=["youtube.com","www.youtube.com","m.youtube.com","youtu.be"].includes(host);
        if(youtube){
          const ids=path==="/watch"&&host!=="youtu.be"?queryValues(query,"v"):[host==="youtu.be"?path.slice(1):path.startsWith("/shorts/")?path.slice(8):""];
          if(ids.length===1&&/^[A-Za-z0-9_-]{11}$/.test(ids[0]))return {kind:"youtube"};
          return fail("Choose one YouTube video or Short, then copy its Share link. Channel and playlist links are not supported.");
        }
        return fail("This website is not supported for downloads here. Use a YouTube video, magnet link, shared library or a file from your device.");
      }
      if(/^http:\/\//i.test(text))return fail("Use the secure HTTPS Share link from the video page.");
      if(/^(?:www\.)?(?:youtube\.com|youtu\.be)\//i.test(text))return fail("Copy the complete YouTube Share link, including https://.");
      return fail("Looking for a title? Use Find. To add a download, paste a YouTube video or magnet link.");
    }catch(_){return fail("The link contains invalid parameters. Copy a fresh Share link and try again.")}
  }
  const intent=classify(value),kind=intent.kind;
  const sourceName=kind==="youtube"?"YouTube":"BitTorrent magnets";
  const sources=[linkCapabilities.youtube?"YouTube":null,linkCapabilities.magnet?"BitTorrent magnets":null].filter(Boolean);
  const allowed=!!(kind&&linkCapabilities[kind]&&linkStorageAvailable!==false);
  input.disabled=linkPosting;consent.disabled=linkPosting;
  button.disabled=!allowed||linkPosting||!consent.checked;
  button.textContent=linkPosting?"Submitting…":kind==="youtube"?"Add YouTube video to Up Next":kind==="magnet"?"Add torrent media to Up Next":"Download and add to Up Next";
  if(linkStorageAvailable===false){
    label.textContent="Download storage is busy or unavailable. Ask whoever runs SmoothCast to check it and restart the room. Existing media is preserved.";
  }else if(value&&!kind){
    label.textContent=intent.message;
  }else if(kind&&!allowed){
    label.textContent=sourceName+" unavailable in this room. "+linkWorkerExplanation(kind);
  }else if(kind){
    label.textContent=sourceName+" recognised. "+(consent.checked?"Ready to request download; playback will not be interrupted.":"Confirm permission to download and add to Up Next.");
  }else{
    label.textContent=sources.length?"Available: "+sources.join(" and ")+".":"Downloads are not ready. Ask the host to enable guest downloads in Settings → Shared room, or check the acquisition worker in Settings → Maintenance. You can still add files or use shared libraries.";
  }
  return !button.disabled;
}
function renderLinkJobs(state){
  linkCapabilities={...(state.link_capabilities||{}),youtube_search:state.link_search_available,magnet_search:state.magnet_search_available};
  linkOwnerEnabled=state.link_owner_enabled||null;
  linkLocalPrerequisites=state.link_local_prerequisites||null;
  linkStorageAvailable=state.link_storage_available;
  updateLinkControls();
  const list=$("linkJobs");if(!list||typeof list.replaceChildren!=="function")return;
  const jobs=Array.isArray(state.link_jobs)?state.link_jobs.slice(-24):[];
  const panel=$("linkJobPanel");if(panel)panel.hidden=!jobs.some(job=>!["pending","resolving","downloading","verifying","queueing"].includes(job.stage));
  const signature=JSON.stringify(jobs);
  if(signature===linkSignature)return;linkSignature=signature;
  queueLinkJobs=jobs.filter(job=>["pending","resolving","downloading","verifying","queueing"].includes(job.stage));paintIncomingSoon();
  const stages={pending:"Waiting to start",resolving:"Resolving source / torrent metadata",downloading:"Downloading",verifying:"Checking completed media",queueing:"Submitting to Up Next",ready:"Added to Up Next",failed:"Failed",cancelled:"Cancelled",delivery_uncertain:"Queue acceptance uncertain — check Up Next"};
  // Progress-only snapshots must not destroy a focused or pending action.
  const previous=new Map(Array.from(list.children,row=>[row.dataset.linkJobId,row]));
  // Open for a newly active job, not every progress snapshot. Respect a
  // guest who closes the disclosure while a download continues.
  const active=stage=>["pending","resolving","downloading","verifying","queueing"].includes(stage);
  if(jobs.some(job=>active(job.stage)&&!active(previous.get(String(job.id))?.dataset.linkJobStage)))openLinkAcquisition();
  jobs.slice().reverse().forEach((job,index)=>{
    const id=String(job.id);
    let row=previous.get(id);
    if(!row){
      row=document.createElement("li");row.dataset.linkJobId=id;
      const heading=document.createElement("strong"),detail=document.createElement("p");
      detail.className="muted";
      const meter=document.createElement("progress"),stats=document.createElement("p"),error=document.createElement("p");
      meter.setAttribute("aria-label","Download progress");
      stats.className=error.className="field-hint";
      const action=(verb,success)=>{
        const button=document.createElement("button");
        button.type="button";button.className="secondary tiny";button.textContent=verb==="cancel"?"Cancel download":"Retry download";
        button.addEventListener("click",async()=>{
          if(button.disabled||button.hidden)return;
          button.disabled=true;
          try{const reply=await post("/api/link-jobs/"+verb,{id});showError("linkFeedback",reply.message||success);void refresh()}
          catch(error){showError("linkFeedback",error.message);button.disabled=false}
        });
        return button;
      };
      row.append(heading,detail,meter,stats,error,action("cancel","Cancellation requested"),action("retry","Retry accepted"));
    }
    previous.delete(id);
    row.dataset.linkJobStage=job.stage;
    const [heading,detail,meter,stats,error,cancel,retry]=row.children;
    const setText=(node,value)=>{if(node.textContent!==value)node.textContent=value};
    setText(heading,job.title||"Download");
    const sourceLabel=job.kind==="youtube"?"YouTube":job.kind==="magnet"?"BitTorrent magnet":"Link";
    setText(detail,sourceLabel+" · "+(job.interrupted?"Interrupted":stages[job.stage]||"State unavailable")+" · "+(job.executor||"Executor unknown"));
    const received=Number.isSafeInteger(job.received)&&job.received>=0?job.received:null;
    const total=Number.isSafeInteger(job.total)&&job.total>0?job.total:null;
    const progressing=job.stage==="downloading"||job.stage==="resolving";
    meter.hidden=!progressing;stats.hidden=!active(job.stage);
    if(progressing){
      if(received!==null&&total!==null&&received<=total){
        if(meter.max!==total)meter.max=total;
        if(!meter.hasAttribute("value")||meter.value!==received)meter.value=received;
      }else if(meter.hasAttribute("value"))meter.removeAttribute("value");
    }
    if(active(job.stage))setText(stats,progressing?transferLine(received,total,job.rate,job.elapsed)
      :Number.isFinite(job.elapsed)?clock(job.elapsed)+" elapsed":"");
    error.hidden=!job.error;setText(error,job.error||"");
    for(const [button,allowed,verb] of [[cancel,job.can_cancel,"Cancel"],[retry,job.can_retry,"Retry"]]){
      button.hidden=!allowed;
      if(!allowed)button.disabled=false;
      const label=verb+" "+(job.title||"acquisition");
      if(button.getAttribute("aria-label")!==label)button.setAttribute("aria-label",label);
    }
    const current=list.children[index]||null;
    if(current!==row)list.insertBefore(row,current);
  });
  for(const row of previous.values())row.remove();
}
if(linkForm&&typeof linkForm.addEventListener==="function"){
  $("linkInput").addEventListener("input",updateLinkControls);
  $("linkAuthorised").addEventListener("change",updateLinkControls);
  linkForm.addEventListener("submit",async event=>{
    event.preventDefault();if(!updateLinkControls())return;
    const url=$("linkInput").value.trim();if(!url)return;
    if(!linkAttempt||linkAttempt.url!==url)linkAttempt={url,id:"link-"+Date.now()+"-"+Math.random().toString(36).slice(2)};
    linkPosting=true;updateLinkControls();showError("linkFeedback","Sending to the SmoothCast computer…");
    try{
      const result=await post("/api/link-jobs",{url,request_id:linkAttempt.id,authorised:true});
      $("linkInput").value="";$("linkAuthorised").checked=false;linkAttempt=null;
      showError("linkFeedback",result.message||"Download accepted");void refresh();
    }catch(error){showError("linkFeedback",error.message)}
    finally{linkPosting=false;updateLinkControls()}
  });
}
let libraryCopySignature="";
function renderLibraryCopies(state){
  const list=$("libraryCopyRows");if(!list)return;
  const rows=Array.isArray(state.library_copies)?state.library_copies.slice(-24).reverse():null;
  const panel=$("libraryCopiesPanel");if(panel)panel.hidden=!rows?.some(row=>row.stage!=="copying"&&row.stage!=="ready");
  queueLibraryCopies=(rows||[]).filter(row=>row.stage==="copying");paintIncomingSoon();
  const signature=JSON.stringify(rows);if(signature===libraryCopySignature)return;libraryCopySignature=signature;
  if(!rows||!rows.length){list.replaceChildren();return}
  const labels={copying:"Copying and verifying media",ready:"Queue accepted",failed:"Copy failed — try again from Find",cancelled:"Cancelled",uncertain:"Queue acceptance uncertain — check Up Next"};
  list.replaceChildren(...rows.filter(row=>row.stage!=="copying"&&row.stage!=="ready").map(row=>{
    const li=document.createElement("li"),title=document.createElement("strong"),detail=document.createElement("p");
    title.textContent=row.title||"Shared media";
    detail.className="field-hint";
    detail.textContent=[labels[row.stage]||"Unknown status",row.origin?"Requested from "+row.origin:"",row.contributor?"Added by "+row.contributor:""].filter(Boolean).join(" · ");
    li.append(title,detail);return li;
  }));
}
let queueLinkJobs=[],queueLibraryCopies=[];const linkCancelling=new Set();
// Declared before paintIncoming() prunes it: a later top-level const would be in its TDZ if a paint ran during load.
const transferMeters=new Map();
// Cancel from the queue row itself: the same owner-checked endpoint as the Downloads panel.
async function cancelLinkJob(id){
  const say=text=>{showError("linkFeedback",text);const f=$("queueFeedback");if(f)f.textContent=text};
  linkCancelling.add(id);say("Cancelling download…");paintIncomingSoon();
  try{const reply=await post("/api/link-jobs/cancel",{id});say(reply.message||"Cancellation requested")}
  catch(error){linkCancelling.delete(id);say(error.message)}
  paintIncomingSoon();void refresh();
}
let roomTransferSignature=null,serverTransfers=[],localUploads=[],localUploadIndex=0,nowRow=null,incomingPaint=0;
const INCOMING_CHIPS={copying:"Copying from mesh",pending:"Waiting",resolving:"Finding source",downloading:"Downloading",queueing:"Submitting",waiting:"Waiting",paused:"Paused — resume available",retry:"Delivery needs retry",receiving:"Uploading",buffering:"Starting playback",verifying:"Checking",submitting:"Requesting delivery",awaiting_acceptance:"Awaiting host",receipt_pending:"Media saved · receipt pending"};
const NOW_CHIPS={PLAYING:"Playing",PAUSED:"Paused",BUFFERING:"Buffering",IDLE:"Preparing"};
function renderRoomTransfers(state){
  const rows=Array.isArray(state.room_transfers)?state.room_transfers.slice(0,24):[];
  const signature=JSON.stringify(rows);
  if(signature!==roomTransferSignature){roomTransferSignature=signature;serverTransfers=rows}
  const active=state.active||state.preparing;
  const key=active?[state.title,state.state,state.receiver,state.preparing].join("|"):"";
  nowRow=active?{id:"now",cls:"now",title:state.title||"Preparing playback…",
    stage:state.preparing&&!state.active?"IDLE":String(state.state||"PLAYING"),
    note:state.receiver?"Playing on "+state.receiver:"",pos:Number(state.position)||0,dur:Number(state.duration)||0,key}:null;
  paintIncomingSoon();
}
function setLocalUploads(files){
  localUploads=Array.from(files||[],f=>({name:f.name,size:f.size,received:0,stage:"waiting"}));
  localUploadIndex=0;paintIncomingSoon();
}
function retireLocalUpload(index){
  // Keep batch indices stable. The host owns accepted queue/playback rows.
  if(localUploads[index]){
    localUploads[index]=null;
    paintIncomingSoon();
  }
}
function localUploadProgress(phase,received,total,note,transferId){
  if(!localUploads.length)return;
  if(phase==="choose"){if(!(total>0)){localUploads=[];paintIncomingSoon()}return}
  const m=/^File (\d+) of/.exec(note||"");
  if(m)localUploadIndex=Math.max(0,Number(m[1])-1);
  const row=localUploads[localUploadIndex];if(!row)return;
  row.stage=/^(Paused|Resumable)/.test(note)?"paused":/^Action not confirmed/.test(note)?"retry":
    ({prepare:"waiting",transfer:"receiving",verify:"verifying",deliver:"submitting"}[phase]||row.stage);
  if(typeof transferId==="string"&&/^[0-9a-f]{24}$/.test(transferId))row.transferId=transferId;
  row.received=Number(received)||0;row.size=Number(total)||row.size;
  paintIncomingSoon();
}
function paintIncomingSoon(){
  if(incomingPaint)return;
  incomingPaint=requestAnimationFrame(()=>{incomingPaint=0;paintIncoming()});
}
function queueTransferFacts(row,rate,label){
  const bytes=Number.isFinite(row.received)&&row.received>=0,known=bytes&&row.size>0&&row.received<=row.size;
  const running=["receiving","buffering","downloading","copying"].includes(row.stage);
  const speed=running&&Number.isFinite(rate)&&rate>0;
  const facts=[["Size",row.size>0?fileUnits(row.size):"Unknown"],["Progress",known?Math.floor(row.received*100/row.size)+"% · "+fileUnits(row.received):bytes?fileUnits(row.received)+" received":"Unknown"],
    ["Rate",speed?(rate/1000000).toFixed(2)+" MB/s":"—"],["Time left",speed&&known&&row.received<row.size?clock((row.size-row.received)/rate):"—"],
    ["Type",mediaKindLabel(row.kind)||({youtube:"YouTube",magnet:"BitTorrent"}[row.kind])||"Unknown"],["Status",label],["Mesh / route",row.source||"Not reported"],
    ["Durable bytes",Number.isFinite(row.committed)?fileUnits(row.committed):"Not reported"]];
  if(row.local)for(const [name,id] of [["Operation","transferOperation"],["Elapsed","transferElapsed"],["In flight","transferInFlight"],["Host response","transferResponse"],["Delivery","transferDelivery"],["Confirmed offset","transferAck"]])facts.push([name,$(id)?.textContent||"—"]);
  return facts;
}
function appendQueueFacts(node,facts){
  const key=JSON.stringify(facts);if(node.dataset.facts===key)return;node.dataset.facts=key;
  let grid=node.children[0];
  if(!grid){grid=document.createElement("dl");grid.className="queue-facts";node.append(grid)}
  if(grid.children.length!==facts.length){
    const cells=facts.map(()=>{const cell=document.createElement("div");cell.append(document.createElement("dt"),document.createElement("dd"));return cell});
    grid.replaceChildren(...cells);
  }
  facts.forEach(([name,value],i)=>{
    const [dt,dd]=grid.children[i].children;
    if(dt.textContent!==name)dt.textContent=name;
    if(dd.textContent!==value)dd.textContent=value;
  });
}
function paintIncoming(){
  const q=queueElement;if(!q)return;
  const byId=new Map(localUploads.filter(l=>l?.transferId).map(l=>[l.transferId,l]));
  const seen=new Set(serverTransfers.map(r=>r.id));
  const rows=[];
  // A current queue entry already carries aria-current and its own playback label.
  // Match the authoritative queue identity, never a filename/title (repeats are valid).
  if(nowRow&&!q.querySelector(':scope > li[data-queue-id][aria-current="true"]'))rows.push(nowRow);
  for(const r of serverTransfers){
    const own=byId.get(r.id);
    const stage=r.stage!=="receipt_pending"&&own&&["paused","retry"].includes(own.stage)?own.stage:r.stage;
    rows.push({id:"s"+r.id,cls:"incoming",title:r.title||"Incoming media",stage,
      received:Number(r.received)||0,size:Number(r.size)||0,kind:r.media_kind,source:own?"This device → room":"Guest → room",local:!!own&&stage!=="waiting",
      committed:Number.isSafeInteger(r.committed)&&r.committed>=0&&r.committed<=r.received?r.committed:null,
      note:[own?"From this device":"",r.batch_total>1?"File "+r.batch_index+" of "+r.batch_total:"",r.intent==="queue"?"Up Next":"Play now"].filter(Boolean).join(" · "),
      cancel:own?{kind:"upload"}:null});
  }
  localUploads.forEach((l,i)=>{if(l&&!seen.has(l.transferId))rows.push({id:"l"+i+"|"+l.name,cls:"incoming",title:l.name,stage:l.stage,
    received:l.received,size:l.size,kind:/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(l.name)?"audio":"video",source:"This device → room",local:i===localUploadIndex&&l.stage!=="waiting",note:"From this device",cancel:{kind:"upload"}})});
  for(const job of queueLinkJobs)rows.push({id:"j"+job.id,cls:"incoming",title:job.title||"Download",stage:job.stage,
    received:Number.isSafeInteger(job.received)?job.received:null,size:Number.isSafeInteger(job.total)?job.total:0,rate:job.rate,elapsed:job.elapsed,kind:job.kind,source:job.executor||"Link acquisition",note:"Link download",cancel:job.can_cancel?{kind:"link",id:String(job.id)}:null,cancelling:!!job.cancelling});
  for(const copy of queueLibraryCopies)rows.push({id:"m"+copy.id,cls:"incoming",title:copy.title||"Shared media",stage:"copying",received:Number.isSafeInteger(copy.received)?copy.received:null,size:Number.isSafeInteger(copy.size)?copy.size:0,source:copy.origin||"Mesh peer",note:"Shared-library copy"});
  const transfers=rows.filter(row=>row.cls==="incoming");
  const badge=$("barTransfers");
  if(badge){
    const attention=transfers.some(row=>["paused","retry","receipt_pending"].includes(row.stage));
    const allKnown=transfers.length>0&&transfers.every(row=>Number.isSafeInteger(row.size)&&row.size>0&&Number.isSafeInteger(row.received)&&row.received>=0&&row.received<=row.size);
    const total=allKnown?transfers.reduce((sum,row)=>sum+row.size,0):0;
    const received=allKnown?transfers.reduce((sum,row)=>sum+row.received,0):0;
    const pct=total>0&&Number.isSafeInteger(total)?Math.floor(received*100/total):null;
    const progress=attention?"Paused / retry":pct===100?"Checking":pct===null?"Active":pct+"%";
    const hideBadge=transfers.length===0;
    if(badge.hidden!==hideBadge)badge.hidden=hideBadge;
    if(transfers.length){
      monitorText("barTransferCount",transfers.length+" ↑");
      monitorText("barTransferProgress",progress);
      const label=transfers.length+" file transfer"+(transfers.length===1?"":"s")+" · "+progress+" · Open Queue";
      if(badge.getAttribute("aria-label")!==label)badge.setAttribute("aria-label",label);
      if(badge.title!==label)badge.title=label;
    }
  }
  const summary=typeof $==="function"?$("queueTransferSummary"):null;
  if(summary){
    const count=rows.filter(row=>row.cls==="incoming").length;
    const attention=rows.some(row=>["paused","retry","receipt_pending"].includes(row.stage));
    const copy=count?count+" incoming file"+(count===1?"":"s")+(attention?" · Your transfer needs attention":" · progress shown below"):"No active uploads";
    if(summary.textContent!==copy)summary.textContent=copy;
  }
  const old=new Map(Array.from(q.querySelectorAll(":scope > li.pinned"),li=>[li.dataset.incomingId,li]));
  const empty=q.querySelector(":scope > li.empty");
  if(empty&&empty.hidden!==(rows.length>0))empty.hidden=rows.length>0;
  rows.forEach((row,index)=>{
    let li=old.get(row.id);
    if(!li){
      li=document.createElement("li");li.className="queue-item pinned "+row.cls;li.dataset.incomingId=row.id;
      const text=document.createElement("div"),detail=document.createElement("div"),chip=document.createElement("span");
      text.append(document.createElement("strong"),detail);detail.className="muted";chip.className="chip";
      const side=document.createElement("div"),stop=document.createElement("button");side.className="queue-actions";
      stop.type="button";stop.className="secondary tiny";stop.hidden=true;
      stop.addEventListener("click",()=>{
        const target=li._cancel;if(!target||stop.disabled)return;
        if(target.kind==="link")return cancelLinkJob(target.id);
        else{$("cancelUpload").click();paintIncomingSoon()}
      });
      side.append(chip,stop);
      const inspect=document.createElement("div");inspect.className="queue-row-inspect";
      li.append(text,side,document.createElement("progress"),inspect);li.tabIndex=0;
    }
    old.delete(row.id);
    const [text,side,meter,inspect]=li.children,chip=side.firstChild;
    li.dataset.expanded="true";
    const upload=row.cls==="incoming",known=Number.isFinite(row.received)&&row.received>=0&&row.size>0&&row.received<=row.size,pct=known?Math.floor(row.received*100/row.size):null;
    const byteProgress=upload&&["receiving","buffering","paused","retry","downloading","copying"].includes(row.stage);
    const label=upload?(INCOMING_CHIPS[row.stage]||"Waiting")+(byteProgress&&pct!==null?" "+pct+"%":""):(NOW_CHIPS[row.stage]||"Playing");
    if(text.children[0].textContent!==row.title)text.children[0].textContent=row.title;
    const m=byteProgress&&Number.isFinite(row.received)&&["receiving","buffering","copying"].includes(row.stage)?meterTransfer(row.id+"|"+(row.source||""),row.received,performance.now()):null;
    const rate=Number.isFinite(row.rate)&&row.rate>0?row.rate:m?.rate;
    const live=byteProgress?transferLine(row.received,row.size,rate,row.elapsed??m?.elapsed):"";
    const durable=row.committed!==null&&row.committed!==undefined?"Durably saved "+fileUnits(row.committed):"";
    const detail=[row.note,live,durable].filter(Boolean).join(" · ");
    if(text.children[1].textContent!==detail)text.children[1].textContent=detail;
    appendQueueFacts(inspect,upload?queueTransferFacts(row,rate,label):[["Status",label],["Position",clock(row.pos)],["Length",row.dur>0?clock(row.dur):"Unknown"],["Route",row.note||"Not reported"]]);
    if(chip.textContent!==label)chip.textContent=label;
    chip.title=upload?"Current transfer stage reported by the room. Percentages measure received bytes, not queue acceptance.":"Current receiver playback state reported by the room.";
    if(li.dataset.stage!==row.stage)li.dataset.stage=row.stage;
    li.setAttribute("aria-label",row.title+": "+label);
    // A progressive Play-now upload is the cast itself: no Cancel there, the host refuses it.
    const stop=side.children[1],cancellable=!!row.cancel&&upload&&!["buffering","submitting","awaiting_acceptance","queueing","receipt_pending"].includes(row.stage);
    li._cancel=cancellable?row.cancel:null;stop.hidden=!cancellable;
    if(cancellable){
      const busyCancel=row.cancel.kind==="link"?(row.cancelling||linkCancelling.has(row.cancel.id)):cancelUpload;
      const caption=busyCancel?"Cancelling…":"Cancel",name=row.cancel.kind==="link"?"download":batchTotal>1||localUploads.length>1?"upload (this and remaining files in the batch)":"upload";
      if(stop.textContent!==caption)stop.textContent=caption;
      stop.disabled=busyCancel;
      const aria="Cancel "+name+" of "+row.title;if(stop.getAttribute("aria-label")!==aria)stop.setAttribute("aria-label",aria);
      stop.title=aria+". This does not remove media already accepted into Up Next.";
    }
    const total=upload?row.size:row.dur,value=upload?row.received:row.pos;
    meter.title=upload?"Received bytes only; media checks and queue acceptance can follow.":"Playback progress against the known duration.";
    meter.hidden=!upload&&!(total>0);
    if(total>0&&Number.isFinite(value)&&value>=0&&value<=total){if(meter.max!==total)meter.max=total;if(!meter.hasAttribute("value")||meter.value!==value)meter.value=value}
    else if(meter.hasAttribute("value"))meter.removeAttribute("value");
    const current=q.children[index]||null;
    if(current!==li)q.insertBefore(li,current);
  });
  for(const li of old.values())li.remove();
  for(const id of Array.from(transferMeters.keys()))if(!rows.some(r=>r.id===id||r.id+"|"+(r.source||"")===id))transferMeters.delete(id);
  // A pending cancel lives only while the job can still be cancelled; a retried job (same id) must not stay 'Cancelling…'.
  for(const id of Array.from(linkCancelling))if(!queueLinkJobs.some(j=>String(j.id)===id))linkCancelling.delete(id);
}
function playbackFeedback(state){
  const feedback=state.cast_feedback;
  if(feedback&&feedback.receiver===state.receiver&&typeof feedback.message==="string"){
    if(feedback.state==="failed")return "Cast failed: "+feedback.message;
    if(feedback.state==="cancelled")return feedback.message;
    if(feedback.state==="preparing"&&state.busy)return feedback.message;
  }
  return "";
}
function quickCastDestinationCopy(receiver){
  return receiver?"Selected screen: "+receiver+". SmoothCast checks availability before sending any file.":
    "No screen selected. Choose one before casting, or add your file to Up Next instead.";
}
function renderQueueDestination(state){
  const quickStatus=$("quickCastStatus"),quickCopy=quickCastDestinationCopy(state.receiver);
  if(quickStatus&&quickStatus.textContent!==quickCopy)quickStatus.textContent=quickCopy;
  const mesh=$("queueMeshLink");
  const target=state.receiver||"No casting target selected";
  const playing=playbackFeedback(state)||(state.state_label||"Playback state unavailable")+(state.active&&state.title?" · "+state.title:"");
  const liveTarget=$("liveRoomTarget"),livePlayback=$("liveRoomPlayback");
  if(liveTarget&&liveTarget.textContent!==target)liveTarget.textContent=target;
  if(livePlayback&&livePlayback.textContent!==playing)livePlayback.textContent=playing;
  // The mesh panel owns visibility. Never infer remote readiness from room selection.
  if(mesh){const details=$("meshDetails");mesh.hidden=!details||details.hidden;}
}
let networkActivityKey=null;
function renderNetworkActivity(entries){
  const streams=Array.isArray(entries)?entries:[],activityRows=$("networkActivityRows");
  // Compare the displayed projection, not fractional receiver timestamps.
  // This list is read-only and privacy-trimmed: row slots need no LAN identity.
  const projected=streams.map(item=>{
    const timing=item.position==null?"":` · ${clock(item.position)}${item.duration==null?"":` / ${clock(item.duration)}`}`;
    return [item.title||"Media title unavailable",`${item.receiver||"Unknown receiver"} · ${item.protocol||"Receiver"} · ${item.state||"ACTIVE"}${timing}${item.is_local?" · This SmoothCast":""}`];
  });
  const signature=JSON.stringify(projected);
  if(signature===networkActivityKey)return;
  networkActivityKey=signature;
  const summary=$("networkActivitySummary");
  const message=streams.length?`${streams.length} active stream${streams.length===1?"":"s"} on reachable receivers`:"Nothing is playing on other TVs or speakers";
  if(summary.textContent!==message)summary.textContent=message;
  if(!projected.length){
    const li=document.createElement("li");
    li.textContent="When someone starts casting on this network, it appears here. Unreachable receivers are omitted.";
    activityRows.replaceChildren(li);
    return;
  }
  projected.forEach(([title,detail],index)=>{
    let li=activityRows.children[index];
    if(!li||li.children.length!==3){
      li=document.createElement("li");
      const heading=document.createElement("strong"),description=document.createElement("span");
      description.className="muted";
      li.append(heading,document.createElement("br"),description);
      const previous=activityRows.children[index];
      if(previous)previous.replaceWith(li);
      else activityRows.append(li);
    }
    if(li.children[0].textContent!==title)li.children[0].textContent=title;
    if(li.children[2].textContent!==detail)li.children[2].textContent=detail;
  });
  while(activityRows.children.length>projected.length)activityRows.lastElementChild.remove();
}
function renderSharedQueue(s){
  const revision=Number.isSafeInteger(s.queue_revision)?s.queue_revision:0;
  queuePlayingId=typeof s.queue_playing_id==="string"?s.queue_playing_id:null;
  if(queueElement.dataset)queueElement.dataset.playbackState=typeof s.state==="string"?s.state:"";
  renderQueue(s.queue,revision);
  const rows=Array.isArray(s.queue)?s.queue:[];
  const total=Number.isSafeInteger(s.queue_total)?Math.max(rows.length,s.queue_total):rows.length;
  queueTotal=total;
  const shown=Math.min(typeof queueLimit==="number"?queueLimit:100,rows.length);
  const text=rows.length?(shown<total?`${shown} of ${total} shown`:`${total} waiting`):"";
  const count=$("queueCount"),clear=$("clearQueue");
  if(count&&count.textContent!==text)count.textContent=text;
  const empty=!rows.length;
  if(clear.disabled!==empty)clear.disabled=empty;
  renderGlanceQueue(rows,total);
}
function renderStreamHealth(measured){
  const h=measured&&typeof measured==="object"?measured:{};
  const missing="Not measured",valid=n=>typeof n==="number"&&Number.isFinite(n)&&n>=0;
  const count=n=>valid(n)&&Number.isSafeInteger(n);
  const stat=(value,scale,unit,digits)=>{
    if(!value||!valid(value.last)||!valid(value.median)||!valid(value.p95)||!count(value.samples)||!value.samples)return missing;
    const fmt=n=>(n/scale).toFixed(digits);
    return fmt(value.last)+" "+unit+" (median "+fmt(value.median)+", p95 "+fmt(value.p95)+", n="+value.samples+")";
  };
  monitorText("healthThroughput",stat(h.throughput_kbps,1000,"Mbit/s",1));
  monitorText("healthLatency",stat(h.latency_ms,1,"ms",0));
  const decoder=["idle","buffering","playing","paused","error"].includes(h.decoder)?h.decoder:missing;
  monitorText("healthDecoder",decoder);
  const segments=count(h.segments_ok)&&count(h.segments_failed)&&(h.segments_ok||h.segments_failed);
  monitorText("healthSegments",segments?h.segments_ok+" served / "+h.segments_failed+" failed":missing);
  monitorText("healthRecoveries",count(h.recoveries)?String(h.recoveries):missing);
}
// #2076: app name and same-origin artwork for an EXTERNAL cast; the poster keeps its title card otherwise.
function renderExternalCast(s){
  const line=$("nowApp"),art=$("nowArt"),poster=$("livePoster"),ext=!!(s&&s.external_view);
  if(line){const text=ext?"From "+(s.external_app||"another app"):"";if(line.textContent!==text)line.textContent=text;line.hidden=!ext}
  if(!art)return;const src=ext?s.external_art:"";
  // Keep the already-rendered preview visible until the current image really
  // loads. Do not retry an unchanged broken URL on every room snapshot.
  const show=()=>{art.hidden=false;if(poster)poster.hidden=true};
  const fallback=()=>{art.hidden=true;if(poster)poster.hidden=false};
  if(src){
    if(art.getAttribute("src")!==src){
      fallback();art.alt="Artwork for "+s.title;
      art.onload=()=>{if(art.getAttribute("src")===src&&art.naturalWidth>0)show()};
      art.onerror=()=>{if(art.getAttribute("src")===src)fallback()};
      art.setAttribute("src",src);
    }
    if(art.complete&&art.naturalWidth>0)show();else fallback();
  }else{
    art.onload=art.onerror=null;art.hidden=true;art.removeAttribute("src");art.alt="";
    if(ext&&poster)poster.hidden=false;
  }
}
// Transport feels instant: the clock and Play/Pause flip locally at once; the next snapshot confirms or corrects it.
// A rejected control restores exactly what was on screen before it (clock anchor, toggle, state line).
let transportRollback=null;
function rollbackTransport(){
  playheadHold=null;  // #4000: a failed command never keeps its optimistic playhead
  const r=transportRollback;transportRollback=null;if(!r)return;
  stopPlayhead();playhead=r.playhead;paintedAt=-1;paintPlayhead();schedulePlayhead();
  renderPlaybackToggle(r.playhead.s.state);monitorText("state",r.label);
}
function optimisticTransport(action,value){
  transportRollback=null;
  if(!playhead)return;const s=playhead.s;
  if((action==="play_pause"||action==="stop"||action==="seek")&&(s.state==="PLAYING"||s.state==="PAUSED"))transportRollback={playhead,label:$("state").textContent};
  const hold=state=>{playheadHold={state,title:s.title,session:s.session_id,until:performance.now()+4000}};
  if(action==="play_pause"&&(s.state==="PLAYING"||s.state==="PAUSED")){
    const next={...s,state:s.state==="PLAYING"?"PAUSED":"PLAYING",position:projectPosition(s,playhead.age,performance.now()-playhead.at),snapshot_age_ms:0};
    hold(next.state);trackPlayhead(next,true);renderPlaybackToggle(next.state);monitorText("state",next.state==="PLAYING"?"Resuming…":"Pausing…");
  }else if(action==="seek"&&(s.state==="PLAYING"||s.state==="PAUSED")&&Number.isFinite(value)&&value>=0){
    // #4000: the playhead lands where the guest let go, at once, and keeps running from there.
    const d=Number(s.duration)||0;hold(s.state);trackPlayhead({...s,position:d>0?Math.min(value,d):value,snapshot_age_ms:0},true);
  }else if(action==="stop"&&(s.state==="PLAYING"||s.state==="PAUSED")){playheadHold=null;stopPlayhead();monitorText("state","Stopping…")}
}
function applyStatus(d){
  if(!matchingBuild(d))return false;
  if(!acceptRoomSnapshot(d))return true;
    const raw=d.state||{};
    if(!d.state||typeof d.state!=="object")return false;
    // The Live card reads the normalised view (EXTERNAL casts included); queue, room, mesh and screens read the raw snapshot.
    const s=liveView(raw);
    renderStreamHealth(s.stream_health);
    syncScrubPreview(s);
    window.scLivePoster&&window.scLivePoster.update(s,csrf,clientHeaders);
    renderExternalCast(s);
    window.scLocalPreview?.update(s,csrf);
    syncExternalAcquire(raw);
    // Queue and contribution progress are independent of pending transport commands.
    // Do not discard their SSE snapshots while a control is awaiting acknowledgement.
    renderSharedQueue(raw);renderRoomTransfers(raw);renderLibraryCopies(raw);renderLinkJobs(raw);
    // Mesh and room observations are read-only and must remain live during a
    // pending local playback command, just like the shared contribution queue.
    renderRoom(s.room);renderPeers(s.peers,s.peer_discovery_available);
    window.scRenderMeshRoom&&window.scRenderMeshRoom(raw);window.scRenderNetwork&&window.scRenderNetwork(raw);renderNetworkActivity(raw.network_activity);
    if(busy)return true;
    clearLiveSnapshotMarker();
    applyAccentPreset(s.accent);shortcutState=s;window.scSyncGetStarted&&window.scSyncGetStarted();renderExtraTransport(s);
    renderPlaybackToggle(s.state);
    $("subtitlesToggle").disabled=!s.can_toggle_subtitles;
    document.querySelectorAll("[data-subtitle-delay]").forEach(b=>b.disabled=!s.can_delay_subtitles);
    document.querySelectorAll("[data-action]").forEach(b=>{
      const action=b.dataset.action;
      const start=action==="play_pause"?upNextStart(s):null;
      const allowed=action==="stop"?s.can_stop:action==="play_pause"?(start?start.ok:s.can_play_pause):s.external_view?false:undefined;
      b.disabled=typeof allowed==="boolean"?!allowed:!!s.busy||!s.active;
    });
    {const al=$("activityLog"),a=Array.isArray(s.activity)?s.activity:[],sig=a.map(x=>x.seq+":"+x.text).join("|");if(al&&al.dataset.sig!==sig){al.dataset.sig=sig;const stick=al.scrollTop+al.clientHeight>=al.scrollHeight-4;al.replaceChildren(...a.map(x=>{const li=document.createElement("li");li.dataset.level=x.level;li.textContent=new Date(x.at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit",second:"2-digit"})+"  "+x.text;return li}));if(stick)al.scrollTop=al.scrollHeight}}
    {const rc=$("recoverCast"),o=s.cast_recovery;if(rc){const on=!!(o&&typeof o.token==="number"&&o.label);rc.hidden=!on;rc.disabled=!on;rc.dataset.token=on?String(o.token):"";const text=on?String(o.label):"";if(rc.textContent!==text)rc.textContent=text;rc.title=on&&o.reason?String(o.reason):""}}
    {const rb=$("recoveryBanner"),r=s.recovery;if(rb){const on=!!(r&&r.show);rb.hidden=!on;rb.dataset.level=on?r.level:"";rb.textContent=on?r.title+" — "+r.detail:""}}
    monitorText("state",playbackFeedback(s)||(!s.active&&s.preparing?"Preparing playback":s.state_label||"State unavailable"));
    const titleCopy=s.active?(s.title||"Media title unavailable"):s.preparing?"Preparing playback…":"Nothing playing";
    renderNowIdentity(s,titleCopy);
    {const h=$("idleHint");if(h)h.hidden=!!(s.active||s.preparing)||["OFFLINE","ERROR","UNKNOWN","EXTERNAL"].includes(String(s.state||"").toUpperCase());
      const start=upNextStart(s),text=start&&Array.isArray(s.queue)&&s.queue.length?start.why:"Nothing is playing yet. Choose something under Find something to play.";
      if(h&&h.textContent!==text)h.textContent=text}
    {const d=$("nowDetails"),parts=[];if(s.active&&typeof s.media_details==="string"&&s.media_details)parts.push(s.media_details);if(s.active&&typeof s.media_size==="string"&&s.media_size)parts.push(s.media_size);const t=parts.join(" · ");if(d){d.textContent=t;d.hidden=!t}}
    const receiverCopy=(s.receiver||"—")+(s.active&&mediaKindLabel(s.media_kind)?" · "+mediaKindLabel(s.media_kind):"");
    monitorText("receiver","Playing on: "+receiverCopy);
    monitorText("glanceWhere",s.receiver?receiverCopy:"No TV or speaker yet");
    // Optional lock-screen integration must not prevent core room controls.
    try{syncMediaSession(s)}catch(_){}monitorText("transferRoomState",(s.receiver||"No TV or speaker chosen")+" · "+(s.state_label||"State unavailable"));
    const duration=Number(s.duration)||0,position=projectPosition(s,Number(s.snapshot_age_ms)||0,0);
    const pr=$("progress"),seek=$("seek"),elapsed=$("elapsed"),durationText=$("duration");
    const max=duration||1,value=Math.min(position,duration||position);
    if(pr.max!==max)pr.max=max;
    if(s.active&&!(duration>0)&&s.state==="PLAYING"){if(pr.hasAttribute?.("value")!==false)pr.removeAttribute("value");}
    else if(pr.value!==value||pr.hasAttribute?.("value")===false)pr.value=value;
    if(!editingControls.has("seek")){
      if(Number(seek.max)!==max)seek.max=max;
      if(Number(seek.value)!==value)seek.value=value;
      if(seek.disabled!==(!s.can_seek||!duration))seek.disabled=!s.can_seek||!duration;
      const label=clock(position);if(elapsed.textContent!==label)elapsed.textContent=label;
    }
    monitorText("timelineStart",duration>0?"0:00":"—");
    const seekable=!!s.can_seek&&duration>0;
    seek.hidden=!seekable;pr.hidden=seekable;
    const seekHelp=$("seekHelp");seekHelp.hidden=seekable||!s.active;
    if(!seekHelp.hidden)monitorText("seekHelp",s.starting?"Seeking opens once the TV or speaker confirms playback.":duration>0?"Position is read-only for this playback session.":s.external_provenance==="mirroring"?"Cast elapsed time; video position is controlled in the source tab.":"Source duration unavailable; seeking is disabled.");
    const estimated=typeof s.length_label==="string"&&s.length_label.endsWith(" (estimated)");
    const length=duration>0?(estimated?s.length_label:clock(duration)):(typeof s.length_label==="string"&&s.length_label?s.length_label:(s.active?"length not reported":"—"));
    if(durationText.textContent!==length)durationText.textContent=length;
    {const why={receiver:"Duration reported by the receiver",provider:"Estimated from matched catalogue metadata",estimate:"Estimated duration",sender:"Duration reported by the paired source tab",live:"Live stream"}[s.external_provenance]||(s.duration_provisional?"Length read from the file; the host confirms it":"");if(durationText.title!==why)durationText.title=why}
    trackPlayhead(s);
    if(!editingControls.has("volume")){
      const volume=$("volume"),volumeText=$("volumeText"),value=s.volume||0,label=s.volume==null?"Volume unavailable":`${s.volume}%`;
      if(volume.disabled!==(s.volume==null))volume.disabled=s.volume==null;
      if(Number(volume.value)!==value)volume.value=value;
      if(volumeText.textContent!==label)volumeText.textContent=label;
    }
$("musicAutogain").checked=!!raw.music_autogain;
renderQueueDestination(raw);
window.scRenderScreens&&window.scRenderScreens(s);
if(statusFailures)showError("errorDash","");
statusFailures=0;lastRoomStatusAt=Date.now();noteRecovery({live:[s,position]});renderRecoveryStrip(true);
try{if(roomSnapshotEpoch)sessionStorage.setItem("sc_room_epoch",roomSnapshotEpoch)}catch(_){}
showJoinedRoom();
  return true;
}
let homePeopleKey=null;
function renderHomePeople(room){
  const host=$("homePeople");if(!host)return;
  const participants=Array.isArray(room?.participants)?room.participants:[];
  const signature=JSON.stringify([room?.me?.id,participants.map(person=>[person.id,person.name,person.color,person.online])]);
  if(signature===homePeopleKey)return;homePeopleKey=signature;
  if(!participants.length){const empty=document.createElement("span");empty.className="muted";empty.textContent="Just you so far.";host.replaceChildren(empty);return}
  host.replaceChildren(...participants.map(person=>{
    const chip=document.createElement("span");chip.className="person"+(person.online?"":" offline");
    const avatar=document.createElement("span");avatar.className="avatar";avatar.style.background=person.color;avatar.textContent=initials(person.name);
    const name=document.createElement("span");name.textContent=person.name+(room.me&&room.me.id===person.id?" (you)":"");
    chip.append(avatar,name);return chip;
  }));
}
// Recovery hint for the standalone offline page (#3932). Holds no room name, PIN,
// session or token; at most one write per 5 s, with one trailing write so a late change
// (e.g. "restarting" just before the service bounces) is not lost.
const scRecovery={version:null,build:null,direct_url:null,update:null,target_version:null,service:false,writtenAt:0,timer:0,live:null};
function writeRecovery(){scRecovery.timer=0;scRecovery.writtenAt=Date.now();
  try{localStorage.setItem("sc.recovery",JSON.stringify({v:1,at:scRecovery.writtenAt,version:scRecovery.version,build:scRecovery.build,
    direct_url:scRecovery.direct_url,update:scRecovery.update,target_version:scRecovery.target_version,service:!!scRecovery.service}))}catch(_){}
  if(scRecovery.live&&csrf)try{localStorage.setItem(LIVE_SNAPSHOT_KEY,JSON.stringify({...liveSnapshotOf(...scRecovery.live),at:scRecovery.writtenAt}))}catch(_){}}
// Instant first paint (#3980): the Live card's last visible fields, written with the
// recovery hint (same 5 s cadence) from the [view, position] applyStatus last noted. Never the room name, PIN, session, tokens or queue.
const LIVE_SNAPSHOT_KEY="sc.live",LIVE_SNAPSHOT_MAX_AGE_MS=86400000;
function liveSnapshotOf(s,position){
  const str=(v,n)=>typeof v==="string"?v.slice(0,n):"",num=v=>typeof v==="number"&&Number.isFinite(v)&&v>=0?v:0;
  return {v:1,state:str(s.state,24),state_label:str(s.state_label,80),title:str(s.title,300),receiver:str(s.receiver,120),
    media_kind:str(s.media_kind,12),media_details:str(s.media_details,160),media_size:str(s.media_size,40),
    external_view:!!s.external_view,external_app:str(s.external_app,60),length_label:str(s.length_label,40),
    cover_year:Number.isInteger(s.cover_year)&&s.cover_year>=1920&&s.cover_year<=2049?s.cover_year:null,
    external_provenance:str(s.external_provenance,16),
    active:!!s.active,preparing:!!s.preparing,can_seek:!!s.can_seek,position:num(position),duration:num(s.duration),
    volume:typeof s.volume==="number"&&s.volume>=0&&s.volume<=100?Math.round(s.volume):null}
}
// localStorage is client-controlled: validate every field and fall back to nothing.
function readLiveSnapshot(raw,now){
  let d;try{d=JSON.parse(raw)}catch(_){return null}
  if(!d||typeof d!=="object"||d.v!==1||typeof d.at!=="number"||!(now-d.at>=0&&now-d.at<LIVE_SNAPSHOT_MAX_AGE_MS))return null;
  const snap=liveSnapshotOf(d,d.position);snap.at=d.at;return snap;
}
function forgetLiveSnapshot(){scRecovery.live=null;try{localStorage.removeItem(LIVE_SNAPSHOT_KEY)}catch(_){}}
// Paint the Live card from the snapshot before the first status: same elements and the
// same hidden toggles as applyStatus (no reflow on reconcile), a frozen clock, transport
// disabled and a visible "last known" marker until the room answers.
function paintLiveSnapshot(s){
  const card=$("playback");if(!card)return false;
  card.classList.add("is-stale");card.dataset.stale="1";
  monitorText("state","Last known"+(s.state_label?" · "+s.state_label:"")+" · updating…");
  const titleCopy=s.active?(s.title||"Media title unavailable"):s.preparing?"Preparing playback…":"Nothing playing";
  renderNowIdentity(s,titleCopy);
    const app=$("nowApp");if(app){app.textContent=s.external_view?"From "+(s.external_app||"another app"):"";app.hidden=!s.external_view}
  const details=[s.active&&s.media_details,s.active&&s.media_size].filter(Boolean).join(" · "),nd=$("nowDetails");if(nd){nd.textContent=details;nd.hidden=!details}
  const h=$("idleHint");if(h)h.hidden=s.active||s.preparing||["OFFLINE","ERROR","UNKNOWN","EXTERNAL"].includes(s.state.toUpperCase());
  const receiverCopy=(s.receiver||"—")+(s.active&&mediaKindLabel(s.media_kind)?" · "+mediaKindLabel(s.media_kind):"");
  monitorText("receiver","Playing on: "+receiverCopy);monitorText("glanceWhere",s.receiver?receiverCopy:"No TV or speaker yet");
  const duration=s.duration,position=duration>0?Math.min(s.position,duration):s.position,max=duration||1;
  const pr=$("progress"),seek=$("seek"),seekable=s.can_seek&&duration>0;
  pr.max=max;pr.value=position;seek.max=max;seek.value=position;seek.disabled=true;seek.hidden=!seekable;pr.hidden=seekable;
  $("seekHelp").hidden=seekable||!s.active;
  monitorText("timelineStart",duration>0?"0:00":"—");
  $("elapsed").textContent=clock(position);
  $("duration").textContent=duration>0?(s.length_label.endsWith(" (estimated)")?s.length_label:clock(duration)):(s.length_label||(s.active?"length not reported":"—"));
  const volume=$("volume");volume.disabled=true;volume.value=s.volume||0;$("volumeText").textContent=s.volume==null?"Volume unavailable":s.volume+"%";
  renderPlaybackToggle(s.state);
  document.querySelectorAll("[data-action]").forEach(b=>b.disabled=true);
  window.scLivePoster&&window.scLivePoster.update({active:s.active,title:s.title,external:s.external_view},null,{});
  window.scLocalPreview?.reset();
  return true;
}
function clearLiveSnapshotMarker(){const card=$("playback");if(card&&card.dataset.stale){card.classList.remove("is-stale");delete card.dataset.stale}}
function noteRecovery(patch){
  try{if(patch&&"direct_url" in patch)patch={...patch,direct_url:patch.direct_url?recoveryUrl(patch.direct_url):null};
    if(patch)Object.assign(scRecovery,patch);
    const wait=scRecovery.writtenAt+5000-Date.now();
    if(wait<=0){clearTimeout(scRecovery.timer);writeRecovery()}else if(!scRecovery.timer)scRecovery.timer=setTimeout(writeRecovery,wait);
  }catch(_){}}
window.scNoteRecovery=noteRecovery;
function recoveryUrl(v){try{const u=new URL(String(v));return (u.protocol==="http:"||u.protocol==="https:")&&!u.username&&!u.password?u.origin+"/":null}catch(_){return null}}
function downFor(ms){const s=Math.max(0,Math.round(ms/1000));return s<60?s+" s":s<3600?Math.round(s/60)+" min":Math.round(s/3600)+" h"}
// One compact line on every pane while the room is unreachable; detail and the direct address sit in a disclosure.
function renderRecoveryStrip(live,why){
  const strip=$("recoveryStrip");if(!strip)return;
  if(live){cancelRecoveryNotice();if(!strip.hidden)strip.hidden=true;return}
  // The startup splash is hidden after joining. Reuse the same strip and
  // listeners outside the pane selector, immediately before the dashboard.
  // During initial connection/rejoin it belongs back inside the splash.
  const dashboard=$("dashboard"),boot=$("scBoot");
  if(dashboard&&!dashboard.hidden&&!window.scBootPending?.()){
    if(dashboard.parentNode&&strip.parentNode!==dashboard.parentNode)
      dashboard.parentNode.insertBefore(strip,dashboard);
  }else if(boot&&strip.parentNode!==boot)boot.appendChild(strip);
  const updating=scRecovery.update==="restarting",target=scRecovery.target_version;
  const head=why==="busy"?"Updates are busy":updating?"Restarting for an update"+(target?" to "+target:""):"Can't reach SmoothCast";
  setText($("recoveryLine"),head+(lastRoomStatusAt?" · last update "+downFor(Date.now()-lastRoomStatusAt)+" ago":"")+". Showing the room as it was.");
  setText($("recoveryDetail"),updating?"The SmoothCast computer is installing an update and will be back shortly; this page reconnects by itself.":
    why==="busy"?"The SmoothCast computer is busy; this page retries by itself.":
    "Check this device is on the same Wi-Fi as the SmoothCast computer and that the computer is awake. This page keeps retrying."+(scRecovery.version?" Last seen running "+scRecovery.version+".":""));
  const link=$("recoveryDirect"),direct=scRecovery.direct_url,show=!!direct&&direct!==location.origin+"/";
  if(link){link.hidden=!show;if(show&&link.getAttribute("href")!==direct)link.setAttribute("href",direct)}
  strip.hidden=false;
}
// A mesh control-plane handoff may miss a poll without losing the room.
// Coalesce its visible warning, not the safety fence or actual retry.
let recoveryNoticeTimer=null,recoveryNoticeEpoch=0,recoveryNoticeReason="",recoveryNoticeError="";
function cancelRecoveryNotice(){
  recoveryNoticeEpoch++;clearTimeout(recoveryNoticeTimer);recoveryNoticeTimer=null;
  recoveryNoticeReason=recoveryNoticeError="";
}
function reportRoomInterruption(why,message){
  recoveryNoticeReason=why;recoveryNoticeError=message;
  const strip=$("recoveryStrip"),dashboard=$("dashboard");
  const joined=!!lastRoomStatusAt&&dashboard&&!dashboard.hidden&&!window.scBootPending?.();
  const publish=()=>{
    renderRecoveryStrip(false,recoveryNoticeReason);
    showError("errorDash",recoveryNoticeError);
  };
  if(!joined||!strip||!strip.hidden){cancelRecoveryNotice();recoveryNoticeReason=why;recoveryNoticeError=message;publish();return}
  if(recoveryNoticeTimer!==null)return;
  const epoch=++recoveryNoticeEpoch,session=csrf;
  recoveryNoticeTimer=setTimeout(()=>{
    if(epoch!==recoveryNoticeEpoch)return;
    recoveryNoticeTimer=null;
    if(!csrf||csrf!==session||stalePage||dashboard.hidden||!statusFailures)return;
    publish();
  },6000);
}
$("recoveryRetry")?.addEventListener("click",()=>{void refresh()});
async function refresh(){
  clearTimeout(statusTimer);
  if(!csrf||stalePage||document.hidden||statusRequest)return;
  const controller=new AbortController();
  statusRequest=controller;
  const deadline=setTimeout(()=>controller.abort(),5000);
  try{
    const r=await fetch("/api/status",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
    const d=await r.json();
    if(controller.signal.aborted)return;
    if(r.status===401){
      if(reloadForChangedBuild(d))return;
      if(!rejoining){
        // Confirm the existing cookie against the session authority before
        // destroying a joined room, regardless of its PIN policy.
        const saved=rejoinName();
        roomEvents.stop();
        statusFailures=Math.min(statusFailures+1,4);
        setRoomLive(false,"");
        if($("dashboard").hidden)window.scBootShow?.();
        const recovered=await rejoinAfterRestart(saved);
        if(recovered===false)expireSession();
        else if(recovered===null)reportRoomInterruption("","Checking room access. Reconnecting automatically…");
      }
      return;
    }
    if(r.status===429){const seconds=retryAfterSeconds(r);rateDelayUntil=Date.now()+seconds*1000;throw Error("Room updates are busy. Retrying in "+seconds+" s…")}
    if(!r.ok)throw Error(d.error||"Connection lost");
    if(applyStatus(d)===false)return;
    roomEvents.start();
  }catch(err){
    if(!busy&&!document.hidden&&controller.signal.reason!=="superseded"){
      statusFailures=Math.min(statusFailures+1,4);
      const why=Date.now()<rateDelayUntil?"busy":"";
      setRoomLive(false,why);
      reportRoomInterruption(why,err.name==="AbortError"?"Room update timed out. Retrying…":(err instanceof TypeError||err.message==="Connection lost")?OFFLINE_COPY:err.message);
      // An already joined room retains its last snapshot and recovery controls.
      // Only initial entry, session recovery and build replacement own the splash.
      if($("dashboard").hidden)window.scBootShow?.();
      // A failed fallback poll is not evidence that the independent event
      // transport must be torn down. Its own watchdog owns reconnects.
      roomEvents.start();
    }
  }finally{
    clearTimeout(deadline);
    statusRequest=null;
    scheduleRefresh();
  }
}
function initials(name){return (name||"?").trim().split(/\s+/).slice(0,2).map(p=>p[0]).join("").toUpperCase()}
const activityLines=new Map();
let lastRoom=null,participantRenderKey=null;
function renderGlance(room){
  const set=(id,text)=>{const el=$(id);if(el&&el.textContent!==text)el.textContent=text};
  // Playback glance is committed with the authoritative playback snapshot below.
  const people=Array.isArray(room&&room.participants)?room.participants:[];
  const me=room&&room.me&&room.me.id;
  const names=people.filter(p=>p.online&&p.id!==me).map(p=>typeof p.name==="string"?p.name.trim():"").filter(Boolean);
  let who=names.length?"You, "+names.slice(0,2).join(", "):"Just you";
  if(names.length>2)who+=` +${names.length-2} more`;
  set("glanceWho",who);
}
function renderGlanceQueue(items,total){
  const link=$("glanceQueue");if(!link)return;
  const rows=Array.isArray(items)?items:[],first=rows[0];
  const title=first&&typeof first.title==="string"&&first.title.trim()?first.title.trim():"Media";
  const more=Math.max(0,(Number.isSafeInteger(total)?Math.max(total,rows.length):rows.length)-1);
  const text=rows.length?(title+(more?` · +${more} more`:"")):"Nothing waiting";
  const label=rows.length?`Up Next: ${title}${more?`, ${more} more waiting`:""}. Open queue`:"Up Next is empty. Open queue";
  if(link.textContent!==text)link.textContent=text;
  if(link.getAttribute("aria-label")!==label)link.setAttribute("aria-label",label);
}
__SC_MAGNET_SCRIPT__
let hostSettingsLoaded=false,hostSettingsLoading=false,hostSettingsRetryAt=0;
function renderHostSettings(values){
  for(const [key,value] of Object.entries(values||{})){
    const input=$("hostSetting-"+key);if(!input)continue;
    if(input.type==="checkbox")input.checked=value===true;
    else input.value=String(value);
    input.disabled=false;
    if(!input.dataset.bound){input.dataset.bound="1";input.addEventListener("change",()=>saveHostSetting(key,input))}
  }
}
async function loadHostSettings(){
  if(hostSettingsLoaded||hostSettingsLoading||!csrf||stalePage||Date.now()<hostSettingsRetryAt)return;
  hostSettingsLoading=true;
  try{
    const response=await fetch("/api/settings",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Host settings are unavailable");
    renderHostSettings(data.settings);
    const controls=$("hostSettingsControls"),status=$("hostSettingsStatus");
    if(controls)controls.hidden=false;
    if(status)status.textContent="Saved on this computer. Changes apply to its interface immediately.";
    const storage=$("hostStorageReadout"),path=$("hostStoragePath");
    if(storage&&path&&typeof data.settings.storage_folder==="string"){
      path.textContent=data.settings.storage_folder;storage.hidden=false;
    }
    hostSettingsLoaded=true;
  }catch(error){
    // The host must see why its settings are missing (#3148); controls stay disabled until a retry loads them.
    const controls=$("hostSettingsControls"),status=$("hostSettingsStatus"),host=lastRoom?.can_rename===true;
    if(controls)controls.hidden=!host;
    if(host&&status)status.textContent=(error.message||"Host settings are unavailable")+". Retrying shortly…";
    hostSettingsRetryAt=Date.now()+10000;
  }finally{hostSettingsLoading=false}
}
async function saveHostSetting(key,input){
  if(stalePage||!csrf)return;
  window.scMarkDraft?.(input);
  input.disabled=true;$("hostSettingsStatus").textContent="Saving host setting…";
  const value=input.type==="checkbox"?input.checked:input.value;
  try{
    const data=await post("/api/settings",{key,value});
    renderHostSettings(data.settings);
    if(data.settings&&Object.prototype.hasOwnProperty.call(data.settings,key))window.scDraftSaved?.(input);
    $("hostSettingsStatus").textContent="Saved on this computer. Changes apply to its interface immediately.";
  }catch(error){$("hostSettingsStatus").textContent=error.message||"Could not save this setting.";input.disabled=false}
}
// Settings sub-navigation, one section at a time, and filter (#3148). Only Settings selectors; every
// section stays in the document (hidden by class), so no control is ever removed.
(()=>{
  const nav=$("settingsJump"),box=$("settingsFilter"),status=$("settingsFilterStatus"),panel=$("advancedPanel");
  const pick=$("settingsGroupSelect");
  if(!nav||!box||!panel)return;
  const links=[...nav.querySelectorAll("a[data-settings-jump]")];
  const visible=el=>!!el&&!el.hidden&&!el.closest("[hidden]");
  const tag=(el,index)=>{
    if(!el)return;
    const list=(el.dataset.settingsGroup||"").split(" ").filter(Boolean);
    if(!list.includes(String(index)))list.push(String(index));
    el.dataset.settingsGroup=list.join(" ");
  };
  links.forEach((link,index)=>{
    for(const id of link.dataset.settingsJump.split(" ")){
      const el=$(id);if(!el)continue;
      const split=el.closest("#hostSettingsControls");
      if(split&&el!==split){tag(el,index);tag(split,index)}
      else tag(el.closest("#advancedPanel>*,.preference-catalog>*")||el,index);
    }
  });
  tag($("hostStorageReadout"),links.findIndex(l=>l.dataset.settingsJump.includes("hostFolders")));
  let current=0;
  const groupVisible=index=>links[index]&&[...panel.querySelectorAll("[data-settings-group]")]
    .some(el=>el.dataset.settingsGroup.split(" ").includes(String(index))&&visible(el));
  function show(index){
    if(!groupVisible(index))index=links.findIndex((_l,i)=>groupVisible(i));
    if(index<0)index=0;
    current=index;
    const searching=box.value.trim()!=="";
    for(const el of panel.querySelectorAll("[data-settings-group]")){
      el.classList.toggle("sc-pane-off",!searching&&!el.dataset.settingsGroup.split(" ").includes(String(index)));
    }
    links.forEach((link,i)=>{
      const hide=!groupVisible(i);
      // Write only a change: re-setting hidden="" is still a mutation record, which re-ran this
      // observer forever and froze the page before DOMContentLoaded.
      if(link.hidden!==hide)link.hidden=hide;
      if(i===index&&!searching)link.setAttribute("aria-current","true");else link.removeAttribute("aria-current");
    });
    if(pick){
      [...pick.options].forEach((option,i)=>{const hide=!groupVisible(i);if(option.hidden!==hide)option.hidden=hide});
      const want=links[index]?.dataset.settingsJump.split(" ")[0]||pick.value;
      if(pick.value!==want)pick.value=want;
    }
  }
  function applyFilter(){
    const needle=box.value.trim().toLowerCase(),rows=panel.querySelectorAll(".host-setting");
    let shown=0;
    for(const row of rows){
      const match=!needle||row.textContent.toLowerCase().includes(needle);
      row.classList.toggle("sc-filtered",!match);
      if(match&&visible(row))shown++;
    }
    for(const group of panel.querySelectorAll("#hostSettingsControls section,#hostMaintenance,#hostTransfer")){
      const own=group.querySelectorAll(".host-setting");
      group.classList.toggle("sc-filtered",!!needle&&own.length>0&&![...own].some(r=>!r.classList.contains("sc-filtered")));
    }
    status.textContent=needle?(shown?shown+(shown===1?" setting matches.":" settings match."):"No settings match."):"";
    show(current);
  }
  const openFor=id=>{
    const el=$(id);if(!el||!panel.contains(el))return;
    const owner=el.closest("[data-settings-group]");
    if(!owner)return;
    const index=Number(owner.dataset.settingsGroup.split(" ")[0]);
    if(!Number.isNaN(index))show(index);
  };
  for(const link of links)link.addEventListener("click",event=>{
    event.preventDefault();box.value="";applyFilter();
    show(links.indexOf(link));
    const heading=$("roomSettingsHeading");if(heading?.scrollIntoView)heading.scrollIntoView({block:"start"});
  });
  if(pick)pick.addEventListener("change",()=>{const chosen=pick.value;box.value="";applyFilter();openFor(chosen)});
  box.addEventListener("input",applyFilter);
  window.addEventListener("hashchange",()=>openFor(location.hash.slice(1)));
  if(typeof MutationObserver==="function")new MutationObserver(()=>show(current)).observe(panel,{subtree:true,attributes:true,attributeFilter:["hidden"]});
  show(0);
  if(location.hash)openFor(location.hash.slice(1));
})();
function renderRoomIdentity(room){
  const canRename=room?.can_rename===true;
  const hostControls=$("hostSettingsControls"),shareFolder=$("queueShareFolder");
  if(shareFolder)shareFolder.hidden=!canRename;
  if(!canRename&&hostControls)hostControls.hidden=true;
  if(canRename)void loadHostSettings();
  const magnetSettings=$("magnetSettingsPanel");
  if(magnetSettings){if(canRename)void loadMagnetSettings();else{magnetSettings.hidden=true;magnetSettingsLoaded=false}}
  const renameLink=$("roomRenameLink"),renameForm=$("roomNameForm"),renameInput=$("roomNameInput");
  if(renameLink)renameLink.hidden=!canRename;
  if(renameForm)renameForm.hidden=!canRename;
  if(typeof room?.name!=="string"||!room.name.trim())return;
  const name=room.name;
  const owner=typeof HOST_CLIENT!=="undefined"&&HOST_CLIENT;  // lifted-helper harnesses model guests
  const title=owner?"Open SmoothCast on this computer":name==="Your room"?"Join the house":"Join "+name;
  const heading=$("homeHeading");
  if(heading&&heading.textContent!==name)heading.textContent=name;
  const join=$("joinTitle");
  if(join&&join.textContent!==title)join.textContent=title;
  if(renameInput&&document.activeElement!==renameInput&&renameInput.value!==name)renameInput.value=name;
}
// Room panel (#708): cards keyed by participant id, patched in place on every
// status render (the existing poll/SSE path; no extra timer) so focus, scroll and
// selection survive. Only guest-safe fields are read: name, colour, online, host flag.
const roomCards=new Map(),ADDING_ACTIONS=new Set(["queue_add_key","queue_next","play_key"]),ACTIVE_SECONDS=60;
function roomHints(room){
  const hints=new Map(),now=Date.now()/1000;
  for(const event of Array.isArray(room?.activity)?room.activity:[]){
    const age=now-Number(event.at);
    if(!event.actor||!(age>=0&&age<=ACTIVE_SECONDS)||event.type==="left")continue;
    const adding=event.type==="action"&&ADDING_ACTIONS.has(event.data?.action);
    const previous=hints.get(event.actor);
    if(adding)hints.set(event.actor,"Adding to Up Next");
    else if(previous!=="Adding to Up Next")hints.set(event.actor,"Active just now");
  }
  return hints;
}
function setText(node,text){if(node.textContent!==text)node.textContent=text}
function makeRoomCard(){
  const card=document.createElement("li");card.className="room-card";
  const avatar=document.createElement("span");avatar.className="avatar";avatar.setAttribute("aria-hidden","true");
  const body=document.createElement("span");body.className="room-card-body";
  const name=document.createElement("span");name.className="room-card-name";
  const hint=document.createElement("span");hint.className="room-card-hint muted";
  body.append(name,hint);
  const role=document.createElement("span");role.className="room-role chip";
  const dot=document.createElement("span");dot.className="presence";
  // The spoken presence is the card's sibling, never inside the coloured dot: text in the
  // dot is measured against the dot's own fill (1.5:1 dark, 3.47:1 light; #3982).
  const state=document.createElement("span");state.className="sr-only";
  card.append(avatar,body,role,dot,state);
  card._p={avatar,name,hint,role,dot,state};
  return card;
}
function renderRoomPanel(room){
  const list=$("people");if(!list)return;
  const people=Array.isArray(room?.participants)?room.participants:[];
  const hints=roomHints(room),seen=new Set();
  people.forEach((person,index)=>{
    seen.add(person.id);
    let card=roomCards.get(person.id);
    if(!card){card=makeRoomCard();roomCards.set(person.id,card)}
    const f=card._p,me=!!(room.me&&room.me.id===person.id);
    setText(f.avatar,initials(person.name));
    if(f.avatar.style.background!==person.color)f.avatar.style.background=person.color;
    setText(f.name,person.name+(me?" (you)":""));
    const hint=person.online?(hints.get(person.id)||""):"Away";
    setText(f.hint,hint);f.hint.hidden=!hint;
    setText(f.role,person.host?"Host":"Guest");
    f.dot.className="presence "+(person.online?"online":"offline");
    setText(f.state,person.online?"Online":"Away");
    card.classList.toggle("offline",!person.online);
    if(list.children[index]!==card)list.insertBefore(card,list.children[index]||null);
  });
  for(const [id,card] of roomCards)if(!seen.has(id)){card.remove();roomCards.delete(id)}
  // Honest empty state: only when nobody else is listed.
  const empty=$("peopleEmpty");if(empty)empty.hidden=people.length>1;
  renderRoomRecent(room);
  setRoomLive(true);
}
const recentLines=new Map();
function renderRoomRecent(room){
  const list=$("roomRecent");if(!list)return;
  const events=(Array.isArray(room?.activity)?room.activity:[]).slice(-5).reverse();
  const keep=new Set(events.map(e=>e.seq));
  for(const [seq,line] of recentLines)if(!keep.has(seq)){line.remove();recentLines.delete(seq)}
  events.forEach((event,index)=>{
    let line=recentLines.get(event.seq);
    if(!line){line=document.createElement("li");const text=document.createElement("span"),time=document.createElement("time");line.append(text,time);setText(text,describe(event));recentLines.set(event.seq,line)}
    setText(line.lastChild,ago(event.at));
    if(list.children[index]!==line)list.insertBefore(line,list.children[index]||null);
  });
  const empty=$("roomRecentEmpty");if(empty)empty.hidden=events.length>0;
}
// Live/stale marker: a failed poll never blanks the roster; it says so honestly.
function setRoomLive(live,why){
  const label=$("roomLive"),panel=$("peoplePanel");if(!label||!panel)return;
  panel.classList.toggle("is-stale",!live);
  const text=live?"Live":(why==="busy"?"Updates are busy. Showing the room as it was":"Reconnecting. Showing the room as it was")+(lastRoomStatusAt?" at "+new Date(lastRoomStatusAt).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}):"");
  setText(label,text);
}
function renderRoom(room){lastRoom=room;renderRoomIdentity(room);renderGlance(room);if(window.updateTick)window.updateTick();renderHomePeople(room);renderRoomPanel(room);const activity=$("activity");if(room&&room.activity){const filter=$("activityFilter").value,events=[...room.activity].filter(e=>activityMatches(e,filter)).slice(-12);$("activityEmpty").hidden=events.length>0||!room.activity.length;const keep=new Set(events.map(e=>e.seq));for(const [seq,line] of activityLines)if(!keep.has(seq)){line.remove();activityLines.delete(seq)}for(const event of events){let line=activityLines.get(event.seq);if(!line){line=document.createElement("div");line.className="ev";const time=document.createElement("time"),text=document.createElement("span");text.textContent=describe(event);line.append(time,text);activityLines.set(event.seq,line)}const time=line.firstChild,label=ago(event.at);if(time.textContent!==label)time.textContent=label;if(time.dataset.at!==String(event.at)){time.dataset.at=String(event.at);time.title=new Date(event.at*1000).toLocaleString()}}[...events].reverse().forEach((event,index)=>{const line=activityLines.get(event.seq);if(activity.children[index]!==line)activity.insertBefore(line,activity.children[index]||null)})}}
$("activityFilter").addEventListener("change",()=>{if(lastRoom)renderRoom(lastRoom)});
let peerRenderKey=null;
function renderPeers(peers,available){
  const list=$("peers");
  const entries=available&&Array.isArray(peers)?peers:[];
  // Discovery snapshots often repeat during playback. Only fields rendered by
  // this list affect its DOM; heartbeat age and unrelated metadata do not.
  const signature=JSON.stringify([!!available,entries.map(peer=>[peer.id,peer.name,!!peer.compatible,peer.compatible?peer.url:null])]);
  if(signature===peerRenderKey)return;
  peerRenderKey=signature;
  const focused=document.activeElement;
  if(!entries.length){
    const message=available?"No other SmoothCast computers found on this network yet.":"Nearby-computer discovery is unavailable on this network. This room still works.";
    if(list.firstElementChild?.className==="empty"&&list.firstElementChild.textContent===message)return;
    const empty=document.createElement("li");
    empty.className="empty";
    empty.textContent=message;
    list.replaceChildren(empty);
    return;
  }
  const counts=new Map();
  for(const peer of entries){
    const key=peer.name.toLowerCase();
    counts.set(key,(counts.get(key)||0)+1);
  }
  const rows=new Map(Array.from(list.children,row=>[row.dataset.peerId,row]));
  const ordered=[];
  for(const peer of entries){
    const row=rows.get(peer.id)||document.createElement("li");
    rows.delete(peer.id);
    if(row.dataset.peerId!==peer.id)row.dataset.peerId=peer.id;
    const label=peer.name+(counts.get(peer.name.toLowerCase())>1?" · "+peer.id.slice(0,6):"");
    if(peer.compatible){
      let link=row.firstElementChild;
      if(!link){
        link=document.createElement("a");
        link.target="_blank";
        link.rel="noopener noreferrer";
        row.replaceChildren(link,document.createTextNode(" · video upload and Cast control after PIN"));
      }
      if(link.textContent!==label)link.textContent=label;
      if(link.getAttribute("href")!==peer.url)link.href=peer.url;
    }else{
      const message=label+" · incompatible version";
      if(row.textContent!==message)row.textContent=message;
    }
    ordered.push(row);
  }
  for(const row of rows.values())row.remove();
  ordered.forEach((row,index)=>{
    const current=list.children[index]||null;
    if(row!==current)list.insertBefore(row,current);
  });
  if(focused&&list.contains(focused)&&document.activeElement!==focused){
    focused.focus({preventScroll:true});
  }
}
function activityMatches(event,filter){const d=(event&&event.data)||{},type=event&&event.type;if(!filter||filter==="all")return true;if(filter==="problems")return type==="action"&&(d.outcome==="rejected"||d.outcome==="uncertain");const a=String(d.action||"");if(filter==="queue")return type==="voted"||(type==="action"&&a.startsWith("queue_"));if(filter==="playback")return type==="action"&&!a.startsWith("queue_");if(filter==="people")return ["joined","left","renamed","screen"].includes(type);return false}
function describe(event){const d=event.data||{},name=d.name||"Someone",q=d.title?" \u201c"+d.title+"\u201d":"";switch(event.type){case "joined":return name+(d.reconnected?" reconnected":" joined");case "left":return name+" left";case "renamed":return "You are now "+name;case "voted":return name+(d.voted===false?" removed a vote from":" voted for")+(q||" an item");case "action":{const a=d.action||"";const words={queue_play:"played"+q+" now",queue_remove:"removed"+q,queue_move:"moved"+q,queue_next:"queued"+q+" next",queue_add_key:"added"+q,play_key:"played"+q+" from search",queue_clear:"cleared Up Next",play_pause:"paused or resumed playback",stop:"stopped playback",seek:"changed the playback position",volume:"changed the volume",mute:"toggled mute",next:"skipped to the next item",previous:"went back to the previous item",music_autogain:"changed music normalisation"};const sentence=name+" "+(words[a]||"used "+(a||"a control").replaceAll("_"," "));const result={accepted:"request accepted; confirmation pending",rejected:"request refused",uncertain:"receiver confirmation unavailable",confirmed:"confirmed"}[d.outcome];return result?sentence+" \u00b7 "+result:sentence}case "screen":return name+" used a browser screen";default:return name+" updated the room"}}
function ago(at){const s=Math.max(0,Date.now()/1000-Number(at));if(!Number.isFinite(s))return "";if(s<45)return "just now";if(s<3600)return Math.max(1,Math.round(s/60))+" min ago";return new Date(at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})}
function showShortcutHelp(){
  const dialog=$("shortcutsHelp"),list=$("shortcutsList");
  if(!list.children.length)for(const entry of SHORTCUTS){
    const item=document.createElement("li"),description=document.createElement("span"),key=document.createElement("kbd");
    description.textContent=entry.description;
    key.textContent=entry.label==="space"?"Space":entry.label==="question"?"?":entry.label;
    item.append(description,key);
    list.append(item);
  }
  if(!dialog.open)dialog.showModal();
}
$("shortcutsClose").addEventListener("click",()=>$("shortcutsHelp").close());

function shortcutCommand(action,state,seek,volume){
  if(!state||state.busy||!state.active)return null;
  // Another app's cast: only what its receiver allows; never SmoothCast's queue skips.
  if(state.external_view&&(action==="next"||action==="previous"||action==="play_pause"&&!state.can_play_pause))return null;
  if(action==="seek_back"||action==="seek_forward"||action==="seek_back30"||action==="seek_forward30"){
    if(!state.can_seek||!Number.isFinite(state.duration)||state.duration<=0)return null;
    const delta=({seek_back:-10,seek_forward:10,seek_back30:-30,seek_forward30:30})[action];
    return {action:"seek",value:Math.max(0,Math.min(state.duration,seek+delta))};
  }
  if(action==="volume_up"||action==="volume_down"){
    if(state.volume==null||!Number.isFinite(volume))return null;
    return {action:"volume",value:Math.max(0,Math.min(100,volume+(action==="volume_up"?5:-5)))};
  }
  if(action==="mute"&&state.volume==null)return null;
  if(["play_pause","next","previous","mute"].includes(action))return {action};
  return null;
}

const extraTransportClient="transport-"+Date.now().toString(36)+"-"+Math.random().toString(36).slice(2);
let extraTransportSequence=0;
function extraTransportEnvelope(action,state,seek,volume){
  if(!["seek_back","seek_forward","seek_back30","seek_forward30","mute"].includes(action)||!state||
    typeof state.session_id!=="string"||!/^[a-f0-9]{32}$/.test(state.session_id)||
    !Number.isSafeInteger(state.revision)||state.revision<0)return null;
  if(action!=="mute"&&!Number.isFinite(seek))return null;
  const command=shortcutCommand(action,state,seek,volume);
  if(!command)return null;
  return {action:command.action,client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,
    payload:command.value===undefined?{}:{value:command.value}};
}
const extraTransportControls=[["seekBackThirty","seek_back30"],["seekBackTen","seek_back"],["seekForwardTen","seek_forward"],["seekForwardThirty","seek_forward30"],["toggleMute","mute"]];
(function addSkipThirtyButtons(){
  // Same group and fences as the 10 s buttons; created here so the room markup stays untouched.
  const back=$("seekBackTen"),forward=$("seekForwardTen");
  if(!back||!forward||$("seekBackThirty"))return;
  const make=(id,label,spoken)=>{
    const b=document.createElement("button");
    b.id=id;b.type="button";b.className="secondary";b.disabled=true;
    b.textContent=label;b.setAttribute("aria-label",spoken);return b;
  };
  back.before(make("seekBackThirty","\u221230 s","Seek back 30 seconds"));
  forward.after(make("seekForwardThirty","+30 s","Seek forward 30 seconds"));
})();
function renderExtraTransport(state){
  renderChapters(state);
  renderAudioTracks(state);
  renderSubtitleTracks(state);
  renderPicture(state);
  const valid=state&&typeof state.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  for(const [id,action] of extraTransportControls){
    const button=$(id),disabled=!valid||!shortcutCommand(action,state,0,0);
    if(button&&button.disabled!==disabled)button.disabled=disabled;
  }
}
function renderChapters(state){
  const row=$("chapterRow"),pick=$("chapterJump");if(!row||!pick)return;
  const list=state&&state.active&&state.can_seek&&Array.isArray(state.chapters)?state.chapters.filter(c=>c&&Number.isFinite(c.start)&&c.start>=0):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!list.length,disabled=hidden||!valid||!shortcutCommand("seek_forward",state,0,0);
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  // A focused select may retain the user's selection only for the same
  // session and the same actual chapter choices, not merely the same count.
  const sig=JSON.stringify([state?.session_id||"",list.map(c=>[c.start,c.title||"Chapter"])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    list.forEach((c,i)=>{const o=document.createElement("option");o.value=String(c.start);o.textContent=(i+1)+". "+(c.title||"Chapter")+" · "+clock(c.start);pick.append(o)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const pos=Number(state.position)||0;let at=0;list.forEach((c,i)=>{if(c.start<=pos+0.5)at=i});
  if(pick.selectedIndex!==at)pick.selectedIndex=at;
}
function renderAudioTracks(state){
  const row=$("audioTrackRow"),pick=$("audioTrackJump");if(!row||!pick)return;
  const tracks=state&&Array.isArray(state.audio_tracks)?state.audio_tracks.filter(t=>
    t&&typeof t.id==="string"&&/^t[0-9a-f]{12}$/.test(t.id)&&typeof t.label==="string"):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!tracks.length,disabled=hidden||!valid||!state.can_select_audio_track||state.busy;
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  const sig=JSON.stringify([state?.session_id||"",tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    const automatic=document.createElement("option");automatic.value="off";automatic.textContent="Auto (file default)";pick.append(automatic);
    tracks.forEach(track=>{const option=document.createElement("option");option.value=track.id;option.textContent=track.label+(track.available?"":` · ${track.reason||"Unavailable"}`);option.disabled=!track.available;pick.append(option)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const selected=typeof state.selected_audio_track==="string"?state.selected_audio_track:"off";
  const next=Array.from(pick.options).findIndex(option=>option.value===selected);
  if(next>=0&&pick.selectedIndex!==next)pick.selectedIndex=next;
}
function renderSubtitleTracks(state){
  const row=$("subtitleTrackRow"),pick=$("subtitleTrackJump");if(!row||!pick)return;
  const tracks=state&&Array.isArray(state.subtitle_tracks)?state.subtitle_tracks.filter(t=>
    t&&typeof t.id==="string"&&/^t[0-9a-f]{12}$/.test(t.id)&&typeof t.label==="string"):[];
  const valid=typeof state?.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const hidden=!tracks.length,disabled=hidden||!valid||!state.can_select_subtitle_track||state.busy;
  if(row.hidden!==hidden)row.hidden=hidden;
  if(pick.disabled!==disabled)pick.disabled=disabled;
  const sig=JSON.stringify([state?.session_id||"",tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    const automatic=document.createElement("option");automatic.value="off";automatic.textContent="Auto (file default)";pick.append(automatic);
    tracks.forEach(track=>{const option=document.createElement("option");option.value=track.id;option.textContent=track.label+(track.available?"":` · ${track.reason||"Unavailable"}`);option.disabled=!track.available;pick.append(option)});
  }
  if(hidden||(!changed&&pick===document.activeElement))return;
  const selected=typeof state.selected_subtitle_track==="string"?state.selected_subtitle_track:"off";
  const next=Array.from(pick.options).findIndex(option=>option.value===selected);
  if(next>=0&&pick.selectedIndex!==next)pick.selectedIndex=next;
}
function renderPicture(state){
  const open=$("pictureOpen"),dialog=$("pictureDialog");if(!open||!dialog)return;
  const bounds=state&&state.picture_bounds&&typeof state.picture_bounds==="object"?state.picture_bounds:{};
  const values=state&&state.picture&&typeof state.picture==="object"?state.picture:{};
  const can=Boolean(state&&state.can_adjust_picture);
  if(open.disabled===can)open.disabled=!can;
  dialog.querySelectorAll("input[data-picture-key]").forEach(input=>{
    const key=input.dataset.pictureKey,range=bounds[key];
    if(Array.isArray(range)&&range.length===2&&Number.isFinite(range[0])&&Number.isFinite(range[1])){
      input.min=String(range[0]);input.max=String(range[1]);
    }
    if(input.disabled===can)input.disabled=!can;
    const value=Number(values[key]);
    if(Number.isFinite(value)&&input.value!==String(value))input.value=String(value);
  });
}
$("chapterJump")?.addEventListener("change",()=>{
  const pick=$("chapterJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const start=Number(pick.value);if(!Number.isFinite(start)||start<0||!state.active||!state.can_seek||
    !Array.isArray(state.chapters)||!state.chapters.some(c=>c&&c.start===start))return;
  const signature=JSON.stringify([state.session_id,state.chapters.filter(c=>c&&Number.isFinite(c.start)&&c.start>=0).map(c=>[c.start,c.title||"Chapter"])]);
  if(pick.dataset.sig!==signature)return;
  void act("seek",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{value:start}});
});
$("audioTrackJump")?.addEventListener("change",()=>{
  const pick=$("audioTrackJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||!state.can_select_audio_track||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const value=pick.value;
  if(value!=="off"&&(!/^t[0-9a-f]{12}$/.test(value)))return;
  const tracks=Array.isArray(state.audio_tracks)?state.audio_tracks:[];
  if(value!=="off"&&!tracks.some(track=>track&&track.id===value&&track.available))return;
  const signature=JSON.stringify([state.session_id,tracks.filter(t=>t&&typeof t.id==="string"&&typeof t.label==="string").map(t=>[t.id,t.label,t.available,t.reason])]);
  if(pick.dataset.sig!==signature)return;
  void act("audio_track",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{track_id:value}});
});
$("subtitleTrackJump")?.addEventListener("change",()=>{
  const pick=$("subtitleTrackJump"),state=shortcutState;
  if(busy||stalePage||!csrf||!state||!pick||pick.disabled||!state.can_select_subtitle_track||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const value=pick.value;
  if(value!=="off"&&(!/^t[0-9a-f]{12}$/.test(value)))return;
  const tracks=Array.isArray(state.subtitle_tracks)?state.subtitle_tracks:[];
  if(value!=="off"&&!tracks.some(track=>track&&track.id===value&&track.available))return;
  const signature=JSON.stringify([state.session_id,tracks.filter(t=>t&&typeof t.id==="string"&&typeof t.label==="string").map(t=>[t.id,t.label,t.available,t.reason])]);
  if(pick.dataset.sig!==signature)return;
  void act("subtitle_track",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{track_id:value}});
});
$("pictureOpen")?.addEventListener("click",()=>$("pictureDialog").showModal());
$("pictureDialog")?.addEventListener("change",event=>{
  const input=event.target,state=shortcutState;
  if(!(input instanceof HTMLInputElement)||!input.dataset.pictureKey)return;
  if(busy||stalePage||!csrf||!state||!state.can_adjust_picture||
    typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
  const key=input.dataset.pictureKey,value=Number(input.value);
  const range=state.picture_bounds&&state.picture_bounds[key];
  if(!Array.isArray(range)||!Number.isFinite(value)||value<range[0]||value>range[1])return;
  void act("picture",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{key,value}});
});
for(const [id,action] of extraTransportControls){
  $(id)?.addEventListener("click",()=>{
    if(busy||stalePage||!csrf||editingControls.has("seek"))return;
    const command=extraTransportEnvelope(action,shortcutState,Number($("seek").value),Number($("volume").value));
    if(!command)return;
    const {action:transportAction,...envelope}=command;
    void act(transportAction,undefined,envelope);
  });
}
window.addEventListener("keydown",event=>{
  if(event.defaultPrevented||event.repeat||event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
  if(window.scLocalPreview?.active())return; // local preview must never trigger room shortcuts
  if(event.target instanceof Element&&event.target.closest("input,textarea,select,button,summary,video,audio,[contenteditable],[role=textbox],[role=slider]"))return;
  if($("shortcutsHelp").open)return;
  const key=event.key.length===1?event.key.toLowerCase():event.key;
  const shortcut=shortcutMap.get(key);
  if(!shortcut)return;
  event.preventDefault();
  if(shortcut.action==="help"){showShortcutHelp();return;}
  const command=shortcutCommand(shortcut.action,shortcutState,Number($("seek").value),Number($("volume").value));
  if(!command||stalePage||!csrf||busy){
    showError($("dashboard").hidden?"error":"errorDash","This shortcut is unavailable until the room and the TV or speaker are ready.");
    return;
  }
  if(["play_pause","next","previous"].includes(command.action)){
    const button=document.querySelector('[data-action="'+command.action+'"]');
    if(!button||button.disabled){
      showError("errorDash","This control is not available right now.");
      return;
    }
  }
  act(command.action,command.value);
});

$("subtitlesOpen").addEventListener("click",()=>$("subtitlesDialog").showModal());
let subtitlePending=false;
async function changeSubtitles(action,payload){
  const state=shortcutState;
  const feedback=$("subtitleFeedback");
  if(subtitlePending||!state||!csrf||stalePage)return;
  subtitlePending=true;
  try{
    const response=await post("/api/action",{
      action,payload,client_id:extraTransportClient,
      command_id:"subtitle-"+(++extraTransportSequence),
      expected_session_id:state.session_id,expected_revision:state.revision
    });
    feedback.textContent=response.message||"Subtitle command accepted.";
  }catch(err){feedback.textContent=err.message;}
  finally{subtitlePending=false;}
}
$("subtitlesToggle").addEventListener("click",()=>changeSubtitles("subtitle_toggle",{}));
document.querySelectorAll("[data-subtitle-delay]").forEach(button=>{
  button.addEventListener("click",()=>changeSubtitles("subtitle_delay",{value:Number(button.dataset.subtitleDelay)}));
});

async function act(action,value,extra={}){
  if(!csrf||stalePage){showError("errorDash","Reconnect to control this room");return}
  // #317: while room updates are failing, discard the control; never replay it after recovery.
  if(statusFailures>0&&Date.now()>=rateDelayUntil){showError("errorDash","Reconnecting to SmoothCast; that control was not sent. Try again once it is back.");return}
  // Queue edits are revision-fenced on the server, independently of transport.
  const queueEdit=["queue_remove","queue_move","queue_next","queue_clear"].includes(action);
  if(queueEdit&&extra.queue_revision===undefined){
    extra={...extra,queue_revision:queueRevision};
  }
  if(busy&&!queueEdit){
    // Stop supersedes waiting playback changes, not unrelated queue edits.
    if(action==="stop")for(const [key,pending] of pendingControls){
      if(["queue_play","play_pause","seek","next","previous"].includes(pending.action))pendingControls.delete(key);
    }
    const key=action+":"+(extra.id||"");
    if(action!=="stop"&&!pendingControls.has(key)&&pendingControls.size>=16){
      showError("errorDash","Too many controls are waiting; try again shortly");
      return;
    }
    pendingControls.delete(key);
    pendingControls.set(key,{action,value,extra});
    showError("errorDash","Control waiting; your latest change will be sent");
    return;
  }
  if(Date.now()<rateDelayUntil){
    showError("errorDash","Too many controls at once. "+waitCopy(Math.max(1,Math.ceil((rateDelayUntil-Date.now())/1000))));
    return;
  }
  // Only a control that is really being sent flips the card early.
  if(!busy&&(action==="play_pause"||action==="stop"))optimisticTransport(action);
  if(!busy&&action==="seek")optimisticTransport(action,value);
  if(!queueEdit)busy=true;
  showError("errorDash",action==="stop"?"Requesting Stop…":action==="queue_play"?"Requesting playback…":"Sending command…");
  if(!queueEdit)statusRequest?.abort("superseded");
  try{
    const body={action,...extra};
    if(queueEdit){
      body.queue_revision=extra.queue_revision;
      body.queue_command_id="q"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36);
    }
    if(value!==undefined)body.value=value;
    const result=await post("/api/action",body);
    if(!queueEdit)transportRollback=null;
    showError("errorDash",result.message||"Command accepted");
    if(action.startsWith("queue_"))$("queueFeedback").textContent=result.message||"Queue change accepted; updating the list…";
    if(["queue_move","queue_next"].includes(action)&&pendingQueueAnnouncement&&
       pendingQueueAnnouncement.id===String(extra.id||"")){
      pendingQueueAnnouncement.accepted=true;
      announceQueueMove();
      if(pendingQueueAnnouncement)
        $("queueFeedback").textContent="Move accepted; waiting for the updated Up Next order.";
    }
  }catch(err){
    if(!queueEdit)rollbackTransport();
    showError("errorDash",err.message);
    if(action.startsWith("queue_"))$("queueFeedback").textContent="Queue action was not applied: "+err.message;
    if(["queue_move","queue_next"].includes(action)&&pendingQueueAnnouncement&&
       pendingQueueAnnouncement.id===String(extra.id||""))pendingQueueAnnouncement=null;
  }
  finally{
    if(queueEdit){
      void refresh();
    }else{
      busy=false;
    if(pendingControls.size&&csrf&&!stalePage){
      const first=pendingControls.has("stop:")?"stop:":pendingControls.keys().next().value;
      const next=pendingControls.get(first);
      pendingControls.delete(first);
      if(next)void act(next.action,next.value,next.extra);
    }else refresh();
    }
  }
}
function confirmClearQueue(){
  const count=queueState.length;
  if(!count)return false;
  return window.confirm(`Clear ${count} waiting item${count===1?"":"s"} from Up Next for everyone? This does not stop what is currently playing.`);
}
$("clearQueue").addEventListener("click",()=>{
  if(confirmClearQueue())void act("queue_clear");
});
document.querySelectorAll("[data-action]").forEach(b=>b.addEventListener("click",()=>{
  const start=b.dataset.action==="play_pause"?upNextStart(typeof shortcutState==="undefined"?null:shortcutState):null;
  if(start&&start.ok)return act("queue_play",undefined,{id:start.id});
  return act(b.dataset.action);
}));
for(const id of ["seek","volume"]){
  const control=$(id);
  control.addEventListener("pointerdown",()=>editingControls.add(id));
  control.addEventListener("input",()=>editingControls.add(id));
  control.addEventListener("pointercancel",()=>editingControls.delete(id));
  control.addEventListener("blur",()=>editingControls.delete(id));
}
// Preview source-film time while dragging, without ever issuing a seek.
// A cancelled pointer gesture must not submit a delayed change event.
let seekCanceled=false;
// Lazy stills: one browser request in flight, latest position wins.
let previewToken=null,previewWanted=null,previewTimer=null,previewSettle=null,previewFlight=null,previewLastAt=0;
const previewPanel=$("scrubPreview"),previewCanvas=$("scrubFrame");
function previewVisible(){const dash=$("dashboard");return !!(previewToken&&csrf&&!stalePage&&!document.hidden&&previewPanel.open&&!previewPanel.hidden&&(!dash?.dataset.roomBlade||dash.dataset.roomBlade==="homePanel"))}
function clearScrubPreview(){
  clearTimeout(previewTimer);clearTimeout(previewSettle);
  previewTimer=null;previewSettle=null;previewWanted=null;
  if(previewFlight)previewFlight.abort();
  previewCanvas.hidden=true;
  previewCanvas.getContext("2d")?.clearRect(0,0,previewCanvas.width,previewCanvas.height);
}
function syncScrubPreview(s){
  const next=s.can_preview&&typeof s.preview_id==="string"?s.preview_id:null;
  if(next===previewToken)return;
  clearScrubPreview();previewToken=next;previewPanel.hidden=!next;
  monitorText("scrubPreviewStatus","Move the playback position to preview a frame.");
  if(!next)previewPanel.open=false;
  else if(previewPanel.open&&typeof s.position==="number")queueScrubPreview(s.position);
}
function scheduleScrubPreview(){
  if(!previewWanted||!previewVisible()||previewFlight||previewTimer!==null)return;
  previewTimer=setTimeout(()=>{previewTimer=null;void fetchScrubPreview()},Math.max(0,400-(performance.now()-previewLastAt)));
}
function queueScrubPreview(position,exact=false){
  if(!previewVisible()||!Number.isFinite(position)||position<0)return;
  previewWanted={position,exact,tries:0};scheduleScrubPreview();
}
function scrubAt(position){
  if(!previewToken||!Number.isFinite(position)||position<0)return;
  if(!previewPanel.open)return; // the live pane window shows scrub stills; this extra panel only follows when the user opened it
  queueScrubPreview(position,false);
  clearTimeout(previewSettle);
  previewSettle=setTimeout(()=>queueScrubPreview(position,true),300);
}
async function fetchScrubPreview(){
  if(!previewVisible()||!previewWanted||previewFlight)return;
  const wanted=previewWanted,token=previewToken,session=csrf,controller=new AbortController();
  previewFlight=controller;previewLastAt=performance.now();
  const deadline=setTimeout(()=>controller.abort(),5000);
  const current=()=>token===previewToken&&session===csrf&&previewVisible()&&!controller.signal.aborted;
  try{
    const r=await fetch("/api/preview",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":session,...clientHeaders},body:JSON.stringify({preview_id:token,position:wanted.position,exact:wanted.exact}),signal:controller.signal});
    if(!current())return;
    if(r.status===202||r.status===429){
      if(previewWanted===wanted&&++wanted.tries>=12){previewWanted=null;monitorText("scrubPreviewStatus","Frame unavailable. Move the playhead to retry.");}
      else if(previewCanvas.hidden)monitorText("scrubPreviewStatus","Preparing frame…");
      return;
    }
    if(!r.ok||r.headers.get("Content-Type")!=="image/jpeg"){
      if(previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable for this position.");}
      return;
    }
    const rawStamp=r.headers.get("X-Preview-Position"),stamp=Number(rawStamp),blob=await r.blob();
    if(!current())return;
    if(rawStamp===null||!Number.isFinite(stamp)||blob.size>262144||typeof createImageBitmap!=="function"){
      if(previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable in this browser.");}
      return;
    }
    const bitmap=await createImageBitmap(blob);
    try{
      const latest=previewWanted;
      if(!current()||!latest||Math.abs(stamp-latest.position)>6){if(latest===wanted&&++wanted.tries>=12)previewWanted=null;return;}
      previewCanvas.width=Math.min(320,bitmap.width);
      previewCanvas.height=Math.max(1,Math.round(bitmap.height*previewCanvas.width/bitmap.width));
      previewCanvas.getContext("2d").drawImage(bitmap,0,0,previewCanvas.width,previewCanvas.height);
      previewCanvas.hidden=false;
      previewCanvas.setAttribute("aria-label","Video frame at "+clock(stamp));
      monitorText("scrubPreviewStatus","Frame at "+clock(stamp));
      if(previewWanted===wanted){
        if(!wanted.exact||Math.abs(stamp-wanted.position)<=0.05)previewWanted=null;
        else if(++wanted.tries>=12)previewWanted=null;
      }
    }finally{bitmap.close()}
  }catch(_){
    if(current()&&previewWanted===wanted){previewWanted=null;monitorText("scrubPreviewStatus","Preview unavailable. Move the playhead to retry.");}
  }finally{
    clearTimeout(deadline);
    if(previewFlight===controller)previewFlight=null;
    if(previewWanted===wanted&&controller.signal.aborted)previewWanted=null;
    scheduleScrubPreview();
  }
}
previewPanel.addEventListener("toggle",()=>{
  if(!previewPanel.open){clearScrubPreview();return}
  if(!editingControls.has("seek")&&playhead&&typeof playhead.s.position==="number")queueScrubPreview(projectPosition(playhead.s,playhead.age,performance.now()-playhead.at));
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)clearScrubPreview()});
function cancelSeekPreview(){
  seekCanceled=true;
  editingControls.delete("seek");
  const pos=playhead
    ?projectPosition(playhead.s,playhead.age,performance.now()-playhead.at)
    :Math.max(0,Number($("progress").value)||0);
  const seek=$("seek");seek.value=pos;
  seek.style?.setProperty("--sc-seek-fill",Math.min(100,Math.max(0,pos/(Number(seek.max)||1)*100))+"%");
  $("elapsed").textContent=clock(pos);
}
function commitSeekPreview(){
  const value=Number($("seek").value);
  editingControls.delete("seek");
  if(seekCanceled){cancelSeekPreview();seekCanceled=false;return}
  if(!Number.isFinite(value)||value<0)return;
  $("elapsed").textContent=clock(value);
  void act("seek",value); // zero is valid; exactly one mutation on commit
}
$("seek").addEventListener("pointerdown",()=>{seekCanceled=false});
$("seek").addEventListener("input",()=>{
  if(!seekCanceled){const seek=$("seek"),value=Number(seek.value);
    $("elapsed").textContent=clock(value);
    seek.style?.setProperty("--sc-seek-fill",Math.min(100,Math.max(0,value/(Number(seek.max)||1)*100))+"%")}
  if(!seekCanceled)scrubAt(Number($("seek").value));
  if(!seekCanceled&&window.scLivePoster)window.scLivePoster.scrub(Number($("seek").value));
});
$("seek").addEventListener("pointercancel",cancelSeekPreview);
$("seek").addEventListener("keydown",event=>{
  if(event.key==="Escape"){event.preventDefault();cancelSeekPreview()}
});
$("seek").addEventListener("change",commitSeekPreview);
let volumeTimer=null,lastVolumeSent=0,volumePending=null;
function flushVolume(){
  volumeTimer=null;
  if(volumePending===null)return;
  const value=volumePending;
  volumePending=null;
  lastVolumeSent=Date.now();
  void act("volume",value);
}
function queueVolume(value){
  volumePending=value;
  if(volumeTimer===null){
    volumeTimer=setTimeout(flushVolume,Math.max(0,150-(Date.now()-lastVolumeSent)));
  }
}
$("volume").addEventListener("input",()=>{
  const value=Number($("volume").value);
  $("volumeText").textContent=value+"%";
  queueVolume(value);
});
$("volume").addEventListener("change",()=>{
  editingControls.delete("volume");
  queueVolume(Number($("volume").value));
});
let profileEdit=null;
function resetProfileEdit(){
  profileEdit=null;
  $("saveDisplayName").disabled=false;
  $("profileStatus").textContent="";
}
function resetRoomNameEdit(){
  roomRenameEdit=null;
  const button=$("saveRoomName"),feedback=$("roomNameStatus"),link=$("roomRenameLink"),form=$("roomNameForm");
  if(button)button.disabled=false;
  if(feedback)feedback.textContent="";
  if(link)link.hidden=true;
  if(form)form.hidden=true;
}
async function saveProfileName(event){
  event.preventDefault();
  if(!csrf||stalePage||profileEdit?.session===csrf)return;
  const input=$("displayName"),button=$("saveDisplayName"),feedback=$("profileStatus");
  const submitted=input.value,request={session:csrf};
  profileEdit=request;button.disabled=true;feedback.textContent="Updating name…";
  const current=()=>profileEdit===request&&csrf===request.session&&!stalePage;
  try{
    const data=await post("/api/profile",{name:submitted});
    if(!current())return;
    const confirmed=data.participant?.name;
    if(typeof confirmed!=="string"||!confirmed.trim())throw Error("Host did not confirm the name");
    // Preserve edits made while this request was in flight.
    if(input.value===submitted)input.value=confirmed;
    showJoinedName(confirmed);
    try{localStorage.setItem("sc_name",confirmed)}catch(_){}
    feedback.textContent="Display name updated.";
    refresh();
  }catch(error){if(current())feedback.textContent=error.message||"Could not update name. Try again."}
  finally{if(profileEdit===request){profileEdit=null;button.disabled=false}}
}
$("nameForm").addEventListener("submit",saveProfileName);
let roomRenameEdit=null;
async function saveRoomName(event){
  event.preventDefault();
  if(!csrf||stalePage||roomRenameEdit?.session===csrf)return;
  const input=$("roomNameInput"),button=$("saveRoomName"),feedback=$("roomNameStatus");
  const submitted=input.value.trim(),request={session:csrf};
  if(!submitted){feedback.textContent="Enter a room name.";input.focus();return}
  roomRenameEdit=request;button.disabled=true;feedback.textContent="Saving room name…";
  const current=()=>roomRenameEdit===request&&csrf===request.session&&!stalePage;
  try{
    const data=await post("/api/room/rename",{name:submitted});
    if(!current())return;
    if(data.room?.can_rename!==true||typeof data.room.name!=="string")throw Error("The host did not confirm the room name.");
    if(input.value.trim()===submitted)input.value=data.room.name;
    renderRoomIdentity(data.room);
    feedback.textContent="Room name updated for everyone in this room.";
    refresh();
  }catch(error){if(current())feedback.textContent=error.message||"Could not rename this room. Try again."}
  finally{if(roomRenameEdit===request){roomRenameEdit=null;button.disabled=false}}
}
$("roomNameForm").addEventListener("submit",saveRoomName);
$("recoverCast").addEventListener("click",()=>{const token=Number($("recoverCast").dataset.token);if(Number.isInteger(token)&&token>0)act("recover",undefined,{token})});
$("musicAutogain").addEventListener("change",()=>act("music_autogain",$("musicAutogain").checked));
// A bounded, in-page diagnostic trail. Never log cookies, CSRF, upload IDs
// or paths. Host ACKs and browser send progress are deliberately separate.
let transferEvents=[];
function monitorText(id,value){const node=$(id),text=String(value);if(node&&node.textContent!==text)node.textContent=text;}
function transferEvent(message){
  const stamp=new Date().toLocaleTimeString();
  transferEvents.push(stamp+"  "+message);
  if(transferEvents.length>24)transferEvents.shift();
  monitorText("transferEvents",transferEvents.slice().reverse().join("\n"));
}
function resetTransferMonitor(){
  transferEvents=[];
  monitorText("transferFileName","No active file");
  monitorText("transferOperation","Idle");
  monitorText("transferElapsed","—");
  monitorText("transferInFlight","—");
  monitorText("transferResponse","—");
  monitorText("transferDelivery","Not submitted");
  monitorText("transferAck","—");
  monitorText("transferRoomState","Awaiting room status");
  monitorText("transferEvents","Choose a file to begin. Events appear here as they happen.");
}
function transferOperationName(method,path){
  if(method==="PUT")return "Sending chunk / waiting for disk";
  if(method==="GET")return "Checking saved host offset";
  if(method==="DELETE")return "Cancelling upload";
  return path.endsWith("/complete")?"Finalising media and submitting action":"Reserving host storage";
}
function uploadTransport(path,options){
  // XHR exposes sender-side progress. Keep Fetch for headless/older clients.
  if(options.method!=="PUT"||typeof XMLHttpRequest==="undefined")return fetch(path,options);
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();
    xhr.open(options.method,path,true);
    for(const [name,value] of Object.entries(options.headers))xhr.setRequestHeader(name,value);
    const abort=()=>xhr.abort();
    const finish=(callback,value)=>{
      options.signal.removeEventListener("abort",abort);
      callback(value);
    };
    let lastProgressPaint=-Infinity;
    xhr.upload.onprogress=event=>{
      const total=event.lengthComputable?event.total:options.body.size;
      const done=event.lengthComputable&&event.loaded===event.total;
      const now=performance.now();
      // Sender progress is diagnostic only; bound DOM writes to 10 Hz
      // without slowing network transfer or suppressing the last event.
      if(!done&&now-lastProgressPaint<100)return;
      lastProgressPaint=now;
      monitorText("transferInFlight",fileUnits(event.loaded)+" of "+fileUnits(total)+" (not yet confirmed)");
      if(done)monitorText("transferOperation","Chunk sent — waiting for host storage");
    };
    xhr.onload=()=>finish(resolve,{
      status:xhr.status,ok:xhr.status>=200&&xhr.status<300,
      headers:{get:name=>xhr.getResponseHeader(name)},
      json:async()=>JSON.parse(xhr.responseText),
    });
    xhr.onerror=()=>finish(reject,Error("Connection to SmoothCast interrupted"));
    xhr.onabort=()=>finish(reject,Error("Upload request interrupted"));
    if(options.signal.aborted){reject(Error("Upload request interrupted"));return;}
    options.signal.addEventListener("abort",abort,{once:true});
    xhr.send(options.body);
  });
}
// The route planner supplies an owner-bound source ID only after consent.
// Retain the selected File object for the entire generation; never read from
// the live picker again, and never treat a different file as a reconnect.
async function runBrowserRangeSource(file,sourceId,signal,onBytes=()=>{}){
  const token=/^[A-Za-z0-9_-]{32}$/;
  if(!file||!Number.isSafeInteger(file.size)||file.size<=0||
     typeof file.slice!=="function"||!token.test(sourceId)||!signal)
    throw Error("Invalid browser media source");
  const session=csrf,base="/api/browser-source/"+sourceId;
  if(!session||stalePage)throw Error("Room access expired");
  const current=()=>!signal.aborted&&!stalePage&&csrf===session;
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function request(path,method,body){
    if(!current())throw Error("Browser source cancelled");
    const controller=new AbortController();
    const abort=()=>controller.abort();
    signal.addEventListener("abort",abort,{once:true});
    const timer=setTimeout(abort,5000);
    try{
      return await fetch(path,{method,body,credentials:"same-origin",cache:"no-store",
        headers:{"X-CSRF-Token":session,...clientHeaders,
          ...(method==="PUT"?{"Content-Type":"application/octet-stream"}:{})},
        signal:controller.signal});
    }finally{
      clearTimeout(timer);
      signal.removeEventListener("abort",abort);
    }
  }
  let failures=0;
  while(current()){
    try{
      const response=await request(base+"/poll","GET");
      if([401,403,404].includes(response.status))return "source-ended";
      if(response.status===429){const s=retryAfterSeconds(response);showError("uploadStatus","The SmoothCast computer is busy. Retrying in "+s+" s…");await sleep(s*1000);continue}
      if(!response.ok)throw Error("Range poll failed");
      const receipt=await response.json();
      if(!current())break;
      if(!receipt||receipt.ok!==true)throw Error("Invalid range poll receipt");
      const range=receipt.request;
      if(range===null){failures=0;await sleep(125);continue}
      const {id,offset,length}=range||{};
      if(typeof id!=="string"||!token.test(id)||
         !Number.isSafeInteger(offset)||offset<0||
         !Number.isSafeInteger(length)||length<1||length>262144||
         offset>file.size-length)
        throw new TypeError("Invalid decoder byte range");
      const bytes=file.slice(offset,offset+length);
      if(bytes.size!==length)throw new TypeError("Selected file changed");
      const reply=await request(base+"/"+id,"PUT",bytes);
      if(!current())break;
      if([401,403,404].includes(reply.status))return "source-ended";
      if(reply.status===429){const s=retryAfterSeconds(reply);showError("uploadStatus","The SmoothCast computer is busy. Retrying in "+s+" s…");await sleep(s*1000);continue}
      if(reply.status===409){failures=0;continue} // Expired or already answered.
      if(!reply.ok)throw Error("Range reply failed");
      const acknowledged=await reply.json();
      if(!current())break;
      if(!acknowledged||acknowledged.ok!==true)throw Error("Invalid range reply receipt");
      failures=0;
      onBytes(length);
    }catch(error){
      if(!current())break;
      if(error instanceof TypeError||++failures>=5)throw error;
      await sleep(Math.min(1000,125*2**failures));
    }
  }
  return "cancelled";
}
async function uploadRequest(method,path,body,headers={}){
  if(stalePage)throw Error(STALE_PAGE_COPY);
  if(!csrf)throw Object.assign(Error("Room access expired"),{status:401});
  const controller=new AbortController();activeUploadController=controller;
  let timedOut=false;
  const deadline=setTimeout(()=>{timedOut=true;controller.abort();},60000);
  const operation=transferOperationName(method,path),started=Date.now();
  monitorText("transferOperation",operation);
  monitorText("transferInFlight",method==="PUT"?"Sending…":"—");
  monitorText("transferElapsed","0 sec");
  if(method!=="PUT")transferEvent(operation);
  const tick=setInterval(()=>monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec"),500);
  try{
    const response=await uploadTransport(path,{method,credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf,...clientHeaders,...headers},body,signal:controller.signal});
    monitorText("transferResponse","HTTP "+response.status);
    let data;
    try{data=await response.json()}catch(_){
      throw Object.assign(Error("The SmoothCast computer sent an unreadable reply."),{status:response.status, retryAfter:1});
    }
    if(data?.code==="client_reload_required")showUpdateNotice();
    if(!response.ok||!data||data.ok===false)throw Object.assign(Error(response.status===429?"Upload requests are busy. Retrying in "+retryAfterSeconds(response)+" s…":data?.error||"Upload request failed"),{status:response.status,code:data?.code,retryAfter:retryAfterSeconds(response)});
    const validReceipt=validUploadProgress(data.received,data.size);
    if(method==="PUT"&&!validReceipt)
      throw Error("The SmoothCast computer sent an unexpected reply. Resume to check where the upload got to.");
    if(validReceipt)monitorText("transferAck",fileUnits(data.received));
    if(method==="PUT")monitorText("transferInFlight","Chunk acknowledged by host");
    else transferEvent(operation+" · HTTP "+response.status);
    monitorText("transferOperation","Host response received");
    return data;
  }catch(error){
    if(timedOut)error=Object.assign(Error("The SmoothCast computer did not respond within 60 seconds"),{status:408});
    const message=error?.message||"Unknown upload failure";
    monitorText("transferOperation","Request interrupted");
    monitorText("transferResponse",(error?.status?"HTTP "+error.status+": ":"")+message);
    transferEvent(operation+" · "+(error?.status?"HTTP "+error.status+" · ":"")+message);
    throw error;
  }finally{
    clearTimeout(deadline);clearInterval(tick);
    monitorText("transferElapsed",Math.floor((Date.now()-started)/1000)+" sec");
    if(activeUploadController===controller)activeUploadController=null;
  }
}
async function sendChunk(path,file,offset,end){
  const body=file.slice(offset,end),headers={"Content-Type":"application/octet-stream","Content-Range":`bytes ${offset}-${end-1}/${file.size}`};
  for(let attempt=0;;attempt++){
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("PUT",path,body,headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="upload.disk_full"||(error.status&&error.status<500&&![408,409,429].includes(error.status)))throw error;
      if(attempt===4||cancelUpload||!csrf)throw error;
      if(typeof transferEvent==="function")transferEvent("Retry "+(attempt+1)+" of 4 — checking the saved host offset");
      showError("uploadStatus","Connection interrupted. Retrying…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(250*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
      try{
        const state=await uploadRequest("GET",path);
        if(state.received===end)return state;
        if(state.received!==offset){
          throw Object.assign(Error("Upload position changed. Choose the file again to resume safely."),{status:409,offsetMismatch:true});
        }
      }catch(statusError){
        if(statusError.offsetMismatch||statusError.status===404||statusError.status===401||statusError.status===403)throw statusError;
      }
    }
  }
}
// The final room action (queue or play) is idempotent server-side, so a
// transient busy or network error must be retried instead of stalling a
// multi-file batch after every byte has already arrived.
async function completeUpload(path,queueOnly,headers,session=csrf){
  for(let attempt=0;;attempt++){
    if(!session||csrf!==session)throw Object.assign(Error("Room access changed"),{status:401});
    if(cancelUpload)throw Error("Upload cancelled");
    if(pauseRequested)throw Error("Transfer paused");
    try{return await uploadRequest("POST",path+"/complete",JSON.stringify({queue:queueOnly}),headers)}catch(error){
      if(pauseRequested)throw Error("Transfer paused");
      if(error.code==="client_reload_required")throw error;
      const transient=!error.status||error.status>=500||[408,409,429].includes(error.status);
      if(!transient||attempt===4||cancelUpload||!csrf)throw error;
      transferEvent("Retry "+(attempt+1)+" of 4 — confirming room acceptance");
      showError("uploadStatus","The room is busy. Retrying the queue request…");
      await new Promise(resolve=>setTimeout(resolve,Math.max(500*2**attempt,(error.status===429?error.retryAfter:0)*1000)));
      if(cancelUpload)throw Error("Upload cancelled");
      if(pauseRequested)throw Error("Transfer paused");
    }
  }
}
// Keep only upload metadata. The server still owns the offset and checks the cookie.
async function uploadStorage(mode, operation){
  try{
    const db=await new Promise((resolve,reject)=>{
      const request=indexedDB.open("smoothcast-uploads",1);
      request.onupgradeneeded=()=>request.result.createObjectStore("pending",{keyPath:"id"});
      request.onsuccess=()=>resolve(request.result);
      request.onerror=()=>reject(request.error);
    });
    try{
      return await new Promise((resolve,reject)=>{
        const transaction=db.transaction("pending",mode);
        const request=operation(transaction.objectStore("pending"));
        transaction.oncomplete=()=>resolve(request.result);
        transaction.onabort=()=>reject(transaction.error);
      });
    }finally{db.close()}
  }catch(_){return undefined}
}
// Content key (#1244, #366): bit-for-bit the host's fingerprint.quick_hash. LAN pages are plain
// http (no crypto.subtle), so SHA-256 is pure JS and runs in a Blob Web Worker; if no worker can
// start, the same code runs on the main thread in 1 MiB steps with a yield between them.
function scSha256(){
  const K=new Uint32Array([0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2]);
  const H=new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
  const W=new Uint32Array(64),buf=new Uint8Array(64);
  let fill=0,total=0;
  const rotr=(x,n)=>(x>>>n)|(x<<(32-n));
  function block(b,o){
    for(let i=0;i<16;i++,o+=4)W[i]=(b[o]<<24)|(b[o+1]<<16)|(b[o+2]<<8)|b[o+3];
    for(let i=16;i<64;i++){
      const a=W[i-15],c=W[i-2];
      W[i]=(W[i-16]+(rotr(a,7)^rotr(a,18)^(a>>>3))+W[i-7]+(rotr(c,17)^rotr(c,19)^(c>>>10)))|0;
    }
    let a=H[0],b1=H[1],c=H[2],d=H[3],e=H[4],f=H[5],g=H[6],h=H[7];
    for(let i=0;i<64;i++){
      const t1=(h+(rotr(e,6)^rotr(e,11)^rotr(e,25))+((e&f)^(~e&g))+K[i]+W[i])|0;
      const t2=((rotr(a,2)^rotr(a,13)^rotr(a,22))+((a&b1)^(a&c)^(b1&c)))|0;
      h=g;g=f;f=e;e=(d+t1)|0;d=c;c=b1;b1=a;a=(t1+t2)|0;
    }
    H[0]+=a;H[1]+=b1;H[2]+=c;H[3]+=d;H[4]+=e;H[5]+=f;H[6]+=g;H[7]+=h;
  }
  return{
    update(data){
      let i=0;const n=data.length;total+=n;
      if(fill){
        while(i<n&&fill<64)buf[fill++]=data[i++];
        if(fill<64)return;
        block(buf,0);fill=0;
      }
      for(;i+64<=n;i+=64)block(data,i);
      while(i<n)buf[fill++]=data[i++];
    },
    hex(){
      const bits=total*8,pad=new Uint8Array(((fill<56?56:120)-fill)+8);
      pad[0]=0x80;
      const hi=Math.floor(bits/4294967296),lo=bits>>>0,end=pad.length;
      pad[end-8]=hi>>>24;pad[end-7]=hi>>>16;pad[end-6]=hi>>>8;pad[end-5]=hi;
      pad[end-4]=lo>>>24;pad[end-3]=lo>>>16;pad[end-2]=lo>>>8;pad[end-1]=lo;
      const keep=total;this.update(pad);total=keep;
      return Array.from(H,v=>(v>>>0).toString(16).padStart(8,"0")).join("");
    }
  };
}
// size as ASCII, then the whole file (<= 12 MiB) or first, middle and last 4 MiB; 32 hex chars.
async function scQuickKeyCompute(file,step,pause){
  const size=file.size,C=4*1024*1024,STEP=1024*1024,sha=scSha256(),text=String(size),pre=new Uint8Array(text.length);
  for(let i=0;i<text.length;i++)pre[i]=text.charCodeAt(i);
  sha.update(pre);
  const mid=Math.floor((size-C)/2);
  const ranges=size<=3*C?[[0,size]]:[[0,C],[mid,mid+C],[size-C,size]];
  const want=ranges.reduce((n,r)=>n+r[1]-r[0],0);
  let done=0;
  for(const [from,to] of ranges){
    for(let at=from;at<to;at+=STEP){
      const stop=Math.min(to,at+STEP),bytes=new Uint8Array(await file.slice(at,stop).arrayBuffer());
      if(bytes.length!==stop-at)throw Error("File changed while reading");
      sha.update(bytes);done+=bytes.length;
      step(done,want);
      await pause();
    }
  }
  return "qh:"+sha.hex().slice(0,32);
}
const SC_QH_WORKER_SOURCE="const scSha256="+scSha256.toString()+";const scQuickKeyCompute="+scQuickKeyCompute.toString()
  +";self.onmessage=async e=>{try{const key=await scQuickKeyCompute(e.data.file,(d,t)=>self.postMessage({progress:[d,t]}),()=>0);self.postMessage({key})}catch(err){self.postMessage({error:String(err&&err.message||err)})}};";
// Resolves to "qh:<32 hex>" or null (never rejects). Off-thread when a worker starts; the page
// stays live either way. onProgress(done,total) is throttled to whole-percent changes.
function scQuickKey(file,{onProgress,timeoutMs=20000}={}){
  return new Promise(resolve=>{
    let worker=null,url=null,timer=null,settled=false,last=-1;
    const finish=value=>{
      if(settled)return;settled=true;clearTimeout(timer);
      if(worker){try{worker.terminate()}catch(_){}}
      if(url){try{URL.revokeObjectURL(url)}catch(_){}}
      resolve(value);
    };
    const step=(done,total)=>{
      const pct=total>0?Math.floor(done*100/total):100;
      if(pct!==last){last=pct;try{onProgress&&onProgress(done,total)}catch(_){}}
    };
    timer=setTimeout(()=>finish(null),timeoutMs);
    const inline=()=>{
      if(settled)return;
      scQuickKeyCompute(file,step,()=>new Promise(r=>setTimeout(r,0))).then(finish,()=>finish(null));
    };
    try{
      if(typeof Worker!=="function"||typeof Blob!=="function"||typeof URL?.createObjectURL!=="function")return inline();
      url=URL.createObjectURL(new Blob([SC_QH_WORKER_SOURCE],{type:"text/javascript"}));
      worker=new Worker(url);
      worker.onmessage=e=>{
        const m=e.data||{};
        if(m.progress)step(m.progress[0],m.progress[1]);
        else if(typeof m.key==="string")finish(m.key);
        else finish(null);
      };
      worker.onerror=()=>{
        if(settled)return;
        try{worker.terminate()}catch(_){}
        worker=null;inline();
      };
      worker.postMessage({file});
    }catch(_){worker=null;inline()}
  });
}
const SC_PROBE_BUDGET_MS=1500,SC_PROBE_TIERS=new Set(["library","cache","mesh"]);
// "Already on the house library" (#1244): before any bytes move, ask the host whether it holds this
// exact content. Only a "have" in a redeemable tier whose key echoes ours skips the upload; "seen",
// "upload" (the normal reuse path handles it), errors, timeouts and forgeries all return null so the
// ordinary upload runs unchanged.
async function probeAlreadyHave(file,session){
  if(!(file.size>0)||!csrf||csrf!==session)return null;
  const key=await scQuickKey(file,{onProgress:(done,total)=>monitorText("transferOperation","Checking the house library · "+Math.floor(done*100/total)+"%")});
  if(!key||cancelUpload||csrf!==session)return null;
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),SC_PROBE_BUDGET_MS);
  try{
    const response=await fetch("/api/uploads/probe",{method:"POST",credentials:"same-origin",cache:"no-store",
      headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},body:JSON.stringify({key,size:file.size}),signal:controller.signal});
    const data=await response.json();
    if(!response.ok||!data||data.ok===false||data.status!=="have"||!SC_PROBE_TIERS.has(data.tier)||data.key!==key)return null;
    return{tier:data.tier,key};
  }catch(_){return null}finally{clearTimeout(timer)}
}
// Redeem through the authorised queue/play actions (the host verifies bytes before promotion).
async function redeemAlreadyHave(hit,queueOnly,session){
  try{
    const reply=await post("/api/action",{action:queueOnly?"queue_add_key":"play_key",key:hit.key,queue_revision:queueRevision,
      queue_command_id:"uh"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
    return csrf===session&&!!reply&&reply.ok!==false;
  }catch(_){return false}
}
// #4000 ruling 3: read the length from the file's media header, locally, as a provisional
// length for Now Playing; the host's ffprobe confirms and wins. Resolves once, to seconds or
// null (unreadable, endless, error or timeout), and always revokes the object URL.
function probeMediaDuration(file,timeoutMs=4000){
  return new Promise(resolve=>{
    let url="",el=null,timer=0,done=false;
    const finish=value=>{if(done)return;done=true;clearTimeout(timer);
      if(el){el.onloadedmetadata=el.onerror=null;try{el.removeAttribute("src");el.load()}catch(_){}}
      if(url)try{URL.revokeObjectURL(url)}catch(_){}
      resolve(typeof value==="number"&&Number.isFinite(value)&&value>0?value:null)};
    try{
      const type=String(file&&file.type||""),audio=type.startsWith("audio/")||/\.(mp3|m4a|aac|flac|ogg|opus|wav)$/i.test(String(file&&file.name||""));
      el=document.createElement(audio?"audio":"video");el.preload="metadata";el.muted=true;
      el.onloadedmetadata=()=>finish(el.duration);el.onerror=()=>finish(null);
      timer=setTimeout(()=>finish(null),timeoutMs);
      url=URL.createObjectURL(file);el.src=url;
    }catch(_){finish(null)}
  });
}
// One probe per picked file, started at pick time (first few files) and reused by the upload.
const mediaLengths=new WeakMap();
function lengthFor(file){let probe=mediaLengths.get(file);if(!probe){probe=probeMediaDuration(file);mediaLengths.set(file,probe)}return probe}
const UPLOAD_FINGERPRINT_BYTES=64*1024;
async function firstChunkHash(file,chunkSize,version=3){
  // Recognition only, NOT a content digest. v3 samples first, middle and last
  // blocks to reject most accidental file substitutions without an 8 MiB hash
  // on the browser main thread; bytes read are bounded to 192 KiB.
  if(version===3){
    const width=Math.min(file.size,UPLOAD_FINGERPRINT_BYTES);
    const offsets=[0,Math.floor((file.size-width)/2),file.size-width];
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const offset of [...new Set(offsets)]){
      // Include sample position so moving blocks cannot alias each other.
      for(let n=offset;n>0;n=Math.floor(n/256)){
        const byte=n%256;
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      const bytes=new Uint8Array(await file.slice(offset,offset+width).arrayBuffer());
      for(const byte of bytes){
        a=Math.imul(a^byte,0x01000193);
        b=Math.imul(b^byte,0x85ebca6b);
      }
      await new Promise(resolve=>setTimeout(resolve,0));
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  if(version===2){
    // Existing v2 IndexedDB records used only the first 64 KiB.
    const bytes=new Uint8Array(await file.slice(0,Math.min(file.size,UPLOAD_FINGERPRINT_BYTES)).arrayBuffer());
    let a=0x811c9dc5,b=0x9e3779b9;
    for(const byte of bytes){
      a=Math.imul(a^byte,0x01000193);
      b=Math.imul(b^byte,0x85ebca6b);
    }
    return [a,b].map(value=>(value>>>0).toString(16).padStart(8,"0")).join("");
  }
  // Legacy v1 FNV-1a 64 over the full negotiated chunk. Yield for UI health.
  // Corrupt/stale IndexedDB records must never trigger an unbounded legacy hash.
  const count=Math.min(file.size,chunkSize,8*1024*1024);
  let hash=0xcbf29ce484222325n;
  for(let offset=0;offset<count;offset+=16*1024){
    const bytes=new Uint8Array(await file.slice(offset,Math.min(count,offset+16*1024)).arrayBuffer());
    for(const byte of bytes)hash=BigInt.asUintN(64,(hash^BigInt(byte))*0x100000001b3n);
    await new Promise(resolve=>setTimeout(resolve,0));
  }
  return hash.toString(16).padStart(16,"0");
}
async function matchesPendingFile(file,upload){
  return file.name===upload.name&&file.size===upload.size&&file.lastModified===upload.lastModified
    &&await firstChunkHash(file,upload.chunkSize,upload.hashVersion||1)===upload.hash;
}
// Real host-ingest stages. Mesh forwarding is not claimed until #569 supplies a route.
const TRANSFER_STAGES=["choose","prepare","transfer","verify","deliver"];
let pauseRequested=false;
let transferSample=null;
// Live transfer line (#570): elapsed, smoothed MB/s, bytes, ETA only when the rate and total are known.
// Unknown stays "—" (never 0 MB/s) and an unknown total is said so rather than faked.
function transferLine(received,total,rate,elapsed){
  const known=Number.isFinite(received)&&received>=0,sized=Number.isFinite(total)&&total>0&&known&&received<=total;
  const rated=Number.isFinite(rate)&&rate>0;
  const parts=[Number.isFinite(elapsed)&&elapsed>=0?clock(elapsed)+" elapsed":"",
    (rated?(rate/1048576).toFixed(1):"—")+" MiB/s",
    !known?"Waiting for progress":sized?fileUnits(received)+" / "+fileUnits(total):fileUnits(received)+" so far (total unknown)"];
  if(rated&&sized&&received<total)parts.push("about "+clock((total-received)/rate)+" left");
  return parts.filter(Boolean).join(" · ");
}
// Client-side meter for rows the host does not time: a 1 s window, smoothed, reset if bytes go backwards.
function meterTransfer(id,received,now){
  let m=transferMeters.get(id);
  if(!m||received<m.base){m={first:now,at:now,base:received,rate:null};transferMeters.set(id,m)}
  else if(now-m.at>=1000){const inst=(received-m.base)*1000/(now-m.at);m.rate=m.rate===null?inst:0.5*inst+0.5*m.rate;m.at=now;m.base=received}
  return{rate:m.rate,elapsed:(now-m.first)/1000};
}
function fileUnits(bytes){
  if(!Number.isFinite(bytes)||bytes<0)return "—";
  if(bytes<1024)return Math.floor(bytes)+" B";
  const units=["KiB","MiB","GiB","TiB"];
  let size=bytes,index=-1;
  do{size/=1024;index++}while(size>=1024&&index<units.length-1);
  return size.toFixed(size<10?1:0)+" "+units[index];
}
function transferView(phase,received=0,total=0,note="",queueOnly=$("uploadQueue").checked){
  localUploadProgress(phase,received,total,note,pendingUpload?.roomTransferId);
  const stage=TRANSFER_STAGES.includes(phase)?phase:"choose";
  const index=TRANSFER_STAGES.indexOf(stage);
  for(const item of ($("transferSteps")?.children||[])){
    const offset=TRANSFER_STAGES.indexOf(item.dataset.stage);
    item.classList.toggle("done",offset<index);
    item.classList.toggle("active",offset===index);
    if(offset===index)item.setAttribute("aria-current","step");
    else item.removeAttribute("aria-current");
  }
  const valid=Number.isSafeInteger(total)&&total>0&&Number.isSafeInteger(received)&&received>=0&&received<=total;
  const pct=valid?Math.floor(received*100/total):0;
  $("uploadProgress").max=valid?total:1;
  $("uploadProgress").value=valid?received:0;
  $("transferPercent").textContent=valid?pct+"%":"—";
  $("transferBytes").textContent=valid?fileUnits(received)+" of "+fileUnits(total):"No file selected";
  $("transferDestination").textContent=queueOnly?"Up Next":
    batchCastTargetName?batchCastTargetName+" (requested; playback unconfirmed)":"TV or speaker (pending)";
  const names={choose:"Choose media",prepare:"Preparing private transfer",transfer:"Sending to the SmoothCast computer",verify:"Checking received media",deliver:"Submitting to shared room"};
  $("transferStage").textContent=names[stage]+(note?" · "+note:"");
  if(stage==="transfer"&&valid){
    const now=performance.now();
    if(!transferSample||received<transferSample.received||transferSample.total!==total)
      transferSample={at:now,received,total,rate:0};
    const elapsed=(now-transferSample.at)/1000,delta=received-transferSample.received;
    if(elapsed>=0.5&&delta>0){
      const instant=delta/elapsed;
      transferSample.rate=transferSample.rate?transferSample.rate*0.65+instant*0.35:instant;
      transferSample.at=now;transferSample.received=received;
    }
    const rate=transferSample.rate;
    $("transferRate").textContent=rate>0?fileUnits(rate)+"/s":"Measuring speed…";
    const seconds=rate>0?(total-received)/rate:Infinity;
    $("transferEta").textContent=received===total?"Bytes received":Number.isFinite(seconds)&&seconds<86400
      ?"About "+(seconds<60?Math.max(1,Math.ceil(seconds))+" sec":Math.ceil(seconds/60)+" min")+" remaining":"ETA calculating…";
  }else{
    if(stage==="choose"||stage==="prepare")transferSample=null;
    $("transferRate").textContent="—";
    $("transferEta").textContent=stage==="verify"?"Checking…":stage==="deliver"?"Awaiting result":"—";
  }
}
const MAX_UPLOAD_CHUNK_BYTES=8*1024*1024;
const MIN_UPLOAD_CHUNK_BYTES=256*1024;
const DEFAULT_UPLOAD_CHUNK_BYTES=1024*1024;
const UPLOAD_CHUNK_TARGET_MS=750;
function uploadDeviceChunkLimit(serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  if(!validUploadChunkSize(serverLimit))serverLimit=MAX_UPLOAD_CHUNK_BYTES;
  const memory=arguments.length>1?deviceMemory:
    (typeof navigator!=="undefined"?navigator.deviceMemory:undefined);
  const memoryLimit=Number.isFinite(memory)&&memory>0
    ?Math.floor(memory*1024*1024):DEFAULT_UPLOAD_CHUNK_BYTES;
  const limit=Math.min(MAX_UPLOAD_CHUNK_BYTES,serverLimit);
  return Math.max(Math.min(MIN_UPLOAD_CHUNK_BYTES,limit),Math.min(limit,memoryLimit));
}
function initialUploadChunkSize(serverLimit=MAX_UPLOAD_CHUNK_BYTES,preferred=DEFAULT_UPLOAD_CHUNK_BYTES){
  const limit=uploadDeviceChunkLimit(serverLimit);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  const start=validUploadChunkSize(preferred)?preferred:DEFAULT_UPLOAD_CHUNK_BYTES;
  return Math.max(minimum,Math.min(limit,start));
}
function nextUploadChunkSize(current,bytes,elapsedMs,serverLimit=MAX_UPLOAD_CHUNK_BYTES,deviceMemory){
  const limit=uploadDeviceChunkLimit(serverLimit,deviceMemory);
  const minimum=Math.min(MIN_UPLOAD_CHUNK_BYTES,limit);
  if(!validUploadChunkSize(current)||!Number.isFinite(bytes)||bytes<=0||
    !Number.isFinite(elapsedMs)||elapsedMs<=0)return Math.max(minimum,
      Math.min(limit,validUploadChunkSize(current)?current:DEFAULT_UPLOAD_CHUNK_BYTES));
  const target=Math.round((bytes/elapsedMs*UPLOAD_CHUNK_TARGET_MS)/(64*1024))*64*1024;
  const lower=Math.max(minimum,Math.floor(current/2));
  const upper=Math.min(limit,Math.ceil(current*1.5));
  return Math.max(lower,Math.min(upper,Math.max(minimum,Math.min(limit,target))));
}
function validUploadChunkSize(size){
  return Number.isSafeInteger(size)&&size>0&&size<=MAX_UPLOAD_CHUNK_BYTES;
}
function validUploadProgress(value,size){
  return Number.isSafeInteger(size)&&size>0&&size<=2**40
    &&Number.isSafeInteger(value)&&value>=0&&value<=size;
}
function validSavedUpload(record){
  return record&&typeof record.id==="string"&&/^[A-Za-z0-9_-]{32}$/.test(record.id)
    &&typeof record.name==="string"&&record.name.length>0
    &&validUploadChunkSize(record.chunkSize)
    &&validUploadProgress(record.received,record.size);
}
async function clearPendingUpload(){
  const id=pendingUpload?.id;
  pendingUpload=null;
  if(id)await uploadStorage("readwrite",store=>store.delete(id));
}
function savedUploadMatchesStatus(record,state){
  const name=record.name.trim().normalize("NFC").replace(/\\/g,"/").split("/").pop();
  return !!state&&state.id===record.id&&state.name===name&&state.size===record.size
    &&validUploadProgress(state.received,record.size);
}
function savedUploadReceipt(record,state){
  return savedUploadMatchesStatus(record,state)&&state.received===record.size
    &&state.committed===record.size&&state.complete===true&&state.receipt_saved===true
    &&state.dispatch_state==="accepted";
}
async function recoverFullQueueUpload(record,state,session){
  // Do not replay a cast or trust a browser-supplied intent. Old servers
  // without durable receipts cannot qualify this automatic recovery.
  if(!savedUploadMatchesStatus(record,state)||state.received!==record.size
    ||state.queue_only!==true||state.ready_to_cast!==false
    ||typeof state.receipt_saved!=="boolean")return null;
  if(!session||csrf!==session)throw Error("Room access changed");
  const path="/api/uploads/"+record.id;
  await completeUpload(path,true,{"Content-Type":"application/json"},session);
  if(csrf!==session)throw Error("Room access changed");
  const confirmed=await uploadRequest("GET",path);
  if(csrf!==session||!savedUploadReceipt(record,confirmed)||confirmed.queue_only!==true)
    throw Error("Durable queue receipt not confirmed");
  return confirmed;
}
async function restoreUpload(){
  if(uploading||!csrf)return;
  const session=csrf;
  uploading=true;
  updateUploadControls();
  try{
    const records=await uploadStorage("readonly",store=>store.getAll());
    // IndexedDB is client-controlled and may contain stale/malformed entries.
    // Validate *before* sorting; a null entry must never crash room restoration.
    const candidates=Array.isArray(records)?records.filter(validSavedUpload):[];
    const started=record=>Number.isSafeInteger(record.started)&&record.started>=0?record.started:0;
    candidates.sort((a,b)=>started(b)-started(a));
    for(const record of candidates){
      if(csrf!==session)return;
      try{
        let state=await uploadRequest("GET","/api/uploads/"+record.id);
        if(csrf!==session)return;
        if(!savedUploadMatchesStatus(record,state)){
          showError("uploadStatus","Saved upload progress is invalid. Reload to check it again.");
          return;
        }
        if(!savedUploadReceipt(record,state)&&state.received===record.size
          &&state.queue_only===true&&state.ready_to_cast===false&&typeof state.receipt_saved==="boolean"){
          transferView("verify",record.size,record.size,"Finishing saved transfer",true);
          try{
            state=await recoverFullQueueUpload(record,state,session);
          }catch(error){
            if(csrf===session&&!stalePage){
              monitorText("transferOperation","Delivery confirmation pending");
              transferEvent("Saved bytes retained; queue receipt still unconfirmed");
              showError("uploadStatus","All bytes received. Queue delivery is not confirmed yet. Reconnect to retry; keep the original file.");
            }
            return; // Preserve the IndexedDB handle even if the reply was lost.
          }
          if(csrf!==session)return;
        }
        if(savedUploadReceipt(record,state)){
          monitorText("transferFileName",record.name);
          monitorText("transferDelivery",state.queue_only?"Queue addition previously accepted":"Playback request previously accepted");
          transferView("deliver",record.size,record.size,"Recovered saved delivery receipt",state.queue_only);
          monitorText("transferOperation","Verified media saved");
          $("transferEta").textContent="Receipt recovered";
          showError("uploadStatus",state.queue_only?"Upload safely saved; queue addition previously accepted.":"Upload safely saved; playback request previously accepted. Check Now Playing.");
          transferEvent("Recovered saved delivery receipt after reconnect");
          await uploadStorage("readwrite",store=>store.delete(record.id));
          void refresh();
          continue;
        }
        const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
        pendingUpload={...record,chunkSize:initialUploadChunkSize(serverLimit,record.chunkSize),
          received:state.received,queueOnly:state.queue_only??record.queueOnly,roomTransferId:state.room_transfer_id};
        setLocalUploads([{name:record.name,size:record.size}]);
        monitorText("transferFileName",record.name);
        monitorText("transferDelivery",pendingUpload.queueOnly?"Up Next requested":"Play now requested");
        transferEvent("Interrupted upload found; choose the original file to resume");
        $("uploadQueue").checked=pendingUpload.queueOnly;
        transferView("transfer",state.received,record.size,"Resumable");
        showError("uploadStatus",`Choose ${record.name} again to resume from ${state.received} bytes.`);
        return;
      }catch(error){
        if(error.status===404){
          // A different node may still own the durable bytes or receipt.
          if(csrf===session&&!stalePage)showError("uploadStatus","A saved upload is unavailable on this node. Reconnect to check it again.");
          continue;
        }
        // Avoid exposing stored filenames until the current cookie has been checked.
        if(csrf===session&&!stalePage)showError("uploadStatus","Could not check for interrupted uploads. Reload to try again.");
        return;
      }
    }
  }finally{finishUpload()}
}
function updateUploadControls(){
  const files=batchFiles?batchFiles.slice(batchIndex):Array.from($("videoFile").files);
  const file=files[0],audio=files.length>0&&files.every(item=>/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(item.name));
  const invalid=files.find(item=>!Number.isSafeInteger(item.size)||item.size<=0||!/\.(mp4|m4v|mkv|mov|avi|webm|ts|mpeg|mpg|wmv|mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(item.name));
  const target=typeof shortcutState!=="undefined"?shortcutState?.receiver:null;
  // Audio is always queued per file, but a mixed selection may still request
  // playback of video. Never overwrite a locked batch's requested intent.
  if(audio&&!batchFiles&&!pendingUpload)$("uploadQueue").checked=true;
  const resumeLabel=pendingUpload&&(pendingUpload.received===pendingUpload.size
    ?"Retry queue / playback request":`Resume ${pendingUpload.name} (${Math.floor(pendingUpload.received*100/pendingUpload.size)}%)`);
  const card=$("uploadCard");if(card?.dataset)card.dataset.review=files.length||pendingUpload||batchFiles||uploading?"active":"idle";
  const summary=$("uploadSelectionSummary");
  if(summary){
    summary.textContent=invalid?("Cannot add "+invalid.name+": "+(invalid.size<=0?"the file is empty.":"choose a supported video or audio file.")+" Select files again; nothing has been sent."):files.length?files.length+" file"+(files.length===1?"":"s")+" selected · "+
      (typeof fileUnits==="function"?fileUnits(files.reduce((sum,item)=>sum+item.size,0)):"")+
      (audio||$("uploadQueue").checked?" · Add to Up Next":" · Play video on "+(target||"the selected room receiver (not yet confirmed)")+"; audio joins Up Next")+(files.length===1?" · "+file.name:""):
      pendingUpload?"Choose the original file to resume.":"No files selected. Choose a video or audio file to begin.";
  }
  $("uploadButton").disabled=uploading||!file||!!invalid;
  $("uploadButton").textContent=resumeLabel||(batchFiles?"Continue upload batch":($("uploadQueue").checked?"Upload and add":"Upload and cast"));
  $("videoFile").disabled=uploading||!!batchFiles;
  $("videoFile").multiple=!pendingUpload||!!batchFiles;
  $("uploadQueue").disabled=uploading||!!batchFiles||!!pendingUpload||!!audio;
  const destination=$("transferDestination");
  if(destination&&file&&!uploading&&!pendingUpload&&!batchFiles)destination.textContent=$("uploadQueue").checked||audio?"Up Next":target?target+" (requested)":"TV or speaker (pending)";
  const pause=$("pauseUpload");if(pause){pause.hidden=!uploading||!pendingUpload;pause.disabled=cancelUpload;}
  $("cancelUpload").hidden=!pendingUpload&&!batchFiles;
  $("cancelUpload").disabled=cancelUpload;
}
let batchCastTarget=null,batchCastTargetName=null,quickCastIntent=false;
function chooseQueueUpload(){
  if(uploading||pendingUpload||batchFiles){
    showError("uploadStatus","Finish or cancel your existing transfer first.");
    return false;
  }
  quickCastIntent=false;
  $("uploadQueue").checked=true;
  updateUploadControls();
  $("videoFile").focus({preventScroll:true});
  return true;
}
$("homeUpload").addEventListener("click",event=>{if(!chooseQueueUpload())event.preventDefault();else if(!$("videoFile").files?.length)$("videoFile").click?.()});
$("openUploadEntry").addEventListener("click",()=>{if(chooseQueueUpload())$("videoFile").click();});
$("queueAddNext")?.addEventListener("click",event=>{if(!chooseQueueUpload())event.preventDefault();else if(!$("videoFile").files?.length)$("videoFile").click()});
function recoverUnstartedCast(error){
  // A target fence can fail after confirmation but before the first upload
  // is created. Retain the file input, discard only the obsolete cast intent.
  if(error.status!==409||error.code==="client_reload_required"||pendingUpload||
      !batchFiles||batchIndex!==0||batchQueueOnly||!batchCastTarget)return false;
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;batchCastTarget=null;batchCastTargetName=null;
  return true;
}
$("uploadCastNow").addEventListener("click",()=>{
  if(uploading||pendingUpload||batchFiles){location.hash="#uploadCard";showError("uploadStatus","Finish or cancel your existing transfer first.");return}
  quickCastIntent=true;
  location.hash="#uploadCard";
  $("videoFile").click();
});
$("videoFile").addEventListener("cancel",()=>{quickCastIntent=false;});
function resetUploadBatch(){
  batchCastTarget=null;batchCastTargetName=null;quickCastIntent=false;
  resetTransferMonitor();
  pendingUpload=null;
  batchFiles=null;
  batchIndex=0;
  $("videoFile").value="";
  transferView("choose");
  showError("uploadStatus","");
  updateUploadControls();
}
function announceBatch(files,from){
  // Best effort: lets everyone in the room see the whole batch before each file starts.
  if(!csrf)return;
  const rest=(files||[]).slice(from).map((f,i)=>({name:f.name,size:f.size,queue:batchQueueOnly||from+i>0}));
  // Announcements must never replace the live chunk's cancellation handle
  // or overwrite its diagnostic monitor.
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),5000);
  fetch("/api/uploads/announce",{
    method:"POST",credentials:"same-origin",cache:"no-store",
    headers:{"X-CSRF-Token":csrf,...clientHeaders,"Content-Type":"application/json"},
    body:JSON.stringify({files:rest}),signal:controller.signal
  }).catch(()=>{}).finally(()=>clearTimeout(deadline));
}
function finishUpload(){
  uploading=false;
  if(!batchFiles&&csrf)announceBatch([],0);
  cancelUpload=false;
  if(csrf)updateUploadControls();
  else{
    resetUploadBatch();
    loginButton.disabled=false;
  }
}
async function discardUpload(){
  if(pendingUpload){
    try{await uploadRequest("DELETE","/api/uploads/"+pendingUpload.id)}
    catch(error){if(error.status!==404)throw error}
    await clearPendingUpload();
  }
  batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
  batchCastTarget=null;batchCastTargetName=null;
  $("videoFile").value="";
  transferView("choose");
  monitorText("transferOperation","Cancelled");
  monitorText("transferDelivery","Not submitted");
  transferEvent("Upload cancelled");
  showError("uploadStatus","Upload cancelled");
}
$("uploadButton").addEventListener("click",async()=>{
  if(uploading)return;
  updateUploadControls();if($("uploadButton").disabled)return;
  const selected=Array.from($("videoFile").files);
  if(!batchFiles&&!selected.length)return;
  const session=csrf,json={"Content-Type":"application/json"};
  if(!pendingUpload&&!batchFiles)resetTransferMonitor();
  uploading=true;
  cancelUpload=false;
  pauseRequested=false;
  updateUploadControls();
  try{
    if(!batchFiles){
      if(pendingUpload&&(selected.length!==1||!await matchesPendingFile(selected[0],pendingUpload))){
        $("videoFile").value="";
        showError("uploadStatus",`This file does not match the original. Choose ${pendingUpload.name} to resume.`);
        return;
      }
      if(cancelUpload){await discardUpload();return}
      if(!session||csrf!==session)return;
      const queueIntent=pendingUpload?.queueOnly??$("uploadQueue").checked;
      if(!pendingUpload&&!queueIntent){
        showError("uploadStatus","Checking the pnode's selected receiver…");
        const target=await uploadRequest("POST","/api/uploads/target",JSON.stringify({}),json);
        if(!session||csrf!==session||cancelUpload)return;
        if(typeof target.receiver!=="string"||!target.receiver||!(/^[0-9a-f]{64}$/.test(target.target_id||"")))
          throw Error("No reachable casting target. Choose Add to Up Next instead.");
        if(!window.confirm("Stream this upload via SmoothCast to "+target.receiver+"?"+(target.active?" This replaces current playback.":""))){
          $("uploadQueue").checked=true;
          showError("uploadStatus","Not sent. Choose Upload and add to keep it in Up Next.");
          return;
        }
        batchCastTarget=target.target_id;
        batchCastTargetName=target.receiver;
      }
      batchFiles=selected;
      batchIndex=0;
      batchAdded=0;
      batchTotal=selected.length;
      batchQueueOnly=queueIntent;
      updateUploadControls();
      if(selected.length>1)announceBatch(selected,1);
    }
    while(batchIndex<batchFiles.length&&!cancelUpload){
      const file=batchFiles[batchIndex],audio=/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(file.name);
      let queueOnly=pendingUpload?.queueOnly??(audio||batchQueueOnly||batchIndex>0);
      monitorText("transferFileName",(batchIndex+1)+"/"+batchFiles.length+" · "+file.name);
      monitorText("transferDelivery",queueOnly?"Up Next requested":"Play now requested");
      monitorText("transferAck",pendingUpload?fileUnits(pendingUpload.received):"0 B");
      transferEvent((pendingUpload?"Resuming file ":"Preparing file ")+(batchIndex+1)+" of "+batchFiles.length+" · "+fileUnits(file.size));
      let state;
      if(pendingUpload){
        transferView("prepare",pendingUpload.received,file.size,"Resuming",queueOnly);
        showError("uploadStatus",`Checking ${file.name}…`);
        state=await uploadRequest("GET","/api/uploads/"+pendingUpload.id);
      }else{
        transferView("prepare",0,file.size,"File "+(batchIndex+1)+" of "+batchFiles.length,queueOnly);
        showError("uploadStatus",`Preparing ${batchIndex+1}/${batchFiles.length}: ${file.name}…`);
        // Ask first whether the host already holds this exact file (#4014).
        monitorText("transferOperation","Reading local file fingerprint");
        const lengthProbe=lengthFor(file);  // usually already read at pick time; bounded by its timeout
        const fingerprint=await firstChunkHash(file,MAX_UPLOAD_CHUNK_BYTES);
        const duration=await lengthProbe;
        if(cancelUpload){await discardUpload();break}
        const hit=await probeAlreadyHave(file,session);
        if(cancelUpload){await discardUpload();break}
        if(hit&&await redeemAlreadyHave(hit,queueOnly,session)){
          // Nothing sent: the house already holds these bytes (library, cache or mesh).
          const note="Already on the house library — "+(queueOnly?"added instantly":"playing instantly");
          monitorText("transferOperation","Already on the house library — nothing to send");
          monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
          monitorText("transferAck",fileUnits(file.size));
          transferEvent(note+" ("+hit.tier+")");
          transferView("deliver",file.size,file.size,note,queueOnly);
          monitorText("transferStage",note);
          retireLocalUpload(batchIndex);
          batchIndex++;
          batchAdded++;
          showError("uploadStatus",note+".");
          void refresh();
          continue;
        }
        state=await uploadRequest("POST","/api/uploads",JSON.stringify({name:file.name,size:file.size,queue:queueOnly,cast_target:queueOnly?null:batchCastTarget,batch_index:batchIndex+1,batch_total:batchFiles.length,fingerprint,...(duration?{duration}:{})}),json);
        if(typeof state.existing==="string"){
          // No bytes sent: the host cast or queued its stored copy.
          queueOnly=state.queue_only===true;
          const note=queueOnly?"Already on this computer, added to Up Next":"Already on this computer, casting now";
          monitorText("transferOperation","Already on this computer — nothing to send");
          monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
          monitorText("transferAck",fileUnits(file.size));
          transferEvent(note);
          transferView("deliver",file.size,file.size,note,queueOnly);
          $("transferStage").textContent=note;
          retireLocalUpload(batchIndex);
          batchIndex++;
          batchAdded++;
          showError("uploadStatus",note+".");
          void refresh();
          continue;
        }
        const {id,chunk_size:serverLimit}=state;
        if(typeof id!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(id)||!validUploadChunkSize(serverLimit))
          throw Error("Upload setup returned invalid transfer parameters. Reload and retry.");
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;
          transferEvent("Another upload has the Play now lane; this file will join Up Next");
          monitorText("transferDelivery","Up Next — another upload has priority");
        }
        const chunkSize=initialUploadChunkSize(serverLimit);
        pendingUpload={id,chunkSize,name:file.name,size:file.size,lastModified:file.lastModified,queueOnly,started:Date.now(),received:0,roomTransferId:state.room_transfer_id};
        updateUploadControls();
        const record={...pendingUpload,hashVersion:3,hash:fingerprint};
        await uploadStorage("readwrite",store=>store.put(record));
        transferEvent("Host reserved storage; chunk size "+fileUnits(chunkSize));
      }
      if(state.queue_only===true){queueOnly=true;pendingUpload.queueOnly=true;}
      if(state.room_transfer_id)pendingUpload.roomTransferId=state.room_transfer_id;
      const {id}=pendingUpload,path="/api/uploads/"+id;
      const serverLimit=validUploadChunkSize(state.chunk_size)?state.chunk_size:MAX_UPLOAD_CHUNK_BYTES;
      let chunkSize=initialUploadChunkSize(serverLimit,pendingUpload.chunkSize);
      pendingUpload.chunkSize=chunkSize;
      if(!validUploadChunkSize(chunkSize)||!validUploadProgress(state.received,file.size))
        throw Error("Upload progress is invalid. Reload and choose the file again.");
      casting=!!state.ready_to_cast;
      if(casting)monitorText("transferDelivery","Early playback requested — not confirmed");
      transferView("transfer",state.received,file.size,"",queueOnly);
      pendingUpload.received=state.received;
      let milestone=Math.floor(state.received*4/file.size);
      // Early cast: serve the decoder's far-ahead reads (container index near EOF)
      // straight from this File while the sequential upload continues (#2303).
      let indexSource=null;
      const serveIndex=receipt=>{
        if(indexSource||typeof receipt.index_source!=="string")return;
        indexSource=new AbortController();
        runBrowserRangeSource(file,receipt.index_source,indexSource.signal).catch(()=>{});
        transferEvent("Serving the file index to the decoder while uploading");
      };
      try{
      while(state.received<file.size&&!cancelUpload){
        const offset=state.received,end=Math.min(offset+chunkSize,file.size),started=performance.now();
        state=await sendChunk(path,file,offset,end);
        serveIndex(state);
        const elapsed=Math.max(1,performance.now()-started);
        if(!validUploadProgress(state.received,file.size)||state.received!==end)
          throw Error("The SmoothCast computer reported an unexpected position. Resume to check where the upload got to.");
        if(state.queue_only===true&&!queueOnly){
          queueOnly=true;pendingUpload.queueOnly=true;casting=false;
          const reason=state.queue_reason==="superseded_cast"?"A newer Cast Now request took priority":"Playback lane unavailable";
          transferEvent(reason+"; continuing this file into Up Next");
          monitorText("transferDelivery","Up Next — "+reason);
        }
        chunkSize=nextUploadChunkSize(chunkSize,end-offset,elapsed,serverLimit);
        pendingUpload.chunkSize=chunkSize;
        pendingUpload.received=state.received;
        transferView("transfer",state.received,file.size,"",queueOnly);
        if(state.early_cast_pending===true){
          casting=true;
          monitorText("transferDelivery","Early playback requested — not confirmed");
          transferEvent("Early playback scheduled; continuing transfer");
        }else if((state.ready_to_cast&&state.early_cast_pending===false)||
                 (casting&&["idle","declined"].includes(state.early_cast_state))){
          casting=false;
          monitorText("transferDelivery","Early cast not started yet — continuing the upload");
          transferEvent("Early playback not started yet; continuing the upload");
        }
        const reached=Math.floor(state.received*4/file.size);
        if(reached>milestone){
          milestone=reached;
          transferEvent("Host acknowledged "+Math.floor(state.received*100/file.size)+"% · "+fileUnits(state.received));
        }
        const percent=Math.floor(state.received*100/file.size);
        showError("uploadStatus",(casting?"Early playback requested; ":"")+
          `${batchIndex+1}/${batchFiles.length} · ${file.name}: ${percent}% received by host`);
      }
      }finally{indexSource?.abort()}
      if(cancelUpload){await discardUpload();break}
      $("cancelUpload").disabled=true;
      transferView("verify",file.size,file.size,"",queueOnly);
      $("pauseUpload").hidden=true;
      const receipt=await completeUpload(path,queueOnly,json);
      if(receipt.queue_only===true)queueOnly=true;
      monitorText("transferOperation","Transfer complete");
      monitorText("transferDelivery",queueOnly?"Added to Up Next":"Play requested — waiting for the TV or speaker");
      monitorText("transferAck",fileUnits(file.size));
      transferEvent(queueOnly?"Host accepted queue addition":"Host accepted playback request; receiver confirmation is separate");
      transferView("deliver",file.size,file.size,queueOnly?"Queue request accepted":"Playback request submitted",queueOnly);
      for(const step of $("transferSteps").children){step.classList.add("done");step.classList.remove("active");step.removeAttribute("aria-current");}
      $("transferStage").textContent=queueOnly?"Added to shared Up Next":"Play requested — waiting for the TV or speaker";
      $("transferEta").textContent="Complete";
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      batchAdded++;
      showError("uploadStatus",queueOnly?"Added to shared Up Next.":"Play requested; waiting for the TV or speaker to start.");
      // Do not wait for the entire batch to finish before observing its queue receipt.
      void refresh();
    }
    if(batchFiles&&batchIndex>=batchFiles.length){
      const count=batchAdded,total=batchTotal;
      batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
      $("videoFile").value="";
      if(total>1)showError("uploadStatus",`${count} of ${total} file requests accepted by the host. See transfer activity for details.`);
      refresh();
    }
  }catch(error){
    if(!pauseRequested&&!cancelUpload){
      monitorText("transferOperation","Upload needs attention");
      transferEvent("Transfer paused by error: "+(error?.message||"Unknown upload failure"));
    }
    if(error.status===404){
      await clearPendingUpload();
      showError("uploadStatus",error.message+" Select the upload button to start this file again.");
    }else if(error.status===422||(error.status===413&&!pendingUpload)){
      retireLocalUpload(batchIndex);
      await clearPendingUpload();
      batchIndex++;
      if(batchFiles&&batchIndex>=batchFiles.length){
        batchFiles=null;batchIndex=0;batchAdded=0;batchTotal=0;
        $("videoFile").value="";
        showError("uploadStatus",`${error.message} Choose another file to continue.`);
      }else showError("uploadStatus",`${error.message} Skipped this file; select Continue upload batch to add the rest.`);
    }else if(pauseRequested){
      monitorText("transferOperation","Paused");
      transferEvent("Paused; Resume carries on from the last saved point");
      if(pendingUpload)transferView("transfer",pendingUpload.received,pendingUpload.size,"Paused — Resume available",pendingUpload.queueOnly);
      showError("uploadStatus","Paused safely. Select Resume to carry on from where it stopped.");
    }else if(cancelUpload){
      try{await discardUpload()}catch(cancelError){showError("uploadStatus",cancelError.message)}
    }else if(recoverUnstartedCast(error)){
      monitorText("transferDelivery","Destination needs confirmation");
      transferView("choose");
      showError("uploadStatus",error.message+" Your files are still selected. Select Upload and cast to confirm again, or Add to Up Next.");
    }else if(error.status===409&&error.code!=="client_reload_required"&&!pendingUpload&&!batchFiles){
      showError("uploadStatus",error.message+" Retry when a receiver is available, or select Add to Up Next.");
    }else {
      if(pendingUpload){
        const received=pendingUpload.received,total=pendingUpload.size,complete=received===total;
        transferView(complete?"verify":"transfer",received,total,complete?"Action not confirmed — retry available":"Paused — resume available",pendingUpload.queueOnly);
        showError("uploadStatus",error.message+(complete?" Select Retry queue / playback request.":" Select Resume to retry."));
      }else showError("uploadStatus",error.message+" Select Continue upload batch to retry.");
    }
  }
  finally{finishUpload()}
});
$("pauseUpload").addEventListener("click",()=>{
  if(!uploading||!pendingUpload||cancelUpload)return;
  // Abort only the current HTTP chunk; the durable server offset remains
  // authoritative, and Resume performs a fresh status GET before sending.
  pauseRequested=true;
  activeUploadController?.abort();
  $("pauseUpload").disabled=true;
  showError("uploadStatus","Transfer paused. Select Resume to continue from the saved position.");
});
// Smart Upload is storage-only; never fall through to the room uploader.
let smartTransfer=null,smartRunning=false,smartPaused=false;
function resetSmartUpload(){
  smartTransfer=null;smartPaused=true;
  $("smartUploadFiles").value="";
  $("smartUploadProgress").value=0;
  $("smartUploadStatus").textContent="Choose video or audio files to store without playing.";
  syncSmartUpload();
}
function syncSmartUpload(){
  const files=$("smartUploadFiles"),button=$("smartUploadStart");
  files.disabled=smartRunning||!!smartTransfer;
  button.disabled=smartRunning||(!smartTransfer&&!files.files.length);
  button.textContent=smartTransfer?"Resume / retry":"Smart Upload";
  $("smartUploadPause").hidden=!smartRunning;
  $("smartUploadForget").hidden=smartRunning||!smartTransfer;
}
async function smartUploadRun(){
  if(smartRunning||uploading||pendingUpload||batchFiles||!csrf||stalePage){
    showError("smartUploadStatus","Finish the existing transfer or reconnect first.");return;
  }
  const files=Array.from($("smartUploadFiles").files),session=csrf;
  if(!smartTransfer){
    if(!files.length)return;
    if(files.some(f=>!validUploadProgress(0,f.size)||!/\.(mp4|m4v|mkv|mov|avi|webm|ts|mpeg|mpg|wmv|mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(f.name))){
      showError("smartUploadStatus","Choose non-empty supported video or audio files.");return;
    }
    smartTransfer={files,index:0,id:null,digest:null,session};
  }
  const job=smartTransfer,json={"Content-Type":"application/json"};
  if(job.session!==session){resetSmartUpload();return}
  const current=()=>smartTransfer===job&&csrf===session&&!stalePage;
  const check=()=>{if(!current()||smartPaused)throw Error("Smart Upload paused. Reconnect or resume.")};
  const say=text=>{if(current())showError("smartUploadStatus",text)};
  const request=async(method,path,body,headers)=>{
    check();const data=await uploadRequest(method,path,body,headers);check();return data;
  };
  smartRunning=uploading=true;smartPaused=false;syncSmartUpload();updateUploadControls();
  try{
    // Old hosts ignored unknown upload intent fields. Require positive API evidence first.
    const spec=await request("GET","/api/openapi.json");
    const props=spec?.components?.schemas?.UploadStart?.properties;
    if(props?.storage_only?.type!=="boolean"||props?.expected_sha256?.type!=="string")
      throw Error("Smart Upload needs the storage-only host update. No files sent.");
    while(job.index<job.files.length){
      const file=job.files[job.index],label=(job.index+1)+"/"+job.files.length+" · "+file.name;
      if(!job.digest){
        const sha=scSha256(),step=1024*1024;
        for(let at=0;at<file.size;at+=step){
          check();const end=Math.min(at+step,file.size),bytes=new Uint8Array(await file.slice(at,end).arrayBuffer());
          check();if(bytes.length!==end-at)throw Error("File changed while hashing");
          sha.update(bytes);say(label+" · identifying "+Math.floor(end*100/file.size)+"%");
          await new Promise(resolve=>setTimeout(resolve,0));
        }
        job.digest=sha.hex();check();
      }
      let state;
      if(!job.id){
        state=await request("POST","/api/uploads",JSON.stringify({name:file.name,size:file.size,storage_only:true,expected_sha256:job.digest}),json);
        if(state.storage_only!==true||typeof state.id!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(state.id))
          throw Error("Host did not reserve storage-only media. Nothing will be queued or cast.");
        job.id=state.id;
      }
      const path="/api/uploads/"+job.id;
      state=await request("GET",path);
      const valid=s=>s.storage_only===true&&s.id===job.id&&s.size===file.size&&validUploadProgress(s.received,file.size)&&s.ready_to_cast===false;
      const stored=s=>valid(s)&&s.received===file.size&&s.committed===file.size&&s.complete===true&&s.receipt_saved===true&&s.dispatch_state==="stored";
      if(!valid(state)||!validUploadChunkSize(state.chunk_size))throw Error("Storage-only reservation not confirmed");
      let chunk=initialUploadChunkSize(state.chunk_size),limit=state.chunk_size;
      while(state.received<file.size){
        const offset=state.received,end=Math.min(offset+chunk,file.size),started=performance.now();
        state=await request("PUT",path,file.slice(offset,end),{"Content-Type":"application/octet-stream","Content-Range":`bytes ${offset}-${end-1}/${file.size}`});
        if(state.received!==end||state.size!==file.size||state.ready_to_cast!==false)throw Error("Unexpected upload acknowledgement. Resume to check host progress.");
        chunk=nextUploadChunkSize(chunk,end-offset,Math.max(1,performance.now()-started),limit);
        $("smartUploadProgress").value=end*100/file.size;
        say(label+" · "+fileUnits(end)+" received · "+fileUnits(Math.min(end,Math.max(0,Number(state.committed)||0)))+" durable");
      }
      state=await request("GET",path);
      if(!valid(state)||state.received!==file.size)throw Error("Host has not confirmed all bytes");
      if(!stored(state)){
        say(label+" · verifying and storing…");
        const receipt=await request("POST",path+"/complete",JSON.stringify({storage_only:true}),json);
        if(receipt.storage_only!==true||receipt.receipt_saved!==true||receipt.dispatch_state!=="stored")throw Error("Durable storage receipt not confirmed");
        state=await request("GET",path);
        if(!stored(state))throw Error("Durable storage receipt not confirmed");
      }
      $("smartUploadProgress").value=100;
      job.index++;job.id=null;job.digest=null;
      window.dispatchEvent(new Event("sc-smart-upload-stored"));
    }
    say(job.files.length+" file(s) verified and stored on this SmoothCast computer. Queue and TV unchanged.");
    smartTransfer=null;$("smartUploadFiles").value="";
  }catch(error){say((error.message||"Smart Upload interrupted")+" · Retry to check the saved position.")}
  finally{
    smartRunning=uploading=false;syncSmartUpload();
    if(csrf)updateUploadControls();else loginButton.disabled=false;
  }
}
$("smartUploadFiles").addEventListener("change",()=>{
  $("smartUploadProgress").value=0;showError("smartUploadStatus",$("smartUploadFiles").files.length+" file(s) selected. Review, then Smart Upload.");syncSmartUpload();
});
$("smartUploadStart").addEventListener("click",()=>void smartUploadRun());
$("smartUploadPause").addEventListener("click",()=>{smartPaused=true;activeUploadController?.abort()});
$("smartUploadForget").addEventListener("click",()=>{resetSmartUpload();showError("smartUploadStatus","Selection cleared. Any incomplete bytes remain subject to host retention.")});
$("smartUploadBox").addEventListener("dragover",event=>{
  if(event.dataTransfer?.types?.includes("Files")){event.preventDefault();event.dataTransfer.dropEffect=smartRunning||smartTransfer?"none":"copy"}
});
$("smartUploadBox").addEventListener("drop",event=>{
  if(!event.dataTransfer?.files?.length)return;
  event.preventDefault();event.stopPropagation();
  if(smartRunning||smartTransfer)return;
  try{$("smartUploadFiles").files=event.dataTransfer.files;$("smartUploadFiles").dispatchEvent(new Event("change"))}
  catch(_){showError("smartUploadStatus","Use Choose files to select media.")}
});
const uploadPanel=$("uploadCard");
const queuePanel=$("queuePanel");
function canDropQueueFiles(event){
  return !uploading&&!pendingUpload&&!batchFiles&&event.dataTransfer?.types?.includes("Files");
}
queuePanel?.addEventListener("dragover",event=>{
  if(uploadPanel.contains(event.target)||!canDropQueueFiles(event))return;
  event.preventDefault();event.dataTransfer.dropEffect="copy";
  queuePanel.classList.add("drop-active");
});
queuePanel?.addEventListener("dragleave",event=>{
  if(!queuePanel.contains(event.relatedTarget))queuePanel.classList.remove("drop-active");
});
queuePanel?.addEventListener("drop",event=>{
  queuePanel.classList.remove("drop-active");
  if(uploadPanel.contains(event.target)||!event.dataTransfer?.files?.length)return;
  event.preventDefault();
  if(!canDropQueueFiles(event)){
    $("queueFeedback").textContent="Finish or cancel your existing transfer before adding more files.";
    return;
  }
  selectQueueFiles(event.dataTransfer.files,text=>{$("queueFeedback").textContent=text});
});
// Selects dropped files for review into Up Next; never uploads or casts by itself.
function selectQueueFiles(files,say){
  try{
    quickCastIntent=false;
    $("uploadQueue").checked=true;
    $("videoFile").files=files;
    $("videoFile").dispatchEvent(new Event("change"));
    say("Files selected. Review and choose Upload and add.");
    uploadPanel.scrollIntoView({block:"nearest"});
    $("uploadButton").focus({preventScroll:true});
  }catch(_){say("Use Choose files to select media in this browser.")}
}
uploadPanel.addEventListener("dragover",event=>{
  if(!canDropQueueFiles(event))return;
  event.preventDefault();event.dataTransfer.dropEffect="copy";
  uploadPanel.classList.add("drop-active");
});
uploadPanel.addEventListener("dragleave",event=>{
  if(!uploadPanel.contains(event.relatedTarget))uploadPanel.classList.remove("drop-active");
});
uploadPanel.addEventListener("drop",event=>{
  uploadPanel.classList.remove("drop-active");
  if(!event.dataTransfer?.files?.length)return;
  event.preventDefault();
  if(!canDropQueueFiles(event)){
    showError("uploadStatus","Finish or cancel your existing transfer before adding files.");
    return;
  }
  selectQueueFiles(event.dataTransfer.files,text=>showError("uploadStatus",text));
});
// A file dropped anywhere else would make the browser open it and leave the room
// (#3367). Keep the page, and send joined guests' files to the Up Next review.
// A native file input (e.g. the host import picker) keeps its own drop behaviour.
function fileDrag(event){return !!event.dataTransfer?.types?.includes("Files")&&!event.target?.closest?.('input[type="file"]')}
function roomAcceptsDrops(){return !!csrf&&!uploadPanel.hidden}
window.addEventListener("dragover",event=>{
  if(event.defaultPrevented||!fileDrag(event))return;
  event.preventDefault();
  event.dataTransfer.dropEffect=roomAcceptsDrops()&&canDropQueueFiles(event)?"copy":"none";
});
window.addEventListener("drop",event=>{
  if(event.defaultPrevented||!fileDrag(event))return;
  event.preventDefault();
  if(!roomAcceptsDrops()||!event.dataTransfer.files?.length)return;
  location.hash="#uploadCard";
  if(!canDropQueueFiles(event)){showError("uploadStatus","Finish or cancel your existing transfer before adding more files.");return}
  selectQueueFiles(event.dataTransfer.files,text=>showError("uploadStatus",text));
});
$("uploadQueue").addEventListener("change",updateUploadControls);
$("videoFile").addEventListener("change",()=>{
  const file=$("videoFile").files[0],quick=quickCastIntent;quickCastIntent=false;
  // #4000 ruling 3: read the first few lengths now, so the upload never waits on a header.
  for(const picked of Array.from($("videoFile").files).slice(0,3))void lengthFor(picked);
  if(quick&&file){
    if($("videoFile").files.length!==1||/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif)$/i.test(file.name)){
      $("uploadQueue").checked=true;updateUploadControls();
      showError("uploadStatus","Choose one video for Cast Now. Audio and batches can be added to Up Next.");return;
    }
    $("uploadQueue").checked=false;
  }
  updateUploadControls();
  setLocalUploads($("videoFile").files);
  if(file){
    if(pendingUpload)transferView("transfer",pendingUpload.received,pendingUpload.size,"Resumable",pendingUpload.queueOnly);
    else transferView("choose",0,file.size,($("videoFile").files.length>1?$("videoFile").files.length+" files":"Ready"));
  }
  if(quick&&file&&!$("uploadButton").disabled)$("uploadButton").click();
});
$("cancelUpload").addEventListener("click",async()=>{
  cancelUpload=true;if(activeUploadController)activeUploadController.abort();$("cancelUpload").disabled=true;showError("uploadStatus","Cancelling upload…");if(uploading)return;
  uploading=true;updateUploadControls();try{await discardUpload()}catch(error){showError("uploadStatus",error.message);const f=$("queueFeedback");if(f)f.textContent=error.message}
  finally{finishUpload()}
});
async function checkUnjoinedBuild(){
  // A tab may already have lost its session before the update completed.
  if(csrf||stalePage||document.hidden)return;
  try{
    const r=await fetch("/api/config",{credentials:"same-origin",cache:"no-store"});
    if(r.ok&&!document.hidden)reloadForChangedBuild(await r.json());
  }catch(_){} // Offline is not evidence of a new build.
}
document.addEventListener("visibilitychange",()=>{
  void syncRemoteWakeLock();
  if(document.hidden){stopPlayhead();clearTimeout(statusTimer);statusRequest?.abort("superseded");roomEvents.stop();return}
  statusFailures=0;
  if(csrf&&!stalePage){
    // Healthy short tab switches stay instant; long-hidden tabs validate before paint.
    if(!lastRoomStatusAt||Date.now()-lastRoomStatusAt>15000)window.scBootShow?.();
    paintPlayhead();schedulePlayhead();
  }
  if(!csrf){if(window.scBootPending?.())window.scRetrySession?.();else void checkUnjoinedBuild()}
  refresh();
});
window.addEventListener("online",()=>{statusFailures=0;if(!csrf&&window.scBootPending?.())window.scRetrySession?.();else refresh()});
$("scBootRetry")?.addEventListener("click",()=>{
  statusFailures=0;
  if(csrf&&!stalePage)refresh();
  else if(!stalePage)window.scRetrySession?.();
  else window.scReloadAfterUpdate?.();
});

const MEDIA={audio:null,bound:false};
function lockControlsOn(){try{return localStorage.getItem("sc_lockscreen")!=="0"}catch(_){return true}}
function mediaSupported(){return typeof navigator!=="undefined"&&"mediaSession" in navigator&&typeof MediaMetadata==="function"}
function bindMediaSession(){
  if(MEDIA.bound)return;MEDIA.bound=true;
  const ms=navigator.mediaSession,state=()=>shortcutState||{};
  const set=(name,fn)=>{try{ms.setActionHandler(name,fn)}catch(_){}};
  // An external cast allows only what its receiver reports (#2076).
  const ok=a=>{if(!csrf||stalePage||!lockControlsOn()||window.scLocalPreview?.active())return false;const s=state();if(s.active===false||!["PLAYING","PAUSED","BUFFERING"].includes(s.state))return false;return !s.external_view||(a==="play_pause"?!!s.can_play_pause:a==="seek"?!!s.can_seek:false)};
  set("play",()=>{if(ok("play_pause")&&state().state!=="PLAYING")act("play_pause")});
  set("pause",()=>{if(ok("play_pause")&&state().state==="PLAYING")act("play_pause")});
  set("nexttrack",()=>{if(ok("next"))act("next")});
  set("previoustrack",()=>{if(ok("previous"))act("previous")});
  set("seekto",d=>{if(ok("seek")&&d&&Number.isFinite(d.seekTime))act("seek",Math.max(0,d.seekTime))});
  set("seekbackward",d=>{if(ok("seek"))act("seek",Math.max(0,(Number(state().position)||0)-((d&&d.seekOffset)||10)))});
  set("seekforward",d=>{if(ok("seek"))act("seek",(Number(state().position)||0)+((d&&d.seekOffset)||10))});
}
window.addEventListener("sc-local-preview-change",()=>{if(csrf&&!stalePage)syncMediaSession(shortcutState)});
function mediaAudio(){
  if(!MEDIA.audio){const a=new Audio();a.setAttribute("disableremoteplayback","");a.src="/silence.wav";a.loop=true;a.volume=0.0001;a.setAttribute("aria-hidden","true");MEDIA.audio=a}
  return MEDIA.audio;
}
function syncMediaSession(s){
  if(!mediaSupported()||!lockControlsOn()||!s)return;
  const ms=navigator.mediaSession,playing=s.state==="PLAYING";
  if(window.scLocalPreview?.active()){if(MEDIA.audio)MEDIA.audio.pause();ms.playbackState="none";ms.metadata=null;return}
  const active=playing||s.state==="PAUSED"||s.state==="BUFFERING";
  if(!s.title||!active){
    ms.playbackState="none";if(MEDIA.audio)MEDIA.audio.pause();return;
  }
  bindMediaSession();
  const a=mediaAudio();
  if(a.paused){const p=a.play();if(p&&p.catch)p.catch(()=>{})}
  try{ms.metadata=new MediaMetadata({title:String(s.title),artist:String(s.artist||""),album:s.receiver?"SmoothCast - "+s.receiver:"SmoothCast"})}catch(_){}
  ms.playbackState=playing?"playing":"paused";
  const duration=Number(s.duration)||0,position=projectPosition(s,s.snapshot_age_ms,0);
  const rate=typeof s.rate==="number"&&Number.isFinite(s.rate)&&s.rate>=0.05&&s.rate<=4?s.rate:1;
  if(duration>0&&Number.isFinite(duration)){try{ms.setPositionState({duration,position:Math.min(Math.max(0,position),duration),playbackRate:rate})}catch(_){}}
}
(()=>{
  const box=$("lockControls");if(!box)return;
  box.checked=lockControlsOn();
  box.addEventListener("change",()=>{
    try{localStorage.setItem("sc_lockscreen",box.checked?"1":"0")}catch(_){}
    if(!box.checked){if(MEDIA.audio)MEDIA.audio.pause();if(mediaSupported())navigator.mediaSession.playbackState="none"}
    else syncMediaSession(shortcutState);
  });
})();

(()=>{
  const input=$("findInput"),out=$("findResults"),status=$("findStatus");
  const empty=$("findEmpty"),reset=$("findReset");
  if(!input||!out||!status)return;
  let timer=null,source=null,controller=null,searchGeneration=0;
  let localHit=false,localReceived=false;
  const clock=s=>{s=Math.round(Number(s)||0);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s%60).padStart(2,"0")};
  const LABELS={films:"Films",shows:"Shows",artists:"Artists",albums:"Albums",songs:"Songs",other:"Other"};
  function where(copies){
    const list=copies||[];if(!list.length)return"Availability unknown";
    const online=list.filter(c=>c.online),names=c=>c.origin==="local"?"This computer":(c.origin_name||"Another computer");
    if(!online.length)return names(list[0])+" is offline"+(list[0].last_seen?" - last seen "+new Date(list[0].last_seen*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"}):"");
    return"On "+online.map(names).join(" - also on ");
  }
  function item(it,type){
    const li=document.createElement("li");li.className="queue-item";
    const text=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
    title.textContent=it.title||it.name||"Untitled";meta.className="muted";
    if(type==="artists"||type==="albums"){
      meta.textContent=(it.artist?it.artist+" - ":"")+it.count+" "+(it.count===1?"song":"songs");
      text.append(title,meta);li.append(text);
      const go=document.createElement("button");go.className="tiny secondary";go.type="button";go.textContent="Show";
      go.addEventListener("click",()=>{input.value=(type==="artists"?"artist:":"album:")+JSON.stringify(it.name);input.dispatchEvent(new Event("input"));run()});
      const a=document.createElement("div");a.className="queue-actions";a.append(go);li.append(a);return li;
    }
    if(type==="shows"){
      meta.textContent=it.count+" episode"+(it.count===1?"":"s");text.append(title,meta);li.append(text);return li;
    }
    const bits=[it.year,it.artist,it.album,it.duration?clock(it.duration):""].filter(Boolean);
    meta.textContent=bits.join(" - ");
    const where_=document.createElement("div");where_.className="muted find-availability";where_.textContent=where(it.copies);
    text.append(title,meta,where_);li.append(text);
    const feedback=document.createElement("p");feedback.className="field-hint";feedback.setAttribute("role","status");text.append(feedback);
    const add=document.createElement("button");add.className="tiny";add.type="button";add.textContent="Add to Up Next";add.setAttribute("aria-label","Add "+(it.title||it.name||"media")+" to Up Next");
    if(!(it.copies||[]).some(c=>c.online)){add.disabled=true;add.title="Its computer is offline"}
    add.addEventListener("click",async()=>{
      if(add.disabled)return;
      add.disabled=true;feedback.textContent="Submitting request…";
      const session=csrf;
      try{
        const d=await post("/api/action",{action:"queue_add_key",key:it.id,queue_revision:queueRevision,
          queue_command_id:"qa"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
        if(csrf!==session)return;
        // A remote copy may still be transferring. Acknowledgement is not queue confirmation.
        feedback.textContent=d.message||"Request accepted; check Up Next for confirmation.";
        add.textContent=d.message==="Added to the queue."?"Added":"Requested";
        void refresh();
      }catch(err){if(csrf===session){feedback.textContent=err.message||"Could not add media. Retry.";add.disabled=false;void refresh()}}
    });
    const play=document.createElement("button");play.className="tiny";play.type="button";play.textContent="Play";play.setAttribute("aria-label","Play "+(it.title||it.name||"media")+" now");
    if(!(it.copies||[]).some(c=>c.online)){play.disabled=true;play.title="Its computer is offline"}
    play.addEventListener("click",async()=>{
      if(play.disabled)return;
      play.disabled=true;feedback.textContent="Submitting request…";
      const session=csrf;
      try{
        const d=await post("/api/action",{action:"play_key",key:it.id,queue_revision:queueRevision,
          queue_command_id:"pk"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
        if(csrf!==session)return;
        feedback.textContent=d.message||"Playback requested; waiting for the room receiver.";
        void refresh();
      }catch(err){if(csrf===session){feedback.textContent=err.message||"Could not play media. Retry.";void refresh()}}
      finally{if(csrf===session&&(it.copies||[]).some(c=>c.online))play.disabled=false}
    });
    const a=document.createElement("div");a.className="queue-actions";a.append(play,add);li.append(a);return li;
  }
  function render(d){
    out.replaceChildren();let n=0;
    localReceived=true;localHit=false;
    for(const g of d.groups||[]){
      const h=document.createElement("h3");h.textContent=LABELS[g.type]||g.type;
      const ul=document.createElement("ul");ul.setAttribute("aria-label",h.textContent);ul.className="find-list";
      for(const it of g.items||[]){
        if(availableOnly&&g.type!=="artists"&&g.type!=="albums"&&g.type!=="shows"&&!(it.copies||[]).some(c=>c.online))continue;
        ul.append(item(it,g.type));n++;
        if(["artists","albums","shows"].includes(g.type)||(it.copies||[]).some(c=>c.online))localHit=true}
      if(ul.children.length)out.append(h,ul);
    }
    const pending=(d.pending_origins||[]).length;
    status.textContent=n?n+(n===1?" result":" results")+(pending?" - still checking "+pending+(pending===1?" computer":" computers"):""):
      (pending?"Still checking "+pending+(pending===1?" computer":" computers")+"…":availableOnly?"No currently available matches. Turn off Available now to see offline media.":input.value.trim()?"No shared library matches "+JSON.stringify(input.value.trim())+". Try another title or search YouTube.":"No shared media matches this filter.");
  }
  function stop(){searchGeneration++;if(source){source.close();source=null}if(controller){controller.abort();controller=null}}
  async function run(external=false){
    clearTimeout(timer);stop();const typed=input.value.trim();
    const generation=searchGeneration,session=csrf;
    localHit=false;localReceived=false;
    const current=()=>generation===searchGeneration&&csrf===session;
    let cascadeStarted=false;
    const complete=()=>{
      if(!cascadeStarted&&external&&current()&&!kind&&!availableOnly&&typed.length>=3&&
         !/[\w-]+:/.test(typed)&&input.value.trim()===typed){
        cascadeStarted=true;input.dispatchEvent(new Event(localHit?"sc-local-hit":"sc-local-miss"));
      }
    };
    if(!session)return;
    if(reset)reset.hidden=!kind&&!availableOnly;
    if(empty)empty.hidden=Boolean(typed||kind);
    if(!typed&&!kind){out.replaceChildren();status.textContent=availableOnly?"Choose a media type or enter a search term to filter available media.":"";return}
    const q=(typed+(kind?" kind:"+kind:"")).trim();
    const url="/api/search"+(typeof EventSource==="function"?"/stream":"")+"?q="+encodeURIComponent(q);
    out.replaceChildren();status.textContent="Searching shared libraries…";
    if(typeof EventSource==="function"){
      const stream=new EventSource(url);source=stream;
      const accept=e=>{if(!current()||source!==stream)return;try{render(JSON.parse(e.data))}catch(_){status.textContent="Search update could not be read.";complete();stop()}};
      stream.addEventListener("results",accept);
      stream.addEventListener("more",accept);
      stream.addEventListener("done",()=>{if(current()&&source===stream){complete();stop()}});
      stream.onerror=()=>{if(current()&&source===stream){status.textContent="Search connection interrupted. Change the query or filter to retry.";complete();stop()}};
      return;
    }
    const request=new AbortController();controller=request;
    try{const r=await fetch(url,{credentials:"same-origin",signal:request.signal});const d=await r.json();if(!current()||request.signal.aborted)return;if(!r.ok)throw Error(d.error||"Search failed");render(d);complete()}
    catch(err){if(current()&&err.name!=="AbortError"){status.textContent=err.message;complete()}}
    finally{if(controller===request)controller=null}
  }

  let kind="",availableOnly=false;
  // #2070: the same kind chip filters loaded torrent groups too, without a new external query.
  const announceKind=()=>input.dispatchEvent(new CustomEvent("sc-find-kind",{detail:kind}));
  for(const chip of document.querySelectorAll("#findChips button")){
    chip.addEventListener("click",()=>{
      if(chip.dataset.available){availableOnly=!availableOnly;chip.setAttribute("aria-pressed",String(availableOnly))}
      else{const on=kind!==chip.dataset.kind;kind=on?chip.dataset.kind:"";
        for(const other of document.querySelectorAll("#findChips button[data-kind]"))other.setAttribute("aria-pressed",String(other.dataset.kind===kind));
        announceKind()}
      run();
    });
  }
  const lib=$("libraries"),body=$("libBody");
  const form=$("findForm"),clear=$("findClear");
  if(form)form.addEventListener("submit",event=>{event.preventDefault();input.dispatchEvent(new Event("sc-find-submit"));run(true)});
  function resetFilters(){kind="";availableOnly=false;for(const chip of document.querySelectorAll("#findChips button"))chip.setAttribute("aria-pressed","false");announceKind()}
  if(reset)reset.addEventListener("click",()=>{resetFilters();run()});
  if(clear)clear.addEventListener("click",()=>{resetFilters();input.value="";input.dispatchEvent(new Event("input"));run();input.focus()});
  // Every link to the folder browser opens it (Find's own and Media's, #3584). Focus moves to it
  // after the room router has shown Find, because a link in another pane is hidden by then.
  for(const link of document.querySelectorAll('a[href="#libraries"]'))link.addEventListener("click",()=>{lib.open=true});
  window.addEventListener("hashchange",()=>{if(location.hash==="#libraries"){lib.open=true;
    setTimeout(()=>lib.querySelector("summary")?.focus({preventScroll:true}),0)}});
  let libLoaded=false,libraryGeneration=0,libraryBusy=false;
  const libStatus=$("libStatus"),libRefresh=$("libRefresh");
  const libraryStatus=message=>{if(libStatus)libStatus.textContent=message};
  const crumb=(parts)=>{const p=document.createElement("p");p.className="muted";p.textContent=parts.join(" / ");return p};
  async function getJSON(url){const r=await fetch(url,{credentials:"same-origin"});const d=await r.json();if(!r.ok)throw Error(d.error||FAILED_REQUEST_COPY);return d}
  function showOrigins(d){
    body.replaceChildren();
    if(!(d.origins||[]).some(o=>(o.folders||[]).length)){body.textContent="No computers are sharing a library yet. Add one in SmoothCast, Preferences, Library.";return}
    for(const o of d.origins){
      if(!(o.folders||[]).length)continue;
      const h=document.createElement("h3");h.textContent=o.name+(o.online?"":" (offline)");body.append(h);
      const ul=document.createElement("ul");ul.className="find-list";
      for(const f of o.folders){
        const li=document.createElement("li");li.className="queue-item";
        const t=document.createElement("div"),s=document.createElement("strong"),m=document.createElement("div");
        s.textContent=f.label;m.className="muted";m.textContent=f.count+(f.count===1?" item":" items");t.append(s,m);
        const a=document.createElement("div");a.className="queue-actions";
        const b=document.createElement("button");b.type="button";b.className="tiny";b.textContent="Browse";
        b.addEventListener("click",()=>browse(o.id,o.name,f.label,""));a.append(b);li.append(t,a);ul.append(li);
      }
      body.append(ul);
    }
  }
  async function browse(origin,name,folder,path,cursor){
    if(cursor&&libraryBusy)return;
    const generation=++libraryGeneration,session=csrf;
    if(!session)return;
    const current=()=>generation===libraryGeneration&&csrf===session;
    libraryBusy=true;libraryStatus(cursor?"Loading more media…":"Opening shared folder…");
    try{
      const url="/api/libraries/"+encodeURIComponent(origin)+"/"+encodeURIComponent(folder)+"?path="+encodeURIComponent(path)+(cursor?"&cursor="+encodeURIComponent(cursor):"");
      const d=await getJSON(url);
      if(!current())return;
      if(!cursor)body.replaceChildren();
      else{const old=body.querySelector(".more");if(old)old.remove()}
      if(!cursor){
        const back=document.createElement("button");back.type="button";back.className="tiny secondary";
        back.textContent=path?"Up":"All libraries";
        back.addEventListener("click",()=>{if(!path)showAll();else browse(origin,name,folder,path.split("/").slice(0,-1).join("/"))});
        body.append(back,crumb([name,folder,...(path?path.split("/"):[])]));
      }
      const ul=document.createElement("ul");ul.className="find-list";
      for(const dir of d.dirs||[]){
        const li=document.createElement("li");li.className="queue-item";
        const t=document.createElement("div"),s=document.createElement("strong"),m=document.createElement("div");
        s.textContent=dir.name;m.className="muted";m.textContent=dir.count+(dir.count===1?" item":" items");t.append(s,m);
        const a=document.createElement("div");a.className="queue-actions";
        const b=document.createElement("button");b.type="button";b.className="tiny secondary";b.textContent="Open";
        b.addEventListener("click",()=>browse(origin,name,folder,(path?path+"/":"")+dir.name));a.append(b);li.append(t,a);ul.append(li);
      }
      for(const it of d.items||[])ul.append(item(it,"songs"));
      body.append(ul);
      if(d.next){const more=document.createElement("button");more.type="button";more.className="tiny more";more.textContent="Load more";
        more.addEventListener("click",()=>browse(origin,name,folder,path,d.next));body.append(more)}
      libraryStatus(!(d.dirs||[]).length&&!(d.items||[]).length&&!cursor?"No media in this folder.":"");
    }catch(err){if(current())libraryStatus(err.message||"Could not open this folder.")}
    finally{if(generation===libraryGeneration)libraryBusy=false}
  }
  async function showAll(){
    const generation=++libraryGeneration,session=csrf;
    if(!session)return;
    const current=()=>generation===libraryGeneration&&csrf===session;
    libraryBusy=true;libraryStatus("Refreshing shared libraries…");
    try{const d=await getJSON("/api/libraries");if(current()){showOrigins(d);libLoaded=true;libraryStatus("")}}
    catch(err){if(current()){libLoaded=false;libraryStatus(err.message||"Could not load libraries.")}}
    finally{if(generation===libraryGeneration)libraryBusy=false}
  }
  if(libRefresh)libRefresh.addEventListener("click",showAll);
  lib.addEventListener("toggle",()=>{if(lib.open&&!libLoaded)showAll()});
  input.addEventListener("input",()=>{clearTimeout(timer);stop();out.replaceChildren();if(empty)empty.hidden=Boolean(input.value.trim()||kind);status.textContent="";timer=setTimeout(run,120)});
})();
(()=>{
  const input=$("findInput"),search=$("youtubeSearch"),panel=$("youtubeResultsPanel"),
    status=$("youtubeSearchStatus"),out=$("youtubeResults"),consent=$("youtubeAuthorised");
  if(!input||!search||!panel||!status||!out||!consent)return;
  let generation=0,pending=null;
  function invalidate(){
    generation++;pending=null;panel.hidden=true;out.replaceChildren();consent.checked=false;
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("sc-find-submit",invalidate);
  function request(automatic=false){
    const q=input.value.trim(),session=csrf;
    if(!session)return;
    panel.hidden=false;out.replaceChildren();consent.checked=false;
    const current=++generation;
    pending=null;
    if(!q){status.textContent="Type something to search on YouTube.";input.focus();return}
    if(!(linkCapabilities.youtube_search??linkCapabilities.youtube)){
      status.textContent=$("youtubeAvailability").textContent;
      if(automatic)input.dispatchEvent(new Event("sc-youtube-miss"));
      return;
    }
    pending={q,session,current,automatic};
    status.textContent=youtubeSearchBusy?"Waiting for the previous YouTube search…":"Searching YouTube…";
    void drain();
  }
  async function drain(){
    if(youtubeSearchBusy||!pending)return;
    const {q,session,current,automatic}=pending;pending=null;
    youtubeSearchBusy=true;updateLinkControls();
    status.textContent="Searching YouTube…";
    let hit=false;
    try{
      const response=await post("/api/search/youtube",{q});
      if(current!==generation||csrf!==session)return;
      const results=Array.isArray(response.results)?response.results.slice(0,10):[];
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^[A-Za-z0-9_-]{11}$/.test(result.id))continue;
        const row=document.createElement("li");row.className="queue-item";
        const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
        title.textContent=result.title||"YouTube video";meta.className="muted";
        meta.textContent=[result.channel,Number.isFinite(result.duration)&&result.duration>0?clock(result.duration):""].filter(Boolean).join(" · ");
        info.append(title,meta);
        const actions=document.createElement("div");actions.className="queue-actions";
        const add=document.createElement("button");add.className="tiny";add.type="button";add.textContent="Add to queue";
        add.setAttribute("aria-label","Add "+title.textContent+" to Up Next");
        const request_id="yt-"+Date.now()+"-"+Math.random().toString(36).slice(2);
        add.addEventListener("click",async()=>{
          if(add.disabled||current!==generation||csrf!==session)return;
          if(!linkCapabilities.youtube){status.textContent="No eligible YouTube download worker is currently available.";return}
          if(linkStorageAvailable===false){status.textContent="Download storage is unavailable. Ask the host to check it and restart the room. Your search results are preserved.";return}
          if(!consent.checked){status.textContent="Confirm that you are authorised to download this media.";consent.focus();return}
          add.disabled=true;add.textContent="Submitting…";
          try{
            const receipt=await post("/api/link-jobs",{url:"https://www.youtube.com/watch?v="+result.id,request_id,authorised:true});
            add.textContent="Download requested";
            if(current===generation&&csrf===session)status.textContent=receipt.message||"Download accepted; follow its progress in Queue.";
            void refresh();
          }catch(err){
            if(current===generation&&csrf===session)status.textContent=err.message;
            add.disabled=false;add.textContent="Retry add to Up Next";
          }
        });
        actions.append(add);row.append(info,actions);out.append(row);
      }
      hit=out.children.length>0;
      status.textContent=hit?out.children.length+" YouTube results. Choose a video to download.":"No YouTube videos found.";
    }catch(err){if(current===generation&&csrf===session)status.textContent=err.message||"YouTube search unavailable."}
    finally{
      youtubeSearchBusy=false;updateLinkControls();
      if(automatic&&current===generation&&csrf===session&&input.value.trim()===q)
        input.dispatchEvent(new Event(hit?"sc-youtube-hit":"sc-youtube-miss"));
      if(pending)void drain();
    }
  }
  search.addEventListener("click",()=>request());
  input.addEventListener("sc-local-miss",()=>request(true));
  input.addEventListener("sc-local-hit",()=>request(true));
})();
(()=>{
  const input=$("findInput"),button=$("magnetSearch"),auto=$("magnetAuto"),panel=$("magnetResultsPanel"),
    status=$("magnetSearchStatus"),out=$("magnetResults"),consent=$("magnetAuthorised");
  if(!input||!button||!auto||!panel||!status||!out||!consent)return;
  let generation=0,busy=false,pending=null,lastAutomatic=null,lastRequested=null;
  // #2070: rows keyed by validated infohash, so a repeat search for the shown query
  // updates seed counts in place (focus, collapse and filter survive) instead of re-rendering.
  const rows=new Map(),groupItems=new Map();let shownQuery="";
  function forget(){rows.clear();groupItems.clear();shownQuery="";staleNote="";out.replaceChildren()}
  function invalidate(){
    generation++;pending=null;lastAutomatic=null;lastRequested=null;panel.hidden=true;forget();consent.checked=false;
  }
  try{auto.checked=localStorage.getItem("sc_magnet_fallback")!=="0"}catch(_){}
  function fallback(){
    if(!auto.checked||!csrf)return;
    const q=input.value.trim();
    if(q.length<3||lastRequested===q||lastAutomatic===q)return;
    lastAutomatic=q;request();
  }
  function request(){
    const q=input.value.trim(),session=csrf;
    if(!session)return;
    if(!linkCapabilities.magnet_search){panel.hidden=false;status.textContent=$("magnetAvailability").textContent;return}
    if(q.length<3){panel.hidden=false;status.textContent="Enter at least three characters.";input.focus();return}
    lastRequested=q;pending={q,session,generation:++generation};
    if(q!==shownQuery)forget();
    consent.checked=false;panel.hidden=false;
    status.textContent=busy?"Waiting for the previous search…":"Searching open torrents…";
    void drain();
  }
  const groupOpen={};
  let kindFilter="",lastStatus="",staleNote="";
  function applyKind(){
    let shown=0;
    for(const group of out.querySelectorAll(".find-group")){
      group.hidden=Boolean(kindFilter)&&group.dataset.kind!==kindFilter;
      if(!group.hidden)shown+=group.querySelectorAll(".queue-item").length;
    }
    const total=out.querySelectorAll(".queue-item").length;
    if(total&&kindFilter)status.textContent=(shown?shown+" of "+total+" open torrents match this filter.":"No open torrents match this filter. Clear it to see all "+total+".")+(staleNote?" "+staleNote:"");
    else if(total&&lastStatus)status.textContent=lastStatus+(staleNote?" "+staleNote:"");
  }
  input.addEventListener("sc-find-kind",event=>{kindFilter=typeof event.detail==="string"?event.detail:"";applyKind()});
  function metaText(result){
    const downloads=Number.isSafeInteger(result.downloads)?result.downloads.toLocaleString()+" Archive downloads":"";
    return [result.source||"Internet Archive",result.creator||"",downloads,(Number.isSafeInteger(result.seeders)&&result.seeders_observed_at?result.seeders+" seeds":"Seeds not measured"),Number.isFinite(result.size)?(result.size/1048576).toFixed(0)+" MiB":""].filter(Boolean).join(" · ");
  }
  // A row stays live while it is still the shown row for this hash and session, so its
  // buttons keep working across in-place count updates and die when the query changes.
  function makeRow(result,session){
    const entry={kind:groupKind(result)},alive=()=>rows.get(result.id)===entry&&csrf===session;
    const row=document.createElement("li");row.className="queue-item";
    const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
    title.textContent=result.title||"Open media";meta.className="muted";
    meta.textContent=metaText(result);
    info.append(title,meta);
    const source=document.createElement("a");
    if(typeof result.archive_id==="string"&&/^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$/.test(result.archive_id)){
      source.href="https://archive.org/details/"+encodeURIComponent(result.archive_id);source.target="_blank";source.rel="noopener noreferrer";source.textContent="Check source and licence";info.append(source);
    }else if(result.source==="WebTorrent · Blender Foundation"){
      source.href="https://webtorrent.io/free-torrents";source.target="_blank";source.rel="noopener noreferrer";source.textContent="Check source and licence";info.append(source);
    }
    const add=document.createElement("button");add.type="button";add.className="tiny";add.textContent="Add to queue";
    const actions=document.createElement("div");actions.className="queue-actions";actions.append(add);
    const copy=document.createElement("button");copy.type="button";copy.className="tiny secondary";copy.textContent="Copy magnet";
    const link=document.createElement("input");link.type="text";link.readOnly=true;link.hidden=true;link.value="magnet:?xt=urn:btih:"+result.id;link.setAttribute("aria-label","Canonical magnet link");
    copy.addEventListener("click",async()=>{
      if(!alive())return;
      try{if(!navigator.clipboard)throw Error("Clipboard unavailable");await navigator.clipboard.writeText(link.value);if(alive())status.textContent="Magnet copied."}
      catch(_){if(alive()){link.hidden=false;link.focus();link.select();status.textContent="Select and copy the magnet link."}}
    });
    actions.append(copy);info.append(link);
    const request_id="magnet-"+Date.now()+"-"+Math.random().toString(36).slice(2);
    add.addEventListener("click",async()=>{
      if(add.disabled||!alive())return;
      if(!linkCapabilities.magnet||linkStorageAvailable===false){status.textContent="No eligible download worker or storage.";return}
      if(!consent.checked){status.textContent="Confirm you have permission to download this media.";consent.focus();return}
      add.disabled=true;add.textContent="Submitting…";
      try{
        const receipt=await post("/api/link-jobs",{url:"magnet:?xt=urn:btih:"+result.id,request_id,authorised:true});
        if(alive()){add.textContent="Download requested";status.textContent=receipt.message||"Download requested; follow Queue."}
        void refresh();
      }catch(err){if(alive()){status.textContent=err.message;add.disabled=false;add.textContent="Retry download"}}
    });
    row.append(info,actions);entry.row=row;entry.meta=meta;entry.title=title;return entry;
  }
  const groupKind=result=>["book","film","music","show"].includes(result.kind)?result.kind:"other";
  async function drain(){
    if(busy||!pending)return;
    const job=pending;pending=null;busy=true;
    const current=()=>job.generation===generation&&csrf===job.session;
    try{
      if(!current())return;
      status.textContent="Searching trusted open-media sources…";
      const response=await post("/api/search/magnets",{q:job.q});
      if(!current())return;
      const seedRank=r=>Number.isSafeInteger(r.seeders)&&r.seeders>=0&&r.seeders_observed_at?r.seeders:-1;
      const results=(Array.isArray(response.results)?response.results.slice(0,8):[]).map((r,i)=>[r,i]).sort((a,b)=>(a[0]&&b[0]?seedRank(b[0])-seedRank(a[0]):0)||a[1]-b[1]).map(x=>x[0]);
      const active=document.activeElement,hadFocus=Boolean(active&&out.contains(active));
      if(job.q!==shownQuery)forget();
      shownQuery=job.q;
      const groups={book:[],film:[],music:[],show:[],other:[]},seen=new Set();
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^[a-f0-9]{40}$/.test(result.id)||seen.has(result.id))continue;
        seen.add(result.id);
        let entry=rows.get(result.id);
        if(entry&&entry.kind!==groupKind(result)){entry.row.remove();entry=null}
        if(entry){entry.meta.textContent=metaText(result);entry.title.textContent=result.title||"Open media"}
        else{entry=makeRow(result,job.session);rows.set(result.id,entry)}
        groups[entry.kind].push(entry.row);
      }
      for(const [id,entry] of rows)if(!seen.has(id)){entry.row.remove();rows.delete(id)}
      const heads={book:"Books",film:"Films",music:"Music",show:"TV Shows",other:"Other"};
      const order=[];
      for(const kind of Object.keys(groups)){
        const kindRows=groups[kind];let group=groupItems.get(kind);
        if(!kindRows.length){if(group){group.item.remove();groupItems.delete(kind)}continue}
        if(!group){
          const item=document.createElement("li"),box=document.createElement("details"),head=document.createElement("summary"),list=document.createElement("ul");
          item.className="find-group";item.dataset.kind=kind;box.open=groupOpen[kind]!==false;list.className="find-list";list.setAttribute("aria-label",heads[kind]);
          head.className="find-group-head";
          box.addEventListener("toggle",()=>{groupOpen[kind]=box.open});
          box.append(head,list);item.append(box);group={item,head,list};groupItems.set(kind,group);
        }
        const label=heads[kind]+" ("+kindRows.length+")";if(group.head.textContent!==label)group.head.textContent=label;
        // Move nodes only when the seed order really changed; moving a focused node blurs it.
        const now=group.list.children;
        if(now.length!==kindRows.length||kindRows.some((row,n)=>now[n]!==row))group.list.append(...kindRows);
        order.push(group.item);
      }
      const placed=out.children;
      if(placed.length!==order.length||order.some((item,n)=>placed[n]!==item))out.append(...order);
      if(hadFocus&&active.isConnected&&document.activeElement!==active)active.focus({preventScroll:true});
      staleNote="";
      const shown=out.querySelectorAll(".queue-item").length;
      status.textContent=lastStatus=shown?shown+" compatible open torrents. Check the licence and "+(linkCapabilities.magnet?"choose a download or copy a magnet.":"copy a magnet; no qualified download worker available."):"No compatible openly licensed torrents found.";
      applyKind();
    }catch(err){
      if(!current())return;
      const message=err.message||"Magnet search unavailable.";
      // Kept rows from the last good search must not pass for fresh counts (#2070).
      if(rows.size&&job.q===shownQuery){staleNote="Seed counts could not be refreshed ("+message+"); the counts shown are from the previous search.";applyKind();if(!status.textContent.includes(staleNote))status.textContent=staleNote}
      else status.textContent=message;
    }
    finally{busy=false;if(pending)void drain()}
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("sc-find-submit",invalidate);
  input.addEventListener("sc-youtube-miss",fallback);
  input.addEventListener("sc-youtube-hit",fallback);
  auto.addEventListener("change",()=>{
    try{localStorage.setItem("sc_magnet_fallback",auto.checked?"1":"0")}catch(_){}
    if(!auto.checked){invalidate();return}
    // Re-enabling auto applies to the next explicit Find; never transmit on toggle.
  });
  button.addEventListener("click",request);
})();
// #591: the Home control is always in the sticky app bar. It returns to the top
// of the room and moves keyboard/screen-reader focus there; the now-playing pill
// mirrors the playback card so the current item is visible from any section.
(()=>{
  const home=$("homeButton"),top=$("roomTop"),pill=$("barNow"),pillTitle=$("barNowTitle");
  const title=$("title"),state=$("state"),dash=$("dashboard");
  if(!home||!top||!pill||!pillTitle||!title||!state||!dash||!home.addEventListener)return;
  let lastNavigatedHash=null;
  function syncRoomBlade(navigate=false){
    const target=$(location.hash.slice(1));
    const owner=target&&dash.contains(target)&&target.closest("#homePanel,#queuePanel,#findPanel,#mediaPanel,#peoplePanel,#screensPanel,#meshPanel,#advancedPanel");
    const blade=owner&&owner.parentElement===dash?owner:null;
    const selected=blade?blade.id:"";
    const previous=dash.getAttribute("data-room-blade")||"";
    if(selected!==previous){
      if(selected)dash.setAttribute("data-room-blade",selected);
      else dash.removeAttribute("data-room-blade");
    }
    for(const link of dash.querySelectorAll(":scope > nav a")){
      if(link.getAttribute("href")==="#"+(selected||"homePanel"))link.setAttribute("aria-current","page");
      else link.removeAttribute("aria-current");
    }
    if(navigate&&!dash.hidden&&lastNavigatedHash!==location.hash){
      lastNavigatedHash=location.hash;
      if(!blade||target===blade)window.scrollTo({top:0,behavior:"auto"});
      else if(target.getClientRects().length)target.scrollIntoView({block:"start",behavior:"auto"});
    }
    if(navigate&&!dash.hidden&&blade&&target){
      if((blade===target||["uploadCard","queuePanel","playback"].includes(target.id))&&!target.contains(document.activeElement)){
        const heading=$(target.id==="queuePanel"?"queueHeading":target.id==="uploadCard"?"uploadHeading":target.id==="playback"?"playbackHeading":selected==="homePanel"?"homeHeading":selected==="findPanel"?"findHeading":selected==="peoplePanel"?"peopleHeading":selected==="screensPanel"?"screensPanelHeading":selected==="meshPanel"?"meshTitle":selected==="advancedPanel"?"roomSettingsHeading":"localLiveHeading");
        if(heading&&heading.focus)heading.focus({preventScroll:true});
      }
    }
  }
  window.scBootRoute=()=>{
    if(location.hash&&!dash.hidden)syncRoomBlade(true);
    window.scRestoreScroll?.();
  };
  window.addEventListener("hashchange",()=>syncRoomBlade(true));
  syncRoomBlade();
  const goHome=event=>{
    event.preventDefault();
    if(location.hash)history.replaceState(null,"",location.pathname+location.search);
    syncRoomBlade();
    lastNavigatedHash=location.hash;
    window.scrollTo({top:0,behavior:"auto"});
    top.focus({preventScroll:true});
  };
  home.addEventListener("click",goHome);
  const logo=$("homeLogo");if(logo&&logo.addEventListener)logo.addEventListener("click",goHome);
  const idle=new Set(["","Nothing playing","—"]);
  function syncPill(){
    const text=(title.textContent||"").trim(),mode=(state.textContent||"").trim();
    const show=!dash.hidden&&!idle.has(text);
    if(pill.hidden===show)pill.hidden=!show;
    if(!show)return;
    if(pillTitle.textContent!==text)pillTitle.textContent=text;
    const paused=!/play|buffer/i.test(mode);
    pill.classList.toggle("paused",paused);
    const label="Now playing: "+text+(mode&&mode!=="—"?" ("+mode+")":"")+". Go to playback controls";
    if(pill.getAttribute("aria-label")!==label)pill.setAttribute("aria-label",label);
  }
  if(typeof MutationObserver!=="function"){syncPill();return}
  const watch=new MutationObserver(syncPill);
  for(const node of [title,state])watch.observe(node,{childList:true,characterData:true,subtree:true});
  watch.observe(dash,{attributes:true,attributeFilter:["hidden"]});
  const routeWatch=new MutationObserver(()=>{
    if(dash.hidden){lastNavigatedHash=null;return}
    syncRoomBlade(!(window.scBootPending&&window.scBootPending()));
  });
  routeWatch.observe(dash,{attributes:true,attributeFilter:["hidden"]});
  syncPill();
})();
// Ticket 592: one live server invitation for the QR, visible address and copy link.
(()=>{
  const img=$("inviteQr"),fallback=$("inviteQrFallback"),link=$("roomLinkText"),copy=$("roomLinkCopy"),hint=$("roomLinkHint");
  if(!img||!fallback||!link||!copy||!hint||!img.addEventListener)return;
  let requested="",loading=false;
  function clearInvite(message){
    requested="";img.hidden=true;img.removeAttribute("src");fallback.hidden=false;
    link.value="";copy.disabled=true;hint.textContent=message;
  }
  img.addEventListener("load",()=>{if(requested){img.hidden=false;fallback.hidden=true}});
  img.addEventListener("error",()=>{requested="";img.hidden=true;img.removeAttribute("src");fallback.hidden=false});
  async function refreshInvite(){
    if(loading||document.hidden)return;
    loading=true;
    const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),5000);
    try{
      const r=await fetch("/join-info.json",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if(!r.ok)throw Error("Invitation unavailable");
      const d=await r.json();
      if(typeof d.url!=="string"||!d.url){clearInvite("No LAN invitation is available on this machine.");return}
      link.value=d.url;copy.disabled=false;window.scNoteRecovery?.({direct_url:d.direct_url||null});
      hint.textContent=d.direct_url&&d.direct_url!==d.url?
        "If the name does not open, use "+d.direct_url+" — no PIN is in the link.":
        "The link contains no PIN or account information.";
      if(requested!==d.url){
        requested=d.url;img.hidden=true;fallback.hidden=false;
        img.src="/join-qr.png?url="+encodeURIComponent(d.url);
      }
    }catch(_){clearInvite("Invitation unavailable. Reconnect to the room and try again.")}
    finally{clearTimeout(deadline);loading=false}
  }
  clearInvite("Checking the current room address…");
  void refreshInvite();
  setInterval(refreshInvite,15000);
  document.addEventListener("visibilitychange",refreshInvite);
  window.addEventListener("online",refreshInvite);
})();
// Move, never clone, the invite so the same QR, link and listeners serve both states.
(function(){
  const dash=$("dashboard"),invite=$("roomInvite"),slot=$("homeInviteSlot");
  if(!dash||!invite||!slot||!dash.before||!slot.appendChild)return;
  function syncInvitePlacement(){
    if(dash.hidden){if(invite.nextElementSibling!==dash)dash.before(invite)}
    else if(invite.parentNode!==slot)slot.appendChild(invite);
  }
  syncInvitePlacement();
  if(typeof MutationObserver==="function"){
    new MutationObserver(syncInvitePlacement).observe(dash,{attributes:true,attributeFilter:["hidden"]});
  }
})();

"""

from portal_page_update_js import JS as UPDATE_JS  # noqa: E402

JS += UPDATE_JS

from portal_launcher_tab import SCRIPT as LAUNCHER_TAB_JS  # noqa: E402

JS += LAUNCHER_TAB_JS


import portal_music_folder  # noqa: E402

JS += portal_music_folder.SCRIPT  # folder import with order review (#3063)

import portal_first_run  # noqa: E402

JS += portal_first_run.SCRIPT  # first-run Get started card (#2007, #211)
