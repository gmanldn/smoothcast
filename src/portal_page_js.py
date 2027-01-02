"""Client script of the room page (#689): split out of portal.py, served inline."""
from __future__ import annotations

from portal_page_upload_js import JS as UPLOAD_JS

# Placeholders such as __SC_BUILD__ are replaced by portal.py.
JS = r"""
const PAGE_BUILD="__SC_BUILD__",PAGE_PANES=__SC_PANES__,CLIENT_SCHEMA=Number("__SC_SCHEMA__");
const SHORTCUTS=typeof __SC_SHORTCUTS__==="undefined"?[]:__SC_SHORTCUTS__,shortcutMap=new Map(SHORTCUTS.map(entry=>[entry.key,entry]));
let stalePage=false,shortcutState=null,rejoining=false;
function showUpdateNotice(){
  const refusal=arguments[0],path=arguments[1];
  if(path&&typeof noteLostPress==="function")noteLostPress(path); // first: the page's own request may have been refused a moment earlier
  if(stalePage)return;
  // #8352: a refused request can be the first news of an update. It names the changed panes too.
  // Something unsent holds the refresh back, and then the person is told so below.
  if(refusal&&typeof paneUnchanged==="function"&&paneUnchanged(refusal)&&!reloadBlocked()){rollSilently();return}
  stalePage=true;
  const queueEntry=document.getElementById("openUploadEntry");
  if(queueEntry)queueEntry.disabled=true;
  // #5600: a guest watching on this device keeps their film; the page moves on when it ends.
  if(!window.scLocalPreview?.active?.())window.scLocalPreview?.reset();
  window.scReleaseMediaSession?.();
  stopPlayhead();
  roomEvents.stop();
  void syncRemoteWakeLock();
  // Ordinary rollover is never a pop-up, including when a private file holds it.
  const notice=document.getElementById("updateNotice");
  if(notice)notice.hidden=true;
  document.getElementById("login").hidden=true;
  // A new build cannot recreate File objects or safely replay draft writes.
  // Keep the old page available for copying input and explicit recovery.
  if(flipForward())return;
  showReloadPrompt();
  if(window.scBootReady)window.scBootReady();
  // #5512: flip forward unprompted as soon as nothing unsaved is in the way.
  const watch=setInterval(()=>{if(flipForward())clearInterval(watch)},1000);
}
// A directly opened file is not recoverable after navigation. Even a paused or
// finished file may be scrubbed or replayed, including when another pane is open.
function retainedLocalFile(){
  const root=document.getElementById("openLocal"),video=document.getElementById("openLocalVideo");
  return !!(root&&!root.hidden&&video?.getAttribute?.("src")?.startsWith("blob:"));
}
function localWatching(){return !!window.scLocalPreview?.active?.()||retainedLocalFile()}
function reloadBlocked(){return !!(uploading||casting||localWatching()||document.getElementById("videoFile")?.files?.length||window.scHasDrafts?.())}
function reloadWithGrace(){
  const samePane=arguments[0]===true;
  window.scSaveDrafts?.(true);
  // Keep the current document visible until navigation actually starts.
  // The new document masks only a genuinely slow readiness wait.
  // A refresh that was held up must not lend its "same pane" to a later one: it is dated, and removed here.
  try{
    if(samePane)sessionStorage.setItem("sc_same_pane","at:"+Date.now());else sessionStorage.removeItem?.("sc_same_pane");
    sessionStorage.setItem("sc_silent_roll","1");
  }catch(_){}
  location.reload();
}
function flipForward(){
  if(reloadBlocked())return false;
  reloadWithGrace();return true;
}
window.scReloadAfterUpdate=showUpdateNotice;
window.scRequestPageReload=()=>{
  if(reloadBlocked()&&
      !window.confirm("Reloading may discard selected files or unsaved changes. Reload anyway?"))return;
  reloadWithGrace();
};
document.getElementById("reloadNow")?.addEventListener("click",window.scRequestPageReload);
@@PANE_FINGERPRINT_JS@@
@@REFRESH_CARRY_JS@@
let silentRoll=false;
function rollSilently(){
  if(silentRoll||stalePage)return;silentRoll=true;
  let rolled=false;
  const tryRoll=()=>{
    // A confirmed incompatible build owns recovery and reload from this point.
    if(stalePage)return true;
    if(reloadBlocked())return false;
    rolled=true;
    reloadWithGrace(true);return true;
  };
  if(!tryRoll()){
    const watch=setInterval(()=>{if(tryRoll())clearInterval(watch)},1000);
    // Only the existing version control reflects a prolonged wait. The
    // compatible page keeps working; no popup, focus theft or forced reload.
    setTimeout(()=>{if(!rolled&&!stalePage)showReloadPrompt()},SILENT_ROLL_PROMPT_MS);
  }
}
const SILENT_ROLL_PROMPT_MS=10000;
function showReloadPrompt(){
  const notice=document.getElementById("updateNotice");
  if(notice)notice.hidden=true;
  const btn=document.getElementById("updateBtn");
  if(!btn?.dataset)return;
  btn.hidden=false;btn.disabled=false;btn.dataset.pageRollPending="1";
  btn.textContent="Refresh pending";btn.dataset.statusDetail="When ready";
  delete btn.dataset.updateReady;delete btn.dataset.updateAction;delete btn.dataset.updateHint;
  delete btn.dataset.statusTone;delete btn.dataset.stash;
  btn.title=retainedLocalFile()?"Close your local file to allow the automatic reload. Press to reload now.":
    "Refreshes automatically when playback, transfers and unsaved edits are finished. Press to reload now.";
  btn.setAttribute?.("aria-label",btn.textContent+". "+btn.title);
}
@@PAGE_BUILD_JS@@
function matchingBuild(data){
  if(samePageBuild(data))return true;
  if(!reloadForChangedBuild(data))showUpdateNotice();
  return false;
}
const clientHeaders={"X-SmoothCast-Client-Schema":String(CLIENT_SCHEMA),"X-SmoothCast-Client-Build":PAGE_BUILD};
let rateDelayUntil=0;
@@RATE_LIMIT_JS@@
const STALE_PAGE_COPY="This page is out of date. Reload it to keep controlling the room.";
const REPEAT_STALE_COPY="SmoothCast is still finishing its update. Search again in a moment.";
const FAILED_REQUEST_COPY="The SmoothCast computer could not finish that. Check your connection and try again.";
const OFFLINE_COPY="Can't reach SmoothCast. Check your phone is still on the same Wi-Fi as the computer; rejoin it if not.";
const pendingControls=new Map(),editingControls=new Set();
let csrf="",busy=false,uploading=false,cancelUpload=false,casting=false,pendingUpload=null,batchFiles=null,batchIndex=0,batchAdded=0,batchTotal=0,batchQueueOnly=true,activeUploadController=null,queueRevision=0,queueCommandSeq=0;const $=id=>document.getElementById(id),showError=(id,msg)=>$(id).textContent=msg;

// #8950: the queue may have changed while Find was away, so a finished add is offered again.
window.addEventListener("hashchange",()=>{
  if(location.hash!=="#findPanel")return;
  for(const button of document.querySelectorAll("#findPanel button[data-added]")){
    button.textContent=button.dataset.added;button.disabled=false;delete button.dataset.added;button.dataset.again="1";
  }
});
const roomInviteLink=location.origin+"/";
$("roomLinkText").value=roomInviteLink;
// #8950: plain-http LAN pages have no navigator.clipboard, so fall back to copying the selected field.
async function copyField(field){
  try{await navigator.clipboard.writeText(field.value);return true}catch(_){}
  field.hidden=false;field.focus();field.select();
  try{return document.execCommand("copy")===true}catch(_){return false}
}
$("roomLinkCopy").addEventListener("click",async()=>{
  $("roomLinkStatus").textContent=await copyField($("roomLinkText"))
    ?"Room link copied. Share it with someone on the same Wi-Fi."
    :"Link selected. Copy it manually and share it on the same Wi-Fi.";
});

// "repeat" marks a search the page repeats by itself after a reload: it may never cause another one (#3155).
// "signal" lets a caller without a deadline here cancel its own request.
async function post(path,body,repeat=false,signal=null){
  if(stalePage&&!globalThis.scKeptPage?.(path))throw Error(STALE_PAGE_COPY);
  // A missing action response must not indefinitely block every room control.
  const joining=path==="/api/login";
  const updating=path==="/api/update";
  // Asked now: once a refresh has begun, the browser no longer counts the press that came before it (#8352).
  const pressed=typeof navigator==="undefined"||navigator.userActivation?.isActive!==false;
  const updateSession=updating?csrf:null;
  // Every acquisition mutation, including future action subroutes, must settle.
  const acquisition=path==="/api/link-jobs"||path.startsWith("/api/link-jobs/");
  const controller=joining||updating||acquisition||["/api/action","/api/profile","/api/room/rename","/api/settings","/api/uploads/target"].includes(path)?new AbortController():null;
  const deadline=controller?setTimeout(()=>controller.abort(),joining?5000:updating?20000:10000):null;
  try{
    const r=await fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},body:JSON.stringify(body),...(controller||signal?{signal:(controller||{signal}).signal}:{})});
    const d=await r.json();
    if(updating&&(updateSession!==csrf||stalePage))throw Error("Update response belongs to an earlier room session. Check current update status.");
    if(d.code==="client_reload_required"){if(repeat)throw Error(REPEAT_STALE_COPY);showUpdateNotice(d,pressed&&path);throw Error(d.error||STALE_PAGE_COPY)}
    if(r.status===429){const retryAfter=retryAfterSeconds(r);rateDelayUntil=Date.now()+retryAfter*1000;throw Object.assign(Error((path==="/api/action"?"Too many controls at once. ":"Too many requests at once. ")+waitCopy(retryAfter)),{status:429,retryAfter})}
    // Never replay an action here: recover the room and let the person decide to repeat it.
    // A dead session refuses a change with 403 (and some routes with 401).
    const ended=r.status===401?d.error==="Session expired":r.status===403&&/^Your session has ended/.test(d.error);
    if(ended&&!joining){
      if(typeof refresh==="function")setTimeout(refresh,0);
      throw Object.assign(Error("Reconnecting to the room. Try that again in a moment."),{status:r.status});
    }
    if(!r.ok)throw Object.assign(Error(d.error||(path==="/api/update"&&typeof d.message==="string"&&d.message)||FAILED_REQUEST_COPY),{status:r.status});
    return d;
  }catch(error){
    if(controller?.signal.aborted&&joining)throw Error("Joining timed out. Try again.");
    if(controller?.signal.aborted&&updating)throw Error("Update response timed out. Checking the running update status; the request may have succeeded.");
    if(controller?.signal.aborted&&path==="/api/link-jobs/inspect")throw Error("Checking the torrent file timed out. Nothing was added; choose the file again.");
    if(controller?.signal.aborted)throw Error(acquisition?"Download request timed out; check Queue before retrying. The request may have succeeded.":path==="/api/profile"?"Name update timed out; check your current name and retry.":path==="/api/room/rename"?"Room rename timed out; check the displayed room name before retrying.":path==="/api/settings"?"Setting update timed out; reload Preferences to confirm its value.":"Command response timed out; playback may have changed. Check Now Playing before retrying.");
    throw error;
  }finally{if(deadline!==null)clearTimeout(deadline)}
}
// #8990: a 429 is refused before the request is read, so one retry is safe for writes too.
async function postWhenAllowed(path,body,stillWanted){
  try{return await post(path,body)}
  catch(error){
    if(error.status!==429)throw error;
    await new Promise(resolve=>setTimeout(resolve,(error.retryAfter||1)*1000));
    if(!stillWanted())throw error;
    return post(path,body);
  }
}
async function postMagnetStream(body,signal,onSource,repeat=false){
  if(stalePage&&!globalThis.scKeptPage?.("/api/search/magnets/stream"))throw Error(STALE_PAGE_COPY);
  const response=await fetch("/api/search/magnets/stream",{
    method:"POST",credentials:"same-origin",signal,
    headers:{"Content-Type":"application/json","X-CSRF-Token":csrf,...clientHeaders},
    body:JSON.stringify(body)
  });
  if(!response.ok){
    let data={};
    try{data=await response.json()}catch(_){}
    if(data.code==="client_reload_required"){if(repeat)throw Error(REPEAT_STALE_COPY);showUpdateNotice(data);throw Error(STALE_PAGE_COPY)}
    if(response.status===429){const seconds=retryAfterSeconds(response);rateDelayUntil=Date.now()+seconds*1000;throw Error("Too many requests at once. "+waitCopy(seconds))}
    throw Object.assign(Error(data.error||FAILED_REQUEST_COPY),{status:response.status});
  }
  if(!response.body)throw Error("Progressive search is unavailable in this browser. Retry the search.");
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer="",final=null,finished=false;
  function consume(block){
    let event="",data="";
    for(const line of block.split(/\r?\n/)){
      if(line.startsWith("event:"))event=line.slice(6).trim();
      else if(line.startsWith("data:"))data+=line.slice(5).trim();
    }
    if(!data)return;
    const payload=JSON.parse(data);
    if(event==="source"||event==="works"){onSource(payload);return}
    if(event==="final"){final=payload;return}
    if(event==="error")throw Object.assign(Error(payload.error||FAILED_REQUEST_COPY),{status:payload.status});
    if(event==="done")finished=true;
  }
  while(!finished){
    const part=await reader.read();
    buffer+=decoder.decode(part.value||new Uint8Array(),{stream:!part.done});
    const blocks=buffer.split(/\r?\n\r?\n/);buffer=blocks.pop()||"";
    for(const block of blocks)consume(block);
    if(part.done)break;
  }
  if(!final)throw Error("Search ended before the room returned its final result.");
  return final;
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
  if(csrf!==d.csrf){
    dismissedExternalQueueKey=null;
    nowRow=null;
    paintIncomingSoon();
    resetSmartUpload();
    if(typeof clearQueueWatchLinks==="function")clearQueueWatchLinks();
  }
  window.scSetLocalHostAccess?.(d.local_host===true);
  csrf=d.csrf;
  window.scProjectSessionReady?.();
  try{localStorage.setItem("sc_name",d.participant.name)}catch(_){}
  // A successful session/login response proves the epoch even before the
  // first status snapshot. Do not depend on the user waiting for that paint.
  if(typeof d.stream_epoch==="string"&&d.stream_epoch&&d.stream_epoch.length<=64){
    if(roomSnapshotEpoch!==d.stream_epoch){roomSnapshotEpoch=d.stream_epoch;roomSnapshotVersion=-1}
    try{sessionStorage.setItem("sc_room_epoch",d.stream_epoch)}catch(_){}
  }
  $("displayName").value=d.participant.name;
  showJoinedName(d.participant.name);
  $("login").hidden=true;
  void syncRemoteWakeLock();
  void restoreUpload();
  window.scExpectLiveTone?.(d.room?.can_rename===true);window.scSongHost?.(d.room?.can_rename===true);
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
let lastRestoreEpoch="",lastRestoreExpired=false,lastRestoreRevoked=false,restoreInFlight=false,restoreTimer=null,restoreLoginRetries=0;
async function fetchSession(){
  const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),5000);
  try{
    // The build tells the host that this page may have its full session back after a restart (#10860).
    const ask=()=>fetch("/api/session",{credentials:"same-origin",cache:"no-store",headers:{...clientHeaders},signal:controller.signal});
    let response=await ask(),data=await response.json();
    // Another tab of this browser was given the new cookie a moment ago: ask again with it.
    for(let again=0;again<2&&response.status===401&&data?.renewed===true;again++){
      await new Promise(resolve=>setTimeout(resolve,300));
      response=await ask();data=await response.json();
    }
    return {response,data};
  }finally{clearTimeout(deadline)}
}
(()=>{
  async function restoreSession(){
    let hostRecoveryAttempted=false;
    for(let attempt=0;;attempt++){
      try{
        const {response,data}=await fetchSession();
        if(data&&reloadForChangedBuild(data))return true;
        if(response.status===401&&data&&data.renewed!==true){
          lastRestoreEpoch=typeof data.stream_epoch==="string"?data.stream_epoch:"";
          lastRestoreExpired=data.revoked===false;lastRestoreRevoked=data.revoked===true;
          return false;
        }
        if(response.ok&&data?.ok&&data.csrf&&data.participant){
          if(!matchingBuild(data))return true;
          // A local browser with a previously minted guest cookie must not
          // stay a guest forever. Open-house recovery is a fresh same-origin
          // login, not elevation of the old credential. A PIN house still
          // requires explicit authentication.
          if(!hostRecoveryAttempted&&data.local_host===true&&data.room?.can_rename===false&&typeof PIN_REQUIRED!=="undefined"&&!PIN_REQUIRED){
            hostRecoveryAttempted=true;
            try{
              const recovered=await post("/api/login",{pin:"",name:data.participant.name});
              if(!matchingBuild(recovered))return true;
              if(recovered.csrf&&recovered.participant){enterRoom(recovered);return true}
            }catch(_){if(stalePage)return true}
            // A lost login reply may still have replaced the cookie. Re-read
            // authority and CSRF once, never enter with a superseded token.
            continue;
          }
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
      if(restored===true){restoreLoginRetries=0;return}
      if(restored===null){restoreTimer=setTimeout(restore,4000);return}
      let saved="",epoch="";
      try{saved=localStorage.getItem("sc_name")||"";epoch=sessionStorage.getItem("sc_room_epoch")||""}catch(_){}
      // Preserve the existing open-room autojoin for older clients; a known
      // same-run expiry/revocation must never silently recreate access.
      if(!PIN_REQUIRED&&saved&&epoch&&!lastRestoreEpoch){
        restoreTimer=setTimeout(restore,4000);return;
      }
      // Someone the host removed stays out after a restart too, until they join again themselves.
      if(!PIN_REQUIRED&&saved&&!lastRestoreRevoked&&(!epoch||lastRestoreExpired||(lastRestoreEpoch&&epoch!==lastRestoreEpoch))){
        try{
          const d=await post("/api/login",{pin:"",name:saved});
          if(matchingBuild(d))enterRoom(d);
          restoreLoginRetries=0;
          return;
        }catch(error){
          if(stalePage)return;
          // A request may have succeeded despite a lost response. Re-probe
          // the cookie before another attempt; never retry definite refusals.
          const status=error.status;
          if((!status||status===429||status>=500)&&restoreLoginRetries<2){
            restoreLoginRetries++;
            restoreTimer=setTimeout(restore,Math.max(1000*restoreLoginRetries,rateDelayUntil-Date.now()));
            return;
          }
          showError("error",error.message);
        }
      }
      restoreLoginRetries=0;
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
  const held=csrf;csrf="";window.scProjectSessionEnded?.();
  try{
    const {response:probe,data:info}=await fetchSession();
    if(reloadForChangedBuild(info))return true;
    if(probe.ok&&info?.ok&&info.csrf&&info.participant){enterRoom(info);globalThis.scFindSessionMoved?.(held,info.csrf);if(info.csrf!==held)window.dispatchEvent?.(new Event("sc-rejoined"));return true}
    // "renewed": another tab just got this browser's new cookie. Joining again now would take it away.
    if(probe.status!==401||info?.renewed===true||typeof info?.stream_epoch!=="string"||!info.stream_epoch){csrf=held;return null}
    // A valid cookie can survive a control-plane transition even in a PIN room.
    // A new login, however, is only allowed by the existing open-room rule.
    // A same-run 401 is an idle or lifetime expiry unless the host revoked this cookie; only
    // revocation (or a PIN) may keep the visitor out of an open room (#7029).
    if(PIN_REQUIRED||!saved||info.revoked===true||!roomSnapshotEpoch||(info.stream_epoch===roomSnapshotEpoch&&info.revoked!==false)){csrf=held;return false}
    const d=await post("/api/login",{pin:"",name:saved});
    if(!matchingBuild(d))return true;
    enterRoom(d);
    globalThis.scFindSessionMoved?.(held,d.csrf);
    statusFailures=0; // the room is back: no leftover 30 s backoff
    window.dispatchEvent?.(new Event("sc-rejoined"));
    return true;
  }catch(_){csrf=held;return null}
  finally{
    rejoining=false;
    // A poll or event retry that fired while the token was blank dropped itself: re-arm (#8948).
    if(csrf&&typeof scheduleRefresh==="function")scheduleRefresh();
  }
}
// Another tab of this browser may have taken the sign-in back first (#10860). This tab's reads
// then go on working, but its token is from before the restart: read the session again.
globalThis.scHostRestarted=d=>{
  const epoch=d?.stream_epoch;
  if(typeof epoch!=="string"||!epoch||!roomSnapshotEpoch||epoch===roomSnapshotEpoch)return false;
  // A second answer during the rejoin must not pass for this tab's own room: if that rejoin then
  // finds no session, the tab would keep its old token for good.
  if(rejoining)return true;
  if(!csrf)return false;
  void rejoinAfterRestart(rejoinName()).then(back=>{if(back===false)expireSession()});
  return true;
};
// #8802: an update restart drops the session mid-search. True once rejoined.
async function rejoinForSearch(session){
  for(let attempt=0;attempt<100;attempt++){
    if(csrf&&csrf!==session)return true;
    if(!rejoining){
      const recovered=await rejoinAfterRestart(rejoinName());
      if(recovered!==null)return recovered;
    }
    await new Promise(resolve=>setTimeout(resolve,200));
  }
  return false;
}
function expireSession(){
  if(typeof clearQueueWatchLinks==="function")clearQueueWatchLinks();
  stopPlayhead();playhead=null;transportRollback=null;
  csrf="";window.scProjectSessionEnded?.();resetSmartUpload();forgetLiveSnapshot();renderRecoveryStrip(true);
  window.scLocalPreview?.reset();
  resetProfileEdit();
  resetRoomNameEdit();
  roomEvents.stop();
  void syncRemoteWakeLock();
  shortcutState=null;
  window.scReleaseMediaSession?.();
  pendingControls.clear();
  statusFailures=0;
  const parked=window.scParkOpenLocal?.();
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
  // Someone using their parked local file keeps focus, and with it the player's keys.
  if(!(parked&&$("openLocal")?.contains?.(document.activeElement)))$(PIN_REQUIRED?"pin":"name").focus();
  if(window.scBootReady)window.scBootReady();
}
@@CLOCK_JS@@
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
  const app=x?str(x.app):"",rawTitle=(x?str(x.title):"")||str(s.title),title=!rawTitle||/^(?:media )?title unavailable$/i.test(rawTitle)?"External Stream":rawTitle,receiver=(x?str(x.receiver):"")||str(s.receiver);
  const art=x?str(x.art):"",sameOrigin=art.startsWith("/")&&!art.startsWith("//")&&!art.includes("\\");
  const raw=x&&x.rich_metadata&&typeof x.rich_metadata==="object"?x.rich_metadata:{},year=num(raw.year),rich=Object.keys(raw).length?{
    kind:["film","series","episode","music"].includes(raw.kind)?raw.kind:"",year:Number.isInteger(year)&&year>=1920&&year<=2049?year:null,
    artist:str(raw.artist).slice(0,120),album:str(raw.album).slice(0,120),
    description:str(raw.description).slice(0,500),series_score:num(raw.series_score),genres:Array.isArray(raw.genres)?raw.genres.filter(v=>typeof v==="string"&&v.trim()).slice(0,3):[]}:null;
  const links=[];for(const row of (x&&Array.isArray(x.industry_links)?x.industry_links:[]).slice(0,3)){
    if(!row||typeof row.label!=="string"||typeof row.href!=="string")continue;
    const ok=(row.label==="IMDb"&&/^https:\/\/www\.imdb\.com\/title\/tt[0-9]{7,10}\/$/.test(row.href))||
      (row.label==="TVmaze"&&/^https:\/\/www\.tvmaze\.com\/shows\/[1-9][0-9]{0,15}$/.test(row.href))||
      (row.label==="Apple"&&/^https:\/\/itunes\.apple\.com\/movie\/id[1-9][0-9]{0,15}$/.test(row.href))||
      (row.label==="Apple Music"&&/^https:\/\/music\.apple\.com\/[a-z]{2}\/album\/id[1-9][0-9]{0,15}\?i=[1-9][0-9]{0,15}$/.test(row.href));
    if(ok)links.push({label:row.label,href:row.href})}
  const details=str(s.media_details)||(x?str(x.details):""),size=str(s.media_size).slice(0,40);
  const v={...s,levels:null,external_view:true,external_app:app,external_art:sameOrigin?art:"",external_provenance:x?str(x.duration_provenance):"",
    active:true,preparing:false,title,receiver:receiver||s.receiver,media_kind:null,media_details:details.slice(0,480),media_size:size==="Size unavailable"?"":size,
    rich_metadata:rich,industry_links:links,can_preview:false,preview_id:null,cover_id:typeof s.cover_id==="string"?s.cover_id:null,cover_title:str(s.cover_title)||rawTitle,
    cover_year:s.cover_year||(rich&&rich.year)||(x&&Number.isInteger(x.year)&&x.year>=1920&&x.year<=2049?x.year:null)||null,queue_playing_id:null};
  if(!x)return {...v,state:"EXTERNAL",state_label:"External · "+(app||"another app"),position:0,duration:0,length_label:"",can_play_pause:false,can_stop:false,can_seek:false};
  const paused=x.paused===true,duration=num(x.duration),position=num(x.position),volume=num(x.volume);
  const buffering=x.buffering===true||position===null,rate=num(x.rate);
  // A buffering receiver or unknown position never advances the displayed clock.
  return {...v,levels:!paused&&!x.buffering&&x.levels?.provenance==="sender_estimate"?x.levels:null,state:paused?"PAUSED":buffering?"BUFFERING":"PLAYING",state_label:"External · "+(paused?"Paused":buffering?"Buffering":"Playing"),
    cast_elapsed:num(x.cast_elapsed),manual_position_explicit:x.manual_position_explicit===true,
    source_position_known:x.source_position_known===true||x.source_position_known==null&&position!==null,
    catalogue_runtime:num(x.catalogue_runtime),duration_catalogue_estimate:x.duration_catalogue_estimate===true,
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
  const linkBox=$("nowLinks"),links=[];
  if(linkBox&&s.active){
    for(const item of (Array.isArray(s.industry_links)?s.industry_links:[]).slice(0,4)){
      if(!item||typeof item.href!=="string")continue;
      const ok=(item.label==="IMDb"&&/^https:\/\/www\.imdb\.com\/title\/tt[0-9]{7,10}\/$/.test(item.href))||
        (item.label==="TVmaze"&&/^https:\/\/www\.tvmaze\.com\/shows\/[1-9][0-9]{0,15}$/.test(item.href))||
        (item.label==="Apple"&&/^https:\/\/itunes\.apple\.com\/movie\/id[1-9][0-9]{0,15}$/.test(item.href))||
        (item.label==="Apple Music"&&/^https:\/\/music\.apple\.com\/[a-z]{2}\/album\/id[1-9][0-9]{0,15}\?i=[1-9][0-9]{0,15}$/.test(item.href))||
        (item.label==="Discogs"&&/^https:\/\/www\.discogs\.com\/(?:release|master)\/[1-9][0-9]{0,15}$/.test(item.href));
      if(ok&&!links.some(row=>row.label===item.label))links.push({label:item.label,href:item.href})
    }
    // #10765: TVmaze's series average rides on its own verified link, so source and score never part.
    const scored=s.rich_metadata||{},score=scored.series_score,tvmaze=links.find(row=>row.label==="TVmaze");
    if(tvmaze&&["series","episode"].includes(scored.kind)&&typeof score==="number"&&score>0&&score<=10)tvmaze.score=score.toFixed(1);
    const rich=s.rich_metadata||{},audio=s.media_kind==="audio"||rich.kind==="music",
      video=s.media_kind==="video"||["film","series","episode"].includes(rich.kind)||!!reportedYear||!!(release&&suffix);
    // A search is a user-clicked lookup, not an asserted identity or background request.
    const safe=v=>typeof v==="string"&&v.length<=160&&v.trim()&&!/[\/\\@\u0000-\u001f\u007f]|[a-f0-9]{24,}|:(?!\s)/i.test(v)&&!/\p{Cs}/u.test(v)&&
      !/^(?:external (?:stream|app)|media title unavailable|title unavailable|unknown|nothing playing|(?:default |styled )?media receiver|smoothcast|chrome(?: mirroring)?|youtube|netflix|live)$/i.test(v.trim());
    const named=safe(s.cover_title)?s.cover_title.trim():headline.replace(/\.(?:mkv|mp4|avi|mov|webm|m4v|mp3|flac|wav|m4a|ogg|aac|opus)$/i,"").trim();
    if((audio||video)&&safe(titleCopy)&&safe(named)&&named.toLowerCase()!==String(s.external_app||"").toLowerCase()){
      const label=audio?"Discogs":"IMDb";
      if(!links.some(row=>row.label===label)){
        let query=named;
        if(audio&&safe(rich.artist))query=rich.artist+" "+(safe(rich.album)?rich.album:named);
        else if(!audio){const year=reportedYear||(suffix?Number(suffix[2]):null);if(year&&!query.includes(String(year)))query+=" "+year}
        const href=audio?"https://www.discogs.com/search/?q="+encodeURIComponent(query)+"&type=all":
          "https://www.imdb.com/find/?q="+encodeURIComponent(query)+"&s=tt";
        links.unshift({label:label+" search",href,search:true})
      }
    }
  }
  if(linkBox){const signature=JSON.stringify(links);if(linkBox.dataset.signature!==signature){linkBox.dataset.signature=signature;
    linkBox.replaceChildren(...links.map(item=>{const a=document.createElement("a");a.textContent=item.label+(item.score?" series "+item.score+"/10":"")+" ↗";a.href=item.href;a.target="_blank";
      a.rel="noopener noreferrer";a.referrerPolicy="no-referrer";a.title=item.search?"Search the catalogue in a new tab (match not yet verified)":(item.score?"Average "+item.label+" score for the whole series. ":"")+"Open verified "+item.label+" information in a new tab";return a}))}
    // The last known picture (v 1) only keeps the row's height: the real links arrive without a jump.
    const waiting=s.v===1&&links.length>0;
    linkBox.hidden=waiting||!links.length;if(waiting)linkBox.dataset.waiting="1";else delete linkBox.dataset.waiting}
  const detailNode=$("nowDetails"),description=s.active&&s.rich_metadata&&typeof s.rich_metadata.description==="string"?s.rich_metadata.description:"";
  const synopsis=$("nowSynopsis"),synopsisText=description.slice(0,500);
  if(synopsis){if(synopsis.textContent!==synopsisText)synopsis.textContent=synopsisText;synopsis.hidden=!synopsisText}
  if(detailNode)detailNode.title=description?description.slice(0,500):"Known source, duration or media details. Missing evidence is not guessed.";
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
@@PROJECT_POSITION_JS@@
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
  const estimated=playhead.s.duration_catalogue_estimate===true||["provider","estimate"].includes(playhead.s.external_provenance);
  if(!estimated&&duration>0&&paintedAt>=duration)return;
  const fast=duration>paintedAt&&duration>0&&playbackOnScreen();
  // #4000: on screen, paint once per display frame; the chain ends when paused, hidden, ended or off screen.
  if(fast&&typeof requestAnimationFrame==="function"){playheadRaf=requestAnimationFrame(()=>{playheadRaf=0;if(document.hidden||!csrf||stalePage)return;paintPlayhead();schedulePlayhead()});return}
  playheadTimer=setTimeout(()=>{playheadTimer=null;if(document.hidden||!csrf||stalePage)return;paintPlayhead();schedulePlayhead()},fast?33:250);
}
// #7951: show the title immediately, but hold the playhead until the receiver confirms (
// the host's time since acceptance is diagnostic, not elapsed film time.
function startingView(s){if(!s||s.starting!==true||s.external_view||!s.active)return s;
  const p=Number(s.position);
  return {...s,state:"BUFFERING",position:Number.isFinite(p)&&p>0?p:0}}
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
    // #5480: a seek still waiting behind another control keeps its place past the window.
    if(same&&!agrees&&(now<hold.until||(hold.parked&&pendingControls.has("seek:")))){paintedAt=-1;paintPlayhead();schedulePlayhead();return}
    playheadHold=null;
  }
  // Small corrections while playing glide over 600 ms instead of jumping (drift correction).
  const duration=Number(s.duration)||0;
  const sameTimeline=prev&&typeof s.session_id==="string"&&s.session_id.length>0&&
    s.session_id===prev.s.session_id&&s.title===prev.s.title&&s.receiver===prev.s.receiver&&
    s.external_view===prev.s.external_view&&s.external_app===prev.s.external_app&&s.duration===prev.s.duration;
  const awayFromEnd=duration<=0||(shown<duration&&projectPosition(s,age,600)<duration);
  const off=!local&&sameTimeline&&shown!==null&&s.state==="PLAYING"&&prev.s.state==="PLAYING"&&
    awayFromEnd&&Math.abs(shown-next)<=1.5?shown-next:0;
  playhead={s,age,at:now,off};
  paintedAt=-1;paintPlayhead();
  if(s.state!=="PLAYING"||document.hidden||!csrf||stalePage||(duration>0&&paintedAt>=duration&&s.duration_catalogue_estimate!==true&&!["provider","estimate"].includes(s.external_provenance)))stopPlayhead();
  else schedulePlayhead();
}
function paintPlayhead(){if(!playhead)return;const pos=playheadPosition(performance.now());const dur=Number(playhead.s.duration)||0;if(Math.abs(pos-paintedAt)<(dur>0?0.03:0.2)&&!(dur>0&&pos>=dur&&paintedAt<dur))return;paintedAt=pos;const value=Math.min(pos,dur||pos),pr=$("progress"),s=playhead.s;const exceeded=dur>0&&pos>dur&&(s.duration_catalogue_estimate===true||["provider","estimate"].includes(s.external_provenance));if(exceeded){const length=$("duration");if(length.textContent!=="Length unknown")length.textContent="Length unknown";if(pr.hasAttribute?.("value")!==false)pr.removeAttribute?.("value");}else if(dur>0||s.state!=="PLAYING"){if(pr.value!==value||pr.hasAttribute?.("value")===false)pr.value=value}if(!editingControls.has("seek")){const elapsed=$("elapsed"),seek=$("seek"),label=clock(pos);if(elapsed.textContent!==label)elapsed.textContent=label;if(Number(seek.value)!==value)seek.value=value;seek.style?.setProperty("--sc-seek-fill",dur>0?Math.min(100,Math.max(0,value/dur*100))+"%":"0%")}}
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
// One Pointer Events reorder for mouse, pen, touch and keyboard (issue 9370). A move names the row
// it lands beside, never a position, so other people's edits cannot misplace it (issue 9371).
let queueDrag=null,queuePress=null;
const QUEUE_EDGE=56,QUEUE_HOLD_MS=250;
const queueNoMotion=()=>document.documentElement?.hasAttribute?.("data-sc-reduce-motion")||
  !!window.matchMedia?.("(prefers-reduced-motion:reduce)").matches;
const queueAnnounce=text=>{$("queueFeedback").textContent=text};
const queueCurrentRow=row=>row.getAttribute("aria-current")==="true";
const queueIndexOf=id=>queueState.findIndex(item=>String(item.id)===id);
function queueMovable(row){return !!row&&!queueCurrentRow(row)&&!queueBulkRemoving&&!!csrf&&!stalePage}
function queueSlots(){
  // Layout positions in document coordinates, with every transform cleared.
  const rows=Array.from(queueElement.children).filter(row=>row.dataset?.queueId);
  // Every write restyles a row, so in a long queue only rows a drag has touched are written (#9370).
  const touched=rows.map(row=>!!(row.style.transform||row.style.transition||/drag-/.test(row.className)));
  rows.forEach((row,i)=>{if(touched[i]){row.style.transition="none";row.style.transform=""}});
  return rows.map((row,i)=>{const box=row.getBoundingClientRect();
    return {row,top:box.top+window.scrollY,height:box.height,place:touched[i]?null:"0"}});
}
function startQueueDrag(row,y,keyboard){
  queueElement.dataset.dragging="true"; // collapses hover detail before anything is measured
  const slots=queueSlots(),from=slots.findIndex(slot=>slot.row===row);
  const title=row.querySelector("strong")?.textContent||"item";
  queueDrag={id:row.dataset.queueId,row,title,slots,from,to:from,keyboard,y,
    startY:y+window.scrollY,frame:0};
  row.classList.add("drag-lifted");
}
function paintQueueDrag(){
  const drag=queueDrag;if(!drag)return;
  const {slots,from,to}=drag,moving=slots[from],still=queueNoMotion();
  const gap=parseFloat(getComputedStyle(queueElement).rowGap)||0,shift=moving.height+gap;
  slots.forEach((slot,i)=>{
    const row=slot.row,target=i===to&&to!==from;
    const offset=i===from||still?0:from<to&&i>from&&i<=to?-shift:to<from&&i>=to&&i<from?shift:0;
    const place=(target?to<from?"before":"after":"")+offset;
    if(slot.place===place)return;
    slot.place=place;
    row.classList.toggle("drag-target",target);
    row.classList.toggle("drag-before",target&&to<from);
    row.classList.toggle("drag-after",target&&to>from);
    if(i===from)return;
    row.style.transition=still?"none":"transform 120ms ease";
    row.style.transform=offset?"translateY("+offset+"px)":"";
  });
  if(still){moving.row.style.transform="";return}
  let lift=drag.y+window.scrollY-drag.startY;
  if(drag.keyboard)lift=to===from?0:slots[to].top-moving.top+(to>from?slots[to].height-moving.height:0);
  moving.row.style.transform="translateY("+lift+"px) scale(1.02)";
}
function aimQueueDrag(){
  const drag=queueDrag,y=drag.y+window.scrollY;
  let best=drag.from,distance=Infinity;
  drag.slots.forEach((slot,i)=>{
    if(queueCurrentRow(slot.row))return; // nothing lands above the Playing row
    const gap=Math.abs(y-(slot.top+slot.height/2));
    if(gap<distance){distance=gap;best=i}
  });
  drag.to=best;
  paintQueueDrag();
}
function scrollQueueDrag(){
  const drag=queueDrag;if(!drag)return;
  const above=QUEUE_EDGE-drag.y,below=drag.y-(window.innerHeight-QUEUE_EDGE);
  const depth=above>0?-Math.min(above,QUEUE_EDGE):below>0?Math.min(below,QUEUE_EDGE):0;
  if(!depth){drag.frame=0;return}
  window.scrollBy(0,Math.ceil(depth/4));
  aimQueueDrag();
  drag.frame=requestAnimationFrame(scrollQueueDrag);
}
function clearQueuePress(){
  if(queuePress){clearTimeout(queuePress.timer);queuePress=null}
}
function finishQueueDrag(){
  clearQueuePress();
  const drag=queueDrag;if(!drag)return null;
  queueDrag=null;
  cancelAnimationFrame(drag.frame);
  for(const {row,place} of drag.slots){
    if(place==="0"&&row!==drag.row&&!row.style.transition)continue;
    row.style.transition="";row.style.transform="";
    row.classList.remove("drag-target","drag-before","drag-after","drag-lifted");
  }
  delete queueElement.dataset.dragging;
  return drag;
}
function cancelQueueDrag(message="Cancelled."){
  if(finishQueueDrag())queueAnnounce(message);
}
function dropQueueDrag(){
  const drag=finishQueueDrag();if(!drag||queueBulkRemoving)return;
  const target=drag.slots[drag.to]?.row.dataset.queueId;
  const from=queueIndexOf(drag.id),position=queueIndexOf(target);
  if(from<0||position<0||from===position){if(drag.keyboard)queueAnnounce("Dropped.");return}
  queueAnnounce(drag.keyboard?"Dropped.":"Moving item to position "+(position+1)+"…");
  void moveQueueItem(drag.id,drag.title,target,position>from);
}
// The list was rebuilt under a live drag: the drag goes on, still aimed at the same row.
function queueDragRerendered(){
  const drag=queueDrag;if(!drag)return;
  const aimed=drag.slots[drag.to]?.row,top=drag.slots[drag.from].top;
  const slots=queueSlots(),from=slots.findIndex(slot=>slot.row===drag.row);
  if(from<0){cancelQueueDrag(drag.title+" is no longer in Up Next.");return}
  if(queueCurrentRow(drag.row)){cancelQueueDrag(drag.title+" is playing now.");return}
  const to=slots.findIndex(slot=>slot.row===aimed&&!queueCurrentRow(slot.row));
  drag.startY+=slots[from].top-top; // the lifted row stays under the pointer
  drag.slots=slots;drag.from=from;drag.to=to<0?from:to;
  drag.row.classList.add("drag-lifted");
  if(to<0&&!drag.keyboard)aimQueueDrag();else paintQueueDrag();
  if(to<0&&drag.keyboard)queueAnnounce("Up Next changed. Back at position "+(queueIndexOf(drag.id)+1)+" of "+queueState.length+".");
}
// Rows dropped here show in their new place at once. Each move is laid over the room's own list
// by item id until that list includes it, so an update in between cannot pull the row back.
const queueMoves=new Map();
let queueRows=[];
function queueWithMoves(rows,revision){
  for(const [id,move] of queueMoves){
    if(move.revision!==null&&revision>=move.revision){queueMoves.delete(id);continue}
    const item=rows.find(row=>String(row.id)===id),rest=rows.filter(row=>row!==item);
    if(!item)continue;
    for(const [after,neighbour] of move.beside){ // the same order of choices as the server
      const at=rest.findIndex(row=>String(row.id)===neighbour);
      if(at<0)continue;
      rest.splice(at+after,0,item);rows=rest;break;
    }
  }
  return rows;
}
function paintQueueMoves(glide=false){
  const rows=()=>Array.from(queueElement.children).filter(row=>row.dataset?.queueId);
  const tops=glide&&!queueDrag&&!queueNoMotion()?new Map(rows().map(row=>[row,row.getBoundingClientRect().top])):null;
  renderQueue(queueRows,queueRevision);
  for(const row of rows()){
    if(queueMoves.get(row.dataset.queueId)?.revision===null)row.setAttribute("aria-busy","true");else row.removeAttribute("aria-busy");
    const shift=tops?.has(row)?tops.get(row)-row.getBoundingClientRect().top:0;
    if(shift)row.animate?.([{transform:"translateY("+shift+"px)"},{transform:"none"}],{duration:160,easing:"ease"});
  }
}
async function moveQueueItem(id,title,target,after){
  if(statusFailures>0||Date.now()<rateDelayUntil){
    queueAnnounce(title+" was not moved because the room is not taking changes right now.");return;
  }
  const others=queueState.map(item=>String(item.id)).filter(other=>other!==id),at=others.indexOf(target);
  const prev=others[at-1],next=others[at+1];
  const move={revision:null,beside:(after?[[1,target],[0,next],[1,prev]]:[[0,target],[1,prev],[0,next]]).filter(([,row])=>row)};
  const body={action:"queue_move",id,[after?"after_id":"before_id"]:target,prev_id:prev,next_id:next,
    queue_command_id:"q"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)};
  queueMoves.delete(id);queueMoves.set(id,move);
  // Move the one row in place: re-attaching them all took most of a 90 ms drop, and the focus with it.
  const row=beside=>Array.from(queueElement.children).find(item=>item.dataset?.queueId===beside);
  if(row(id)&&row(target))queueElement.moveBefore?.(row(id),after?row(target).nextElementSibling:row(target));
  paintQueueMoves();
  const mine=()=>queueMoves.get(id)===move;
  let refused="";
  try{
    const reply=await post("/api/action",body);
    if(reply.moved===false)refused=reply.message;
    else move.revision=Number.isSafeInteger(reply.queue_revision)?reply.queue_revision:0;
  }catch(error){
    refused=title+" went back because "+(error.status?"the room refused the move: "+error.message:"the room did not confirm the move.");
  }
  if(!mine())return; // dropped again since: the later move decides
  if(refused){queueMoves.delete(id);paintQueueMoves(true);queueAnnounce(refused)}
  else{
    paintQueueMoves();
    queueAnnounce(title+" moved to position "+(queueIndexOf(id)+1)+" of "+queueState.length+" in Up Next.");
    // A restarted room counts revisions afresh; never hold a confirmed row over its list for long.
    setTimeout(()=>{if(mine()){queueMoves.delete(id);paintQueueMoves()}},4000);
  }
  void refresh();
}
queueElement.addEventListener("pointerdown",event=>{
  if(queueDrag||queuePress){if(event.pointerId!==(queueDrag||queuePress).pointer)cancelQueueDrag();clearQueuePress();return}
  const row=event.target?.closest?.("[data-queue-id]");
  if(event.button!==0||!queueMovable(row)||
    event.target.closest("button,a,input,select,textarea,summary,.queue-row-inspect"))return;
  const touch=event.pointerType==="touch";
  if(touch&&!event.target.closest(".queue-position"))return; // elsewhere a swipe scrolls
  queuePress={row,pointer:event.pointerId,x:event.clientX,y:event.clientY,touch,timer:0};
  if(touch)queuePress.timer=setTimeout(()=>{
    const press=queuePress;clearQueuePress();
    if(!press||!queueMovable(press.row))return;
    startQueueDrag(press.row,press.y,false);
    queueDrag.pointer=press.pointer;
    navigator.vibrate?.(10);
    paintQueueDrag();
  },QUEUE_HOLD_MS);
});
document.addEventListener("pointermove",event=>{
  const press=queuePress;
  if(press&&event.pointerId===press.pointer){
    const moved=Math.hypot(event.clientX-press.x,event.clientY-press.y);
    if(press.touch){if(moved>8)clearQueuePress();return}
    if(moved<4)return;
    clearQueuePress();
    if(!queueMovable(press.row))return;
    startQueueDrag(press.row,press.y,false);
    queueDrag.pointer=press.pointer;
  }
  if(!queueDrag||queueDrag.keyboard||event.pointerId!==queueDrag.pointer)return;
  event.preventDefault?.();
  queueDrag.y=event.clientY;
  aimQueueDrag();
  if(!queueDrag.frame)queueDrag.frame=requestAnimationFrame(scrollQueueDrag);
});
document.addEventListener("pointerup",event=>{
  if(queuePress&&event.pointerId===queuePress.pointer)clearQueuePress();
  if(queueDrag&&!queueDrag.keyboard&&event.pointerId===queueDrag.pointer)dropQueueDrag();
});
document.addEventListener("pointercancel",event=>{
  clearQueuePress();
  if(queueDrag&&event.pointerId===queueDrag.pointer)cancelQueueDrag();
});
document.addEventListener("pointerdown",event=>{
  if(queueDrag&&!queueDrag.keyboard&&event.pointerId!==queueDrag.pointer)cancelQueueDrag();
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)cancelQueueDrag()});
document.addEventListener("keydown",event=>{
  if(event.key==="Escape"&&(queueDrag||queuePress)){event.preventDefault();clearQueuePress();cancelQueueDrag()}
});
queueElement.addEventListener("keydown",event=>{
  if(!event.target?.classList?.contains("queue-position"))return;
  const key=event.key,pick=key===" "||key==="Enter";
  const count=()=>queueState.length,at=()=>queueIndexOf(queueDrag.slots[queueDrag.to].row.dataset.queueId)+1;
  if(!queueDrag){
    const row=event.target.closest("[data-queue-id]");
    if(!pick||!queueMovable(row))return;
    event.preventDefault();
    startQueueDrag(row,0,true);
    queueAnnounce("Picked up "+queueDrag.title+". Position "+at()+" of "+count()+".");
    return;
  }
  if(!queueDrag.keyboard)return;
  if(pick){event.preventDefault();dropQueueDrag();return}
  const open=queueDrag.slots.map((slot,i)=>queueCurrentRow(slot.row)?-1:i).filter(i=>i>=0);
  const now=open.indexOf(queueDrag.to);
  const next={ArrowUp:open[now-1],ArrowDown:open[now+1],Home:open[0],End:open[open.length-1]};
  if(!(key in next))return;
  event.preventDefault();
  if(next[key]===undefined)return;
  queueDrag.to=next[key];
  paintQueueDrag();
  queueDrag.slots[queueDrag.to].row.scrollIntoView?.({block:"nearest"});
  queueAnnounce("Moved to position "+at()+" of "+count()+".");
});
queueElement.addEventListener("focusout",event=>{
  if(!queueDrag?.keyboard||!event.target?.classList?.contains("queue-position"))return;
  // An update that re-orders the rows takes the focus and gives it straight back.
  setTimeout(()=>{if(queueDrag?.keyboard&&!queueDrag.row.contains(document.activeElement))cancelQueueDrag()},0);
});
// Rows stay draggable elements for assistive naming; the native drag itself is never used.
queueElement.addEventListener("dragstart",event=>{if(event.target?.closest?.("[data-queue-id]"))event.preventDefault()});
// Clicked focus must not hold a row open: it would collapse under the next click (#7791).
queueElement.addEventListener("keyup",event=>{const row=event.target.closest?.(".queue-item");if(row)delete row.dataset.pointer});
queueElement.addEventListener("pointerdown",event=>{
  const pointed=event.target?.closest?.(".queue-item");if(pointed)pointed.dataset.pointer="1";
  if(event.target?.closest?.("[data-queue-action]"))queuePressed=true;
});
// A finger has no hover: tapping a bar opens it and closes the others (#7791).
let queueTouched=false;
queueElement.addEventListener("pointerdown",event=>{queueTouched=event.pointerType==="touch"||event.pointerType==="pen"});
queueElement.addEventListener("click",event=>{
  const row=event.target?.closest?.(".queue-item[data-queue-id]");
  if(!queueTouched||!row||event.target.closest("button,a,input,select,textarea,label,summary,.queue-position,.queue-row-inspect"))return;
  const open=!row.hasAttribute("data-open"),top=row.getBoundingClientRect().top;
  for(const other of queueElement.querySelectorAll("[data-open]"))other.removeAttribute("data-open");
  if(open)row.setAttribute("data-open","");
  window.scrollBy(0,row.getBoundingClientRect().top-top); // a row closing above must not move this one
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
@@MEDIA_KIND_LABEL_JS@@
function clearQueueWatchLinks(){
  for(const row of queueElement.children)row._resetWatchLink?.();
}
function renderQueue(items,revision=queueRevision){
  const queue=queueElement;
  let rows=Array.isArray(items)?items:[];
  if(queuePressed){deferredQueue={rows,revision};return}
  queueRevision=revision;
  queueRows=rows;rows=queueWithMoves(rows,revision);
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
  const delivery=queue.dataset?.deliveryNote||"";
  const key=queueLimit+"|"+playingIndex+"|"+playbackState+delivery+JSON.stringify(rows.map(item=>[
    item.id,item.title,item.duration,item.votes,item.voted,item.contributor,item.source_kind,item.media_kind,item.crawl&&item.crawl.state,item.transfer_receipt,item.channel,item.thumbnail,item.singing,
  ]));
  if(key===queueRenderKey){announceQueueMove();return}
  const focused=document.activeElement;
  const focusedRow=focused?.closest?.("[data-queue-id]");
  const handleFocused=!!focused?.classList?.contains("queue-position");
  const focusTarget=focusedRow&&(focused.dataset?.queueAction||handleFocused)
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
  }else {
    // Display order only: current accepted media is always first. The real
    // ordered queue, action indices and revision remain authoritative.
    const visible=rows.slice(0,queueLimit).map((item,index)=>({item,index}));
    if(playingIndex>=0){
      const slot=visible.findIndex(entry=>entry.index===playingIndex);
      if(slot>=0)visible.unshift(visible.splice(slot,1)[0]);
      else visible.unshift({item:rows[playingIndex],index:playingIndex});
    }
    visible.forEach(({item,index})=>{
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
      position.className="queue-position";position.tabIndex=0;position.setAttribute("role","button");
      text.append(position);
    }
    set(li.children[0].children[4],"textContent",String(index+1).padStart(2,"0"));
    li.dataset.queueDrag="1";li.draggable=true; // the whole bar drags, not only its handle (#7791)
    li.children[0].children[4].dataset.queueDrag="1";
    li.children[0].children[4].draggable=true;
    li.children[0].children[4].title="Drag to reorder Up Next, or press Space then the arrow keys.";
    attr(li.children[0].children[4],"aria-label","Reorder "+itemTitle);
    attr(li,"aria-posinset",String(index+1));
    attr(li,"aria-setsize",String(rows.length));
    const titleNode=li.children[0].children[0];
    set(titleNode,"textContent",itemTitle);
    titleNode.dataset.queueDrag="1";
    titleNode.draggable=true;
    titleNode.title="Drag this title to reorder Up Next, or use Move up and Move down. "+itemTitle;
    const thumbToken=item.source_kind==="youtube"&&/^[0-9a-f]{12}$/.test(id)&&
      typeof item.thumbnail==="string"&&/^[0-9a-f]{16}$/.test(item.thumbnail)?item.thumbnail:null;
    const text=li.children[0];
    let thumbnail=text.children[5];
    if(thumbToken){
      if(!thumbnail){
        thumbnail=document.createElement("img");thumbnail.className="queue-thumbnail";
        thumbnail.alt="";thumbnail.loading="lazy";thumbnail.decoding="async";
        thumbnail.width=64;thumbnail.height=36;
        thumbnail.addEventListener("error",()=>{thumbnail.hidden=true;li.dataset.hasThumbnail="false"});
        text.append(thumbnail);
      }
      if(thumbnail.dataset.token!==thumbToken){
        thumbnail.dataset.token=thumbToken;
        thumbnail.hidden=false;li.dataset.hasThumbnail="true";
        thumbnail.src="/api/link-jobs/thumbnail?id="+id+"&v="+thumbToken;
      }
    }else if(thumbnail){
      thumbnail.remove();li.dataset.hasThumbnail="false";
    }
    set(li.children[0].children[1],"textContent",[item.channel,item.votes?"▲ "+item.votes+" vote"+(item.votes===1?"":"s"):"",mediaKindLabel(item.media_kind),
      item.duration?clock(item.duration):"",item.crawl&&item.crawl.state==="ready"?"Ready":item.crawl&&["indexing","waiting","queued"].includes(item.crawl.state)?"Indexing":"",
      item.singing?"Ready for karaoke":"",item.contributor?"Added by "+item.contributor:"",
      {upload:"File upload",library:"Shared library",link:"Link download",local:"Local media",youtube:"YouTube player",server:"Media server"}[item.source_kind]||"",index===playingIndex?delivery:""].filter(Boolean).join(" · "));
    const playing=index===playingIndex;
    const facts=[["Type",mediaKindLabel(item.media_kind)||"Unknown"],["Length",item.duration?clock(item.duration):"Unknown"],["Source",({upload:"Upload",library:"Shared library",link:"Link",local:"Local",youtube:"YouTube player",server:"Media server"}[item.source_kind]||"Unknown")],["Contributor",item.contributor||"Not recorded"],["Preparation",item.crawl?.state||"Not reported"]];
    if(item.channel)facts.push(["Channel",item.channel]);
    if(item.transfer_receipt)facts.push(...queueTransferFacts({...item.transfer_receipt,kind:item.media_kind},null,"Accepted by queue").filter(([name])=>name!=="Type"));
    appendQueueFacts(li.children[2],facts);
    if(item.source_kind==="youtube"&&/^[0-9a-f]{12}$/.test(id)){
      if(!li._resetWatchLink){
        const links=document.createElement("div");links.className="queue-watch-links";
        const watch=document.createElement("a"),reveal=document.createElement("button");
        watch.className="secondary tiny queue-watch-link";
        watch.href="/api/link-jobs/watch?queue_id="+id;watch.target="_blank";watch.rel="noopener noreferrer";
        watch.title="Open on this device; does not cast to the room.";
        reveal.type="button";reveal.className="secondary tiny";
        let active=null;
        const reset=()=>{
          active?.abort();active=null;
          watch.textContent="Open in YouTube";
          reveal.textContent="Show link";reveal.disabled=false;reveal.hidden=false;
        };
        li._resetWatchLink=reset;
        reset();
        reveal.addEventListener("click",async()=>{
          if(active||!csrf||stalePage||reveal.hidden)return;
          const session=csrf,controller=new AbortController();active=controller;
          const current=()=>active===controller&&csrf===session&&!stalePage&&
            li._resetWatchLink===reset&&Array.from(queue.children).includes(li)&&
            queueState.some(row=>String(row.id)===id&&row.source_kind==="youtube");
          reveal.disabled=true;reveal.textContent="Showing link…";
          const deadline=setTimeout(()=>controller.abort(),5000);
          try{
            const response=await fetch(watch.href+"&format=url",{credentials:"same-origin",cache:"no-store",
              redirect:"error",signal:controller.signal});
            if(!response.ok)throw Error("Link unavailable");
            const data=await response.json();
            if(typeof data.url!=="string"||!/^https:\/\/www\.youtube\.com\/watch\?v=[A-Za-z0-9_-]{11}$/.test(data.url))
              throw Error("Invalid link");
            if(!current())return;
            watch.textContent=data.url;
            reveal.hidden=true;
          }catch(_){
            if(current())reveal.textContent="Retry link";
          }finally{
            clearTimeout(deadline);
            if(active===controller){active=null;reveal.disabled=false}
          }
        });
        links.append(watch,reveal);li.children[2].append(links);
      }
    }else if(li._resetWatchLink){
      li._resetWatchLink();delete li._resetWatchLink;li.children[2].children[1]?.remove();
    }
    if(item.source_kind!=="youtube"&&!li._words){
      const line=document.createElement("div"),words=li._words=document.createElement("button");
      line.className="queue-watch-links";words.type="button";words.className="secondary tiny";words.textContent="Transcript…";
      words.title="Read what is said in this film, or have it written down, without playing it.";
      words.addEventListener("click",()=>window.scTranscript?.(id,li.children[0].children[0].textContent));
      line.append(words);li.children[2].append(line);li.children[2].className+=" with-tools";
    }
    if(li._words){attr(li._words,"aria-label","Transcript of "+itemTitle);if(item.source_kind!=="server")globalThis.scSong?.(li,id,itemTitle)}
    // Playback and preparation state are visible in the bar, not a reason to pin the inspector open.
    li.dataset.expanded="false";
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
      if(i===1)attr(button,"data-entry-action","true");
      else if(button.getAttribute("data-entry-action"))button.removeAttribute("data-entry-action");
      if(i===0)attr(button,"aria-pressed",String(!!item.voted));
      set(button,"title",tips[i]);
      set(button,"className","tiny"+(i===0?" vote"+(item.voted?" on":""):"")
        +([2,3,4,5].includes(i)?" secondary":""));
      set(button,"disabled",(i===2&&index===0)||(i===3&&index===rows.length-1)||(i===4&&index===upNextIndex));
      // Play now would restart the playing item and the host refuses Play next on it.
      set(button,"hidden",playing&&(i===1||i===4));
    });
    nodes.push(li);
    });
  }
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
      button.addEventListener("click",event=>{
      queueLimit+=100;
      queueRenderKey=null;
      renderQueue(queueRows,queueRevision);
      const total=Math.max(queueState.length,queueTotal);
      const shown=Math.min(queueLimit,queueState.length);
      // The playing item stays listed but is not waiting for its turn.
      const waiting=total-(queueState.some(item=>String(item.id)===queuePlayingId)?1:0);
      const countText=queueState.length?(shown<total?`${shown} of ${total} shown`:waiting?`${waiting} waiting`:"Nothing waiting"):"";
      $("queueCount").textContent=countText;
      const next=queueElement.querySelectorAll("[data-queue-id]")[queueLimit-100];
      // A pointer press must not leave that row held open: it would collapse under the next click (#7791).
      if(next&&event?.detail)next.dataset.pointer="1";
      next?.querySelector("button")?.focus();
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
  if(typeof queueDragRerendered==="function")queueDragRerendered();
  if(structural&&focusTarget){
    const row=nodes.find(item=>item.dataset?.queueId===focusTarget.id);
    const target=row&&(focusTarget.action?Array.from(row.children[1].children)
      .find(item=>item.dataset.queueAction===focusTarget.action):row.children[0].children[4]);
    (target||queue).focus({preventScroll:true});
  }
  announceQueueMove();
}
let statusRequest=null,statusTimer=null,statusFailures=0,lastRoomStatusAt=0,statusDue=0;
// #317: set when the screen may be out of date (a long sleep, a lost link); cleared by the next room status.
let roomUnconfirmed=false,hiddenSince=0;
function scheduleRefresh(){
  clearTimeout(statusTimer);
  if(!csrf||stalePage||document.hidden||roomEvents.healthy())return;
  const delay=statusFailures?Math.min(30000,2000*2**statusFailures+Math.random()*500):2000;
  // Never postpone a pending poll (#8948): event-stream retries every 15 s would starve the
  // 30 s backoff, and then nothing ever notices a restart and rejoins.
  const now=Date.now();
  statusDue=statusDue>now?Math.min(statusDue,now+delay):now+delay;
  statusTimer=setTimeout(refresh,Math.max(statusDue,rateDelayUntil)-now);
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
    // Said once, as an update closes the room: an expected gap, not a fault (#8352).
    es.addEventListener("restarting",()=>{if(source===es)env.restarting?.()});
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
  fallback:()=>scheduleRefresh(),restarting:()=>window.scHostRestarting?.(),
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
  const restored=entering&&window.scRestoreOpenLocal?.();
  if(entering&&!(restored&&$("openLocal")?.contains?.(document.activeElement))&&!location.hash)$("homeHeading").focus({preventScroll:true});
  window.scRestoreDrafts?.();
  window.scResumeFind?.();
  window.scSayLostPress?.();
  if(window.scBootReady)window.scBootReady();
}
const linkForm=$("linkForm");
let linkCapabilities={},linkWorkerUnsupported="",linkMagnetUnsupported="",linkWorkerBlocked="",linkMagnetSetup="",linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkPosting=false,linkAttempt=null,linkSignature="",youtubeSearchBusy=false;
function focusContributionControl(id){
  const control=$(id);
  if(control&&!control.disabled)control.focus({preventScroll:true});
}
document.querySelectorAll("[data-home-link]").forEach(link=>link.addEventListener("click",()=>{
  const input=$("linkInput");
  if(input)setTimeout(()=>input.focus({preventScroll:true}),0);
}));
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
  const keys=new Set(),online=new Set(),contradictory=new Set();
  for(const group of result.groups){
    if(!group||!Array.isArray(group.items))return null;
    for(const row of group.items){
      if(!row||typeof row.id!=="string"||!row.id||row.id.length>256)continue;
      const matches=film?group.type==="films"&&norm(row.title)===norm(film[1])&&row.year===Number(film[2])&&!row.show&&row.season==null&&row.episode==null:
        group.type==="episodes"&&norm(row.show)===norm(episode[1])&&row.season===Number(episode[2])&&row.episode===Number(episode[3]);
      if(matches){
        keys.add(row.id);
        if(Array.isArray(row.copies)&&row.copies.some(copy=>copy?.online===true))online.add(row.id);
      }else contradictory.add(row.id);
    }
  }
  if(keys.size!==1)return null;
  const key=[...keys][0];
  return online.has(key)&&!contradictory.has(key)?key:null;
}
async function lookupExternalMesh(query,term){
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),5000);
  try{
    const response=await fetch("/api/search?q="+encodeURIComponent(term)+"&limit=50",{credentials:"same-origin",signal:controller.signal});
    if(!response.ok)return null;
    return exactExternalMeshMatch(query,await response.json());
  }catch(error){
    if(controller.signal.aborted)throw Error("Mesh lookup timed out. Retry safely.");
    throw error;
  }finally{clearTimeout(deadline)}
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
        key=await lookupExternalMesh(current.query,(film||episode)[1]);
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
  if(current!==externalAcquire)return;
  if(!externalAcquireAttempt)externalAcquireAttempt="ext-"+Date.now()+"-"+Math.random().toString(36).slice(2);
  externalAcquireBusy=true;button.disabled=true;say("Identified exact source. Requesting download…");
  const session=csrf;
  try{
    const reply=await post("/api/link-jobs",{url:"https://www.youtube.com/watch?v="+current.id,request_id:externalAcquireAttempt});
    if(csrf===session)say(reply.message||"Download accepted; follow progress in Queue.");
    void refresh();
  }catch(error){if(csrf===session)say(error.message||"Download request failed; retry safely.")}
  finally{externalAcquireBusy=false;button.disabled=!externalAcquire}
});
function updateLinkControls(){
  const search=$("youtubeSearch"),availability=$("youtubeAvailability");
  if(search&&availability){
    const ready=linkCapabilities.youtube_search??linkCapabilities.youtube;
    search.disabled=false;
    availability.hidden=!!ready;
    availability.textContent=ready?"Search YouTube directly; typing stays local.":"YouTube search is unavailable. "+linkWorkerExplanation("youtube");
  }
  const magnetSearch=$("magnetSearch"),magnetAvailability=$("magnetAvailability");
  if(magnetSearch&&magnetAvailability){
    magnetSearch.disabled=false;
    magnetAvailability.hidden=!!linkCapabilities.magnet_search&&!!linkCapabilities.magnet;
    magnetAvailability.textContent=linkCapabilities.magnet_search?(linkCapabilities.magnet?"Search reviewed open films and the addons the host has installed. Make sure you may use what you pick.":"Search and copy magnets now; no qualified download worker available. "+linkWorkerExplanation("magnet")):linkSystemGap("magnet")||"Magnet discovery needs a qualified HTTPS search worker and curl. "+(linkPlatformGap("magnet")||"Download readiness is separate.");
  }
  const input=$("linkInput"),button=$("linkSubmit"),label=$("linkAvailability");
  if(!input||!button||!label)return false;
  const value=String(input.value||"").trim();
  const intent=classifyLink(value),kind=intent.kind;
  const native=kind==="youtube"&&linkCapabilities.youtube_playback===true;
  const refusal=kind?linkRefusal(kind):"";
  const sources=[linkCapabilities.youtube||linkCapabilities.youtube_playback?"YouTube":null,linkCapabilities.magnet?"BitTorrent magnets":null].filter(Boolean);
  const allowed=!!kind&&!refusal;
  input.disabled=linkPosting;
  button.disabled=!allowed||linkPosting;
  button.textContent=linkPosting?"Adding…":"Add";
  if(native){
    label.textContent="Ready to queue for the TV's YouTube player (adverts may play); no download needed.";
  }else if(linkStorageAvailable===false){
    label.textContent=LINK_STORAGE_BUSY;
  }else if(value&&!kind){
    label.textContent=intent.message;
  }else if(refusal){
    label.textContent=refusal;
  }else if(kind&&linkWaitsForWorker(kind)){
    label.textContent=linkSourceName(kind)+" recognised. You can add it now; it waits in Up Next until the download worker is ready. "+linkWorkerExplanation(kind);
  }else if(kind){
    label.textContent=linkSourceName(kind)+" recognised. Ready to request download; playback will not be interrupted.";
  }else{
    label.textContent=sources.length?"Available: "+sources.join(" and ")+".":linkSystemGap("magnet")||"Downloads are not ready. Ask the host to enable guest downloads in Settings → Shared room, or check the acquisition worker in Settings → Maintenance. "+(linkPlatformGap("magnet")||"You can still add files or use shared libraries.");
  }
  return !button.disabled;
}
// Advisory preflight only; the server remains the validation/policy authority.
function classifyLink(text){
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
// Search and downloads are both impossible here: nothing the host installs can help.
function linkSystemGap(kind){
  const system=typeof linkWorkerUnsupported!=="undefined"&&linkWorkerUnsupported||(kind==="magnet"&&typeof linkMagnetUnsupported!=="undefined"?linkMagnetUnsupported:"");
  const name=(kind==="magnet"?"Magnet":"YouTube")+" search and downloads are not available",rest=(kind==="youtube"?" Choose a Cast TV and a pasted YouTube link plays in the TV's own YouTube app.":"")+" You can still add files or use shared libraries.";
  if(system)return name+" in SmoothCast for "+system+" yet."+rest;
  return linkBlocked()==="all"?name+(kind==="magnet"?" here. On Ubuntu they work only in SmoothCast's .deb package with its own helper":" on this Ubuntu version yet")+", because Ubuntu limits the isolation they need."+rest:"";
}
// The host's computer is setting magnet downloads up by itself, so nobody has to do anything.
function linkIsPreparing(kind){return kind==="magnet"&&typeof linkMagnetSetup!=="undefined"&&linkMagnetSetup==="preparing"}
function linkBlocked(){return typeof linkWorkerBlocked==="undefined"?"":linkWorkerBlocked}
function linkPlatformGap(kind){
  return linkSystemGap(kind)||(kind==="magnet"&&linkBlocked()==="downloads"?"Magnet downloads are not available here. On Ubuntu they work only in SmoothCast's .deb package with its own helper, because Ubuntu limits the isolation they need. You can still add files or use shared libraries.":"");
}
function linkWorkerExplanation(kind){
  const gap=linkPlatformGap(kind);if(gap)return gap;
  const owner=typeof linkOwnerEnabled==="undefined"?null:linkOwnerEnabled;
  const prerequisites=typeof linkLocalPrerequisites==="undefined"?null:linkLocalPrerequisites;
  if(owner?.[kind]===false)return "Ask the host to enable guest downloads in Settings → Shared room on the SmoothCast computer.";
  if(linkIsPreparing(kind))return "Getting magnet downloads ready… You can keep the link here.";
  const local=prerequisites?.[kind],missing=[];
  if(local?.engine===false)missing.push(kind==="youtube"?"yt-dlp":"aria2c");
  if(local?.probe===false)missing.push("FFprobe");
  if(local?.isolation===false)missing.push("isolated worker launcher");
  const setup=kind==="magnet"?"BitTorrent peer setup (Settings → Maintenance → Check again, or smoothcast --link-check --setup-peer)":"Set up link isolation";
  if(missing.length)return "No eligible worker is currently available. Host prerequisites missing at startup: "+missing.join(", ")+". Ask the host to install them on the SmoothCast computer, run "+setup+", then restart SmoothCast if this message stays.";
  return "Ask the host to check the acquisition worker: "+setup+". You can keep the link here.";
}
const LINK_STORAGE_BUSY="Download storage is busy or unavailable. Ask whoever runs SmoothCast to check it and restart the room. Existing media is preserved.";
const linkSourceName=kind=>kind==="youtube"?"YouTube":"BitTorrent magnets";
// #10581: the host allows this kind but no worker is ready, so an add is kept as a waiting row.
function linkWaitsForWorker(kind){
  return linkCapabilities[kind]!==true&&linkOwnerEnabled?.[kind]===true&&linkStorageAvailable===true;
}
// Why this viewer cannot add this kind of link right now; empty when they can.
function linkRefusal(kind){
  if(kind==="youtube"&&linkCapabilities.youtube_playback===true)return "";
  if(linkStorageAvailable===false)return LINK_STORAGE_BUSY;
  return linkCapabilities[kind]||linkWaitsForWorker(kind)?"":linkSourceName(kind)+" unavailable in this room. "+linkWorkerExplanation(kind);
}
function hostLinkReadiness(state){
  const describe=kind=>{
    if(kind==="magnet"&&state.link_magnet_unsupported)return "Not available on "+state.link_magnet_unsupported+" yet";
    if(state.link_worker_unsupported)return "Not available on "+state.link_worker_unsupported+" yet";
    const blocked=state.link_worker_blocked;
    if(blocked==="all")return kind==="magnet"?"On Ubuntu this needs the .deb package":"Not available on this Ubuntu version yet";
    if(blocked&&kind==="magnet")return (state.magnet_search_available?"Search only; d":"D")+"ownloads on Ubuntu need the .deb package";
    if(state.link_owner_enabled?.[kind]===false)return "Off";
    if(state.link_storage_available===false)return "Storage unavailable";
    if(state.link_capabilities?.[kind]===true)return "Ready";
    if(state.link_deferred_kinds?.includes(kind))return "Waiting for downloads to finish";
    if(kind==="magnet"&&state.link_magnet_setup==="preparing")return "Getting ready";
    const local=state.link_local_prerequisites?.[kind],missing=[];
    if(local?.engine===false)missing.push(kind==="magnet"?"aria2c":"yt-dlp");
    if(local?.probe===false)missing.push("FFprobe");
    if(local?.isolation===false)missing.push("isolation");
    if(missing.length)return "Missing "+missing.join(", ");
    if(kind==="magnet"?state.magnet_search_available:state.link_search_available)return "Search only";
    return state.link_owner_enabled?.[kind]===true?"Not ready":"Unknown";
  };
  return "Local downloads: YouTube — "+describe("youtube")+" · BitTorrent — "+describe("magnet");
}
function renderHostLinkReadiness(state){
  const label=$("hostLinkLiveStatus");
  if(!label)return;
  const text=hostLinkReadiness(state);
  if(label.textContent!==text)label.textContent=text;
}
function renderLinkJobs(state){
  linkCapabilities={...(state.link_capabilities||{}),youtube_search:state.link_search_available,magnet_search:state.magnet_search_available,auto_search:state.find_auto_search,
    youtube_playback:state.youtube_playback_available===true};
  linkOwnerEnabled=state.link_owner_enabled||null;
  linkWorkerUnsupported=state.link_worker_unsupported||"";
  linkMagnetUnsupported=state.link_magnet_unsupported||"";
  linkWorkerBlocked=state.link_worker_blocked||"";
  linkMagnetSetup=state.link_magnet_setup||"";
  linkLocalPrerequisites=state.link_local_prerequisites||null;
  linkStorageAvailable=state.link_storage_available;
  renderHostLinkReadiness(state);
  updateLinkControls();
  globalThis.scFindPaint?.();
  // User cancellation is not an interrupted transfer, even if the backend permits retry in other cases.
  const retry="retry";
  const jobs=Array.isArray(state.link_jobs)?state.link_jobs.slice(-24).map(source=>{
    const job={...source};
    const actions=[[retry,job.can_retry,"Retry"],["cancel",job.can_cancel,"Cancel"]];
    const action=actions.find(([verb,enabled])=>enabled&&(verb!==retry||job.stage!=="cancelled"||job.interrupted));
    return {...job,can_retry:action?.[0]===retry,queueStatus:job.interrupted?"Interrupted":null,
      queueAction:action?{verb:action[0],label:action[2]}:null};
  }):[];
  const signature=JSON.stringify(jobs);
  if(signature===linkSignature)return;linkSignature=signature;
  // The queue is the only presentation of acquisition jobs; never open the entry form.
  queueLinkJobs=jobs.filter(job=>!job.superseded&&job.stage!=="ready"&&(job.stage!=="cancelled"||(job.interrupted&&job.can_retry)));
  paintIncomingSoon();
}
if(linkForm&&typeof linkForm.addEventListener==="function"){
  $("linkInput").addEventListener("input",updateLinkControls);
  linkForm.addEventListener("submit",async event=>{
    event.preventDefault();if(!updateLinkControls())return;
    const url=$("linkInput").value.trim();if(!url)return;
    showError("linkFeedback","Sending to the SmoothCast computer…");
    try{
      const message=await sendLink(url);
      $("linkInput").value="";updateLinkControls();showError("linkFeedback",message);
    }catch(error){showError("linkFeedback",error.message)}
  });
}
// The one add route for a pasted link; the same request id is reused when the same link is retried.
async function sendLink(url){
  if(!linkAttempt||linkAttempt.url!==url)linkAttempt={url,id:"link-"+Date.now()+"-"+Math.random().toString(36).slice(2),
    native:linkCapabilities.youtube_playback===true&&url.startsWith("https://")};
  linkPosting=true;updateLinkControls();
  try{
    const result=await post(linkAttempt.native?"/api/link-jobs/playback":"/api/link-jobs",{url,request_id:linkAttempt.id});
    linkAttempt=null;void refresh();
    return result.message||"Download accepted";
  }finally{linkPosting=false;updateLinkControls()}
}
// #9362: the Live pane's link box, beside Open. Same preflight and add route as the box in Up Next.
const liveLinkForm=$("liveLinkForm");
if(liveLinkForm&&typeof liveLinkForm.addEventListener==="function"){
  const input=$("liveLinkInput"),status=$("liveLinkStatus");
  // Keep the normal status short. Host troubleshooting remains accessible on demand.
  const feedback=$("liveLinkFeedback"),details=$("liveLinkDetails"),explanation=$("liveLinkExplanation");
  const say=(text,bad,detail="",invalid=bad)=>{
    status.textContent=text;status.hidden=!text;status.dataset.tone=bad?"error":"";
    details.open=false;details.hidden=!detail;explanation.textContent=detail;
    feedback.hidden=!text;
    input.setAttribute("aria-invalid",invalid?"true":"false");
  };
  input.addEventListener("input",()=>say(""));
  liveLinkForm.addEventListener("submit",async event=>{
    event.preventDefault();if(linkPosting||stalePage)return;
    let url=input.value.trim();
    // Magnets copied with a long tracker list shrink to their canonical form (#9125).
    if(url.length>1500)url=magnetFromText(url)||url;
    const intent=classifyLink(url);
    const problem=intent.kind?linkRefusal(intent.kind):intent.message||"Paste a YouTube video or magnet link first.";
    if(problem){
      const unavailable=intent.kind?linkSourceName(intent.kind)+" unavailable in this room.":"";
      if(unavailable&&problem.startsWith(unavailable+" ")){
        say(unavailable,true,problem.slice(unavailable.length+1),false);
      }else if(intent.kind&&problem===LINK_STORAGE_BUSY){
        say("Download storage unavailable.",true,problem,false);
      }else say(problem,true);
      input.focus();return;
    }
    say("Sending to the SmoothCast computer…");
    try{const message=await sendLink(url);input.value="";say(message)}
    catch(error){say(error.message,true)}
  });
}
let libraryCopySignature="";
function renderLibraryCopies(state){
  const list=$("libraryCopyRows");if(!list)return;
  const rows=Array.isArray(state.library_copies)?state.library_copies.slice(-24).reverse():null;
  const panel=$("libraryCopiesPanel");if(panel)panel.hidden=!rows?.some(row=>row.stage!=="copying"&&row.stage!=="ready");
  queueLibraryCopies=(rows||[]).filter(row=>row.stage!=="ready"&&row.stage!=="cancelled");paintIncomingSoon();
  const signature=JSON.stringify(rows);if(signature===libraryCopySignature)return;libraryCopySignature=signature;
  if(!rows||!rows.length){list.replaceChildren();return}
  const labels={copying:"Copying and verifying media",waiting:"Waiting for the other computer",ready:"Queue accepted",failed:"Copy failed — try again from Find",cancelled:"Cancelled",uncertain:"Queue acceptance uncertain — check Up Next"};
  list.replaceChildren(...rows.filter(row=>row.stage!=="copying"&&row.stage!=="ready").map(row=>{
    const li=document.createElement("li"),title=document.createElement("strong"),detail=document.createElement("p");
    title.textContent=row.title||"Shared media";
    detail.className="field-hint";
    detail.textContent=[labels[row.stage]||"Unknown status",row.origin?"Requested from "+row.origin:"",row.contributor?"Added by "+row.contributor:""].filter(Boolean).join(" · ");
    li.append(title,detail);return li;
  }));
}
let queueLinkJobs=[],queueLibraryCopies=[];const linkCancelling=new Set(),linkRetrying=new Set(),linkRemoving=new Set(),linkInFlight=new Set();
// Declared before paintIncoming() prunes it: a later top-level const would be in its TDZ if a paint ran during load.
const transferMeters=new Map();
// Queue rows are the sole presentation of these owner-checked actions.
async function actOnQueueLink(job){
  const {id,verb}=job,pending=verb==="retry"?linkRetrying:verb==="remove"?linkRemoving:linkCancelling;
  if(linkInFlight.has(id)||linkRetrying.has(id)||linkRemoving.has(id)||linkCancelling.has(id))return;
  const say=text=>{showError("linkFeedback",text);const f=$("queueFeedback");if(f)f.textContent=text};
  linkInFlight.add(id);pending.add(id);say(verb==="retry"?"Retrying download…":verb==="remove"?"Removing failed download…":"Cancelling download…");paintIncomingSoon();
  try{
    const reply=await post("/api/link-jobs/"+verb,{id});
    say(reply.message||(verb==="retry"?"Retry accepted":verb==="remove"?"Failed download removed":"Cancellation requested"));
  }catch(error){pending.delete(id);say(error.message)}
  finally{linkInFlight.delete(id)}
  paintIncomingSoon();void refresh();
}
let roomTransferSignature=null,serverTransfers=[],localUploads=[],localUploadIndex=0,nowRow=null,incomingPaint=0,dismissedExternalQueueKey=null;
const INCOMING_CHIPS={copying:"Copying from peer",pending:"Waiting to download",blocked:"Waiting for a download worker",resolving:"Finding source",downloading:"Downloading",queueing:"Adding to Up Next",failed:"Failed",delivery_uncertain:"Queue status uncertain",uncertain:"Queue status uncertain",waiting:"Waiting",paused:"Paused — resume available",cancelled:"Cancelled",retry:"Delivery needs retry",receiving:"Uploading",buffering:"Starting playback",verifying:"Checking",submitting:"Requesting delivery",awaiting_acceptance:"Awaiting host",receipt_pending:"Media saved · receipt pending"};
const INCOMING_ATTENTION=new Set(["blocked","paused","retry","receipt_pending","failed","delivery_uncertain","uncertain"]);
const NOW_CHIPS={PLAYING:"Playing",PAUSED:"Paused",BUFFERING:"Buffering",IDLE:"Preparing"};
// How the confirmed cast is being delivered, when that is not the original file (#8200).
function deliveryNote(state){
  const f=state&&state.cast_feedback;
  return f&&f.state==="confirmed"&&f.receiver===state.receiver&&!state.external_view&&f.rung!=="direct"&&
    typeof f.rung_reason==="string"?f.rung_reason:"";
}
function renderRoomTransfers(state){
  const delivery=deliveryNote(state);
  if(typeof queueElement!=="undefined"&&queueElement?.dataset)queueElement.dataset.deliveryNote=delivery;
  const rows=Array.isArray(state.room_transfers)?state.room_transfers.slice(0,24):[];
  const signature=JSON.stringify(rows);
  if(signature!==roomTransferSignature){roomTransferSignature=signature;serverTransfers=rows}
  const active=state.active||state.preparing;
  const title=state.title||(state.active?"Media title unavailable":"Preparing playback…");
  const dismissKey=state.active&&state.external_view&&state.state==="PAUSED"?
    JSON.stringify([state.session_id,state.receiver,state.external_app,title]):null;
  if(dismissKey!==dismissedExternalQueueKey)dismissedExternalQueueKey=null;
  nowRow=active&&(!dismissKey||dismissKey!==dismissedExternalQueueKey)?{id:"now",cls:"now",title,
    stage:state.preparing&&!state.active?"IDLE":String(state.state||"PLAYING"),
    note:[state.external_view?"External · "+(state.external_app||"another app"):"",state.receiver?"Playing on "+state.receiver:"",delivery].filter(Boolean).join(" · "),pos:Number(state.position)||0,dur:Number(state.duration)||0,
    remove:dismissKey?{kind:"external",key:dismissKey}:null}:null;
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
  if(row.kind==="magnet"){
    facts.push(["Live peers",row.peers?.fact||"Not reported"],["Catalogue size",Number.isSafeInteger(row.catalogueSize)&&row.catalogueSize>0?fileUnits(row.catalogueSize):"Unknown"],
      ["Seeds at search",Number.isSafeInteger(row.searchSeeds)&&row.searchSeeds>=0&&Number.isFinite(row.searchSeedsAt)&&row.searchSeedsAt>0?row.searchSeeds+" (tracker observation; not live)":"Unknown"],
      ["Verified prefix",row.stage==="downloading"&&Number.isSafeInteger(row.playable)&&row.playable>0?fileUnits(row.playable):"Not reported"],
      ["Verified tail window",row.stage==="downloading"&&row.tailReady===true?"Present":"Not established"],
      ["Container duration",Number.isFinite(row.containerDuration)&&row.containerDuration>0?clock(row.containerDuration)+" (declared movie timeline)":"Unknown"],
      ["Early playback","Not available yet"]);
  }
  if(row.local)for(const [name,id] of [["Operation","transferOperation"],["Elapsed","transferElapsed"],["In flight","transferInFlight"],["Host response","transferResponse"],["Delivery","transferDelivery"],["Confirmed offset","transferAck"],["Room speaker","transferRoomState"],["Route destination","transferDestination"],["Current stage","transferStage"],["Recent activity","transferEvents"]])facts.push([name,$(id)?.textContent||"—"]);
  else if(Number.isFinite(row.elapsed))facts.push(["Elapsed",clock(row.elapsed)]);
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
  // Status may omit or change a job while its HTTP action is unresolved.
  // Keep the transport fence until settlement; prune accepted markers before rendering.
  for(const [pending,allowed] of [[linkCancelling,"can_cancel"],[linkRetrying,"can_retry"],[linkRemoving,"can_remove"]])for(const id of pending)if(!linkInFlight.has(id)&&!queueLinkJobs.some(j=>String(j.id)===id&&j[allowed]))pending.delete(id);
  const byId=new Map(localUploads.filter(l=>l?.transferId).map(l=>[l.transferId,l]));
  const seen=new Set(serverTransfers.map(r=>r.id));
  const rows=[];
  // A current queue entry already carries aria-current and its own playback label.
  // Match the authoritative queue identity, never a filename/title (repeats are valid).
  const acceptedCurrent=q.querySelector(':scope > li[data-queue-id][aria-current="true"]');
  if(nowRow&&!acceptedCurrent)rows.push(nowRow);
  for(const r of serverTransfers){
    const own=byId.get(r.id);
    const stage=r.stage!=="receipt_pending"&&own&&["paused","retry"].includes(own.stage)?own.stage:r.stage;
    rows.push({id:"s"+r.id,cls:"incoming",title:r.title||"Incoming media",stage,
      received:Number(r.received)||0,size:Number(r.size)||0,kind:r.media_kind,source:own?"This device → room":"Guest → room",local:!!own&&own===localUploads[localUploadIndex]&&stage!=="waiting",
      committed:Number.isSafeInteger(r.committed)&&r.committed>=0&&r.committed<=r.received?r.committed:null,
      note:[own?"From this device":"",r.batch_total>1?"File "+r.batch_index+" of "+r.batch_total:"",r.intent==="queue"?"Up Next":"Play now"].filter(Boolean).join(" · "),
      cancel:own?{kind:"upload"}:null});
  }
  localUploads.forEach((l,i)=>{if(l&&!seen.has(l.transferId))rows.push({id:"l"+i+"|"+l.name,cls:"incoming",title:l.name,stage:l.stage,
    received:l.received,size:l.size,kind:/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(l.name)?"audio":"video",source:"This device → room",local:i===localUploadIndex&&l.stage!=="waiting",note:"From this device",cancel:{kind:"upload"}})});
  for(const job of queueLinkJobs){
    const type=job.kind==="youtube"?"YouTube":job.kind==="magnet"?"BitTorrent":"Link";
    const verb=job.can_retry?"retry":job.can_cancel?"cancel":null;
    // A platform or host-setting reason replaces the setup advice, which could not help there.
    const reason=job.stage==="blocked"&&(linkPlatformGap(job.kind)||(linkOwnerEnabled?.[job.kind]===false&&linkWorkerExplanation(job.kind)))||job.error;
    // The torrent engine counts an address it is still trying as a connection, so only seeds are called connected.
    const open=job.connections,seeds=job.live_seeds||0,several=(n,word)=>n+" "+word+(n===1?"":"s");
    const peers=job.kind!=="magnet"||!["resolving","downloading"].includes(job.stage)||!Number.isSafeInteger(open)?null
      :!open?{line:"No peers connected right now. Still looking.",fact:"None"}
      :{line:seeds?several(seeds,"seed")+" connected":"Trying "+several(open,"peer"),
        fact:(seeds?several(seeds,"seed"):"No seed")+" connected; "+several(open,"connection")+" open or being tried"};
    rows.push({id:"j"+job.id,cls:"incoming",title:job.title||type+" download",stage:job.stage,
      status:job.interrupted?"Interrupted":job.stage==="resolving"?(job.kind==="magnet"?"Finding torrent peers":"Resolving video"):null,
      received:Number.isSafeInteger(job.received)?job.received:null,size:Number.isSafeInteger(job.total)?job.total:0,
      rate:job.rate,elapsed:job.elapsed,kind:job.kind,source:job.executor||"Room host",
      catalogueSize:job.catalogue_size,peers,searchSeeds:job.search_seeds,searchSeedsAt:job.search_seeds_at,
      playable:job.playable,tailReady:job.tail_ready,containerDuration:job.container_duration,
      note:reason?type+" · "+reason:type+" download"+(Number.isFinite(job.container_duration)&&job.container_duration>0?" · "+clock(job.container_duration)+" (container)":""),
      cancel:verb?{kind:"link",id:String(job.id),verb}:null,cancelling:!!job.cancelling,
      remove:(job.stage==="failed"||job.stage==="blocked")&&job.can_remove?{kind:"link",id:String(job.id),verb:"remove"}:null,
      watch:job.kind==="youtube"&&job.stage==="failed"&&job.can_watch===true&&/^[0-9a-f]{24}$/.test(String(job.id))?String(job.id):null});
    if(job.queueStatus)rows[rows.length-1].status=job.queueStatus;
    if(job.queueAction)rows[rows.length-1].cancel={kind:"link",id:String(job.id),verb:job.queueAction.verb,label:job.queueAction.label};
  }
  for(const copy of queueLibraryCopies)rows.push({id:"m"+copy.id,cls:"incoming",title:copy.title||"Shared media",stage:copy.stage,
    received:Number.isSafeInteger(copy.received)?copy.received:null,size:Number.isSafeInteger(copy.size)?copy.size:0,
    source:copy.origin||"Mesh peer",status:copy.stage==="copying"&&copy.origin&&copy.origin!=="another computer"?"Copying from "+copy.origin:undefined,note:copy.stage==="failed"?"Copy failed · Try again from Find":copy.origin?"From "+copy.origin:"Shared-library copy"});
  const transfers=rows.filter(row=>row.cls==="incoming"&&!(["failed","uncertain","delivery_uncertain"].includes(row.stage)));
  const badge=$("barTransfers");
  if(badge){
    const attention=transfers.some(row=>INCOMING_ATTENTION.has(row.stage));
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
    const attention=rows.some(row=>INCOMING_ATTENTION.has(row.stage));
    const copy=count?count+" pending item"+(count===1?"":"s")+(attention?" · Needs attention":" · Progress below"):"No pending items";
    if(summary.textContent!==copy)summary.textContent=copy;
  }
  // YouTube acquisition is not a playable queue item. Keep it below committed
  // Up Next rows until the owner has accepted the verified file.
  rows.sort((a,b)=>Number(a.kind==="youtube")-Number(b.kind==="youtube"));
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
        if(target.kind==="link")return actOnQueueLink(target);
        else{$("cancelUpload").click();paintIncomingSoon()}
      });
      const remove=document.createElement("button");remove.type="button";remove.className="secondary tiny queue-remove-action";remove.hidden=true;
      remove.addEventListener("click",()=>{
        const target=li._remove;if(!target||remove.disabled)return;
        if(target.kind!=="external")return actOnQueueLink(target);
        if(nowRow?.remove?.key!==target.key)return;
        if(document.activeElement===remove)$("openUploadEntry")?.focus({preventScroll:true});
        const feedback=$("queueFeedback");
        if(feedback)feedback.textContent="Paused external playback hidden from this Queue.";
        dismissedExternalQueueKey=target.key;nowRow=null;paintIncomingSoon();
      });
      const watch=document.createElement("a");watch.className="secondary tiny";watch.hidden=true;
      watch.target="_blank";watch.rel="noopener noreferrer";watch.textContent="Open in YouTube";
      watch.title="Open the official YouTube player on this device, including any adverts. This does not cast to the room.";
      const native=document.createElement("button");native.type="button";native.className="secondary tiny";native.hidden=true;
      native.textContent="Queue for TV";
      native.addEventListener("click",async()=>{
        const id=li._native;if(!id||native.disabled||linkInFlight.has(id))return;
        linkInFlight.add(id);paintIncomingSoon();
        try{
          const result=await post("/api/link-jobs/playback",{id,request_id:"native-"+id});
          showError("queueFeedback",result.message||"Queued for YouTube playback");
        }catch(error){showError("queueFeedback",error.message)}
        finally{linkInFlight.delete(id);paintIncomingSoon();void refresh()}
      });
      side.append(chip,stop,remove,watch,native);
      const inspect=document.createElement("div");inspect.className="queue-row-inspect";
      li.append(text,side,document.createElement("progress"),inspect);li.tabIndex=0;
    }
    old.delete(row.id);
    const [text,side,meter,inspect]=li.children,chip=side.firstChild;
    // Keep transfer progress and actions visible while the detailed inspector is closed.
    li.dataset.expanded="false";
    li.dataset.linkTail=row.kind==="youtube"?"1":"0";
    const watch=side.children[3];
    watch.hidden=!row.watch;
    if(row.watch){
      watch.href="/api/link-jobs/watch?id="+row.watch;
      watch.setAttribute("aria-label","Open "+row.title+" in YouTube on this device");
    }else watch.removeAttribute("href");
    const native=side.children[4];
    li._native=row.watch&&typeof linkCapabilities!=="undefined"&&linkCapabilities.youtube_playback===true?row.watch:null;
    native.hidden=!li._native;native.disabled=!!li._native&&linkInFlight.has(li._native);
    native.setAttribute("aria-label","Queue "+row.title+" for the TV's YouTube player");
    const upload=row.cls==="incoming",known=Number.isFinite(row.received)&&row.received>=0&&row.size>0&&row.received<=row.size,pct=known?Math.floor(row.received*100/row.size):null;
    const byteProgress=upload&&["receiving","buffering","paused","retry","downloading","copying"].includes(row.stage);
    const label=upload?(row.status||INCOMING_CHIPS[row.stage]||"Waiting")+(byteProgress&&pct!==null?" "+pct+"%":""):(NOW_CHIPS[row.stage]||"Playing");
    if(text.children[0].textContent!==row.title)text.children[0].textContent=row.title;
    const m=byteProgress&&Number.isFinite(row.received)&&["receiving","buffering","copying"].includes(row.stage)?meterTransfer(row.id+"|"+(row.source||""),row.received,performance.now()):null;
    const rate=Number.isFinite(row.rate)&&row.rate>0?row.rate:m?.rate;
    const live=byteProgress&&Number.isFinite(row.received)?[
      known?fileUnits(row.received)+" / "+fileUnits(row.size):fileUnits(row.received)+" received",
      Number.isFinite(rate)&&rate>0?(rate/1048576).toFixed(1)+" MiB/s":"",
      known&&Number.isFinite(rate)&&rate>0&&row.received<row.size?clock((row.size-row.received)/rate)+" left":""
    ].filter(Boolean).join(" · "):"";
    const durable=row.committed!==null&&row.committed!==undefined?"Durably saved "+fileUnits(row.committed):"";
    const detail=[row.note,live,row.peers?.line,durable].filter(Boolean).join(" · ");
    if(text.children[1].textContent!==detail)text.children[1].textContent=detail;
    appendQueueFacts(inspect,upload?queueTransferFacts(row,rate,label):[["Status",label],["Position",clock(row.pos)],["Length",row.dur>0?clock(row.dur):"Unknown"],["Route",row.note||"Not reported"]]);
    if(chip.textContent!==label)chip.textContent=label;
    chip.title=upload?"Current transfer stage reported by the room. Percentages measure received bytes, not queue acceptance.":"Current playback state reported by the room.";
    if(li.dataset.stage!==row.stage)li.dataset.stage=row.stage;
    li.setAttribute("aria-label",row.title+": "+label);
    if(row.cls==="now")li.setAttribute("aria-current","true");
    // A progressive Play-now upload is the cast itself: no Cancel there, the host refuses it.
    const stop=side.children[1],cancellable=!!row.cancel&&upload&&!["buffering","submitting","awaiting_acceptance","queueing","receipt_pending"].includes(row.stage);
    li._cancel=cancellable?row.cancel:null;stop.hidden=!cancellable;
    if(cancellable){
      const retry=row.cancel.verb==="retry";
      const busyCancel=row.cancel.kind==="link"?(retry?linkRetrying.has(row.cancel.id):row.cancelling||linkCancelling.has(row.cancel.id)):cancelUpload;
      const caption=retry?(busyCancel?"Retrying…":row.cancel.label||"Retry"):(busyCancel?"Cancelling…":row.cancel.label||"Cancel"),name=row.cancel.kind==="link"?"download":batchTotal>1||localUploads.length>1?"upload (this and remaining files in the batch)":"upload";
      if(stop.textContent!==caption)stop.textContent=caption;
      stop.disabled=busyCancel||(row.cancel.kind==="link"&&(linkInFlight.has(row.cancel.id)||linkRemoving.has(row.cancel.id)||linkCancelling.has(row.cancel.id)||linkRetrying.has(row.cancel.id)));
      const aria=(retry?"Retry ":"Cancel ")+name+" of "+row.title;if(stop.getAttribute("aria-label")!==aria)stop.setAttribute("aria-label",aria);
      stop.title=aria+". This does not remove media already accepted into Up Next.";
    }
    const remove=side.children[2];
    li._remove=row.remove||null;remove.hidden=!li._remove;
    if(li._remove?.kind==="external"){
      remove.textContent="Remove";remove.disabled=false;
      remove.setAttribute("aria-label","Remove paused external playback from Queue: "+row.title);
      remove.title="Hide this paused item from this Queue view without stopping playback.";
    }else if(li._remove){
      const id=li._remove.id,busy=linkRemoving.has(id);
      remove.textContent=busy?"Removing…":"Remove";
      remove.disabled=busy||linkInFlight.has(id)||linkRetrying.has(id)||linkCancelling.has(id);
      remove.setAttribute("aria-label",(row.stage==="blocked"?"Remove waiting download of ":"Remove failed download of ")+row.title);
      remove.title="Remove this download receipt; does not remove media in Up Next.";
    }
    const total=upload?row.size:row.dur,value=upload?row.received:row.pos;
    meter.title=upload?"Received bytes only; media checks and queue acceptance can follow.":"Playback progress against the known duration.";
    meter.hidden=upload?!byteProgress&&row.stage!=="resolving":!(total>0);
    if(total>0&&Number.isFinite(value)&&value>=0&&value<=total){if(meter.max!==total)meter.max=total;if(!meter.hasAttribute("value")||meter.value!==value)meter.value=value}
    else if(meter.hasAttribute("value"))meter.removeAttribute("value");
    const firstTail=rows.findIndex(r=>r.kind==="youtube");
    const position=row.kind==="youtube"
      ?Array.from(q.children).filter(node=>node.dataset.linkTail!=="1").length+index-firstTail:index+(acceptedCurrent?1:0);
    const current=q.children[position]||null;
    if(current!==li)q.insertBefore(li,current);
  });
  for(const li of old.values())li.remove();
  for(const id of Array.from(transferMeters.keys()))if(!rows.some(r=>r.id===id||r.id+"|"+(r.source||"")===id))transferMeters.delete(id);
}
function playbackFeedback(state){
  const feedback=state.cast_feedback;
  if(feedback&&feedback.receiver===state.receiver&&typeof feedback.message==="string"){
    if(feedback.state==="failed")return "Cast failed: "+feedback.message;
    if(feedback.state==="unreachable")return feedback.message;
    if(feedback.state==="cancelled")return feedback.message;
    if(feedback.state==="preparing"&&state.busy)return feedback.message;
  }
  return "";
}
function quickCastDestinationCopy(receiver){
  return receiver?"Selected screen: "+receiver+". SmoothCast checks availability before sending any file.":
    "No screen selected. Choose one before casting, or add your file to Up Next instead.";
}
// Owned cast only: R is the requested source start, never derived from the position.
function roomTimelineCopy(s){
  if(!s.active||s.external_view||s.state==="EXTERNAL")return "";
  const known=v=>typeof v==="number"&&Number.isFinite(v)&&v>=0,length=known(s.duration)&&s.duration>0?s.duration:0,parts=[];
  const start=sourceResumeStart(s);
  if(start!==null)parts.push("Resume from "+clock(start));
  if(known(s.position))parts.push("Position "+clock(s.position));
  if(length)parts.push("Length "+clock(length)+(s.duration_provisional?" (estimated)":""));
  return parts.join(" · ");
}
function renderQueueDestination(state){
  const quickStatus=$("quickCastStatus"),quickCopy=quickCastDestinationCopy(state.receiver);
  if(quickStatus&&quickStatus.textContent!==quickCopy)quickStatus.textContent=quickCopy;
  const mesh=$("queueMeshLink");
  const target=state.receiver||"No casting target selected";
  const timeline=roomTimelineCopy(state);
  const playing=playbackFeedback(state)||(state.state_label||"Playback state unavailable")+(state.active&&state.title?" · "+state.title:"")+(timeline?" · "+timeline:"");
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
  // The playing item stays listed but is not waiting for its turn.
  const waiting=total-(rows.some(item=>String(item.id)===queuePlayingId)?1:0);
  const text=rows.length?(shown<total?`${shown} of ${total} shown`:waiting?`${waiting} waiting`:"Nothing waiting"):"";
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
// #5042: master output levels for the Live pane, straight from the room status
// feed (no extra polling). The server holds the peaks and the clip latch, so the
// client only paints; a null payload means "metering unavailable", never a fake
// level. Levels are dBFS clamped into [floor, 0] and mapped to a percentage.
function meterPercent(value,floor){
  if(typeof value!=="number"||!Number.isFinite(value))return null;
  const low=typeof floor==="number"&&Number.isFinite(floor)?floor:-60;
  const clamped=Math.max(low,Math.min(0,value));
  return Math.round((clamped-low)/(0-low)*100);
}
function meterPaint(id,percent){
  const el=$(id);if(!el)return;
  el.style.setProperty("--level",percent===null?"0%":percent+"%");
  el.style.setProperty("--peak",percent===null?"0%":percent+"%");
  el.classList.toggle("live",percent!==null);
}
// The status feed is sparse (at most every 10 s while nothing changes), so each
// reading carries the analysed windows that follow it; step through those in time
// with playback. Measured audio only: past the last frame the meter becomes unavailable.
let levelsAnim=null;
function levelsFrame(l,row,index){
  const [left,right,peakLeft,peakRight,clip,inL,inR,net,reduction,clipL,clipR]=row;
  const out={...l,l:left,r:right,peak_l:peakLeft,peak_r:peakRight,clip:!!clip,
    clip_l:clipL===undefined?!!clip&&peakLeft>=-1:!!clipL,
    clip_r:clipR===undefined?!!clip&&peakRight>=-1:!!clipR};
  delete out.dynamics;
  if([inL,inR,left,right,net].every(Number.isFinite)){
    const hasReduction=Number.isFinite(reduction);
    out.dynamics={in_l:inL,in_r:inR,out_l:left,out_r:right,net_gain_db:net,
      capabilities:{net_gain_db:true,gain_reduction_db:hasReduction}};
    if(hasReduction)out.dynamics.gain_reduction_db=reduction;
    // The reduction meter ignores a reading that does not name its source and generation.
    const f=l.fence;if(f)Object.assign(out.dynamics,{source:f.source,generation:f.generation,position:f.position+index*l.frame_s});
  }
  return out;
}
function levelsStep(){
  const a=levelsAnim;if(!a)return;
  const index=Math.floor((a.age+(performance.now()-a.at)/1000*a.rate)/a.levels.frame_s);
  if(index>=a.levels.frames.length){levelsAnim=null;paintLevels(null,true);return;}
  if(index!==a.index&&index>=0){const say=Math.floor(index/10)!==Math.floor(a.index/10);a.index=index;paintLevels(levelsFrame(a.levels,a.levels.frames[index],index),say)}
  a.timer=setTimeout(levelsStep,50);
}
function renderLevels(levels,status){
  if(levelsAnim){clearTimeout(levelsAnim.timer);levelsAnim=null}
  const l=levels&&typeof levels==="object"?levels:null;
  paintLevels(l,true,status?.levels_note);
  if(l&&Array.isArray(l.frames)&&l.frames.length&&l.frame_s>0&&status&&status.state==="PLAYING"){
    levelsAnim={levels:l,at:performance.now(),age:(Number(status.snapshot_age_ms)||0)/1000,rate:Number(status.rate)||1,index:-1};
    levelsStep();
  }
}
function paintLevels(l,say,note){
  const box=$("masterLevels");if(!box)return;
  const why=!l&&typeof note==="string"?note:""; // a source we can never meter says so
  if(typeof window!=="undefined")window.scAudioDynamics?.(l?.dynamics??null,l?.floor,why);
  box.classList.toggle("unmeasurable",!!why);
  const floor=l?l.floor:null;
  const left=meterPercent(l&&l.l,floor),right=meterPercent(l&&l.r,floor);
  const peakLeft=meterPercent(l&&l.peak_l,floor),peakRight=meterPercent(l&&l.peak_r,floor);
  box.hidden=false;
  meterPaint("levelsL",left);meterPaint("levelsR",right);
  meterPaint("levelsPeakL",peakLeft);meterPaint("levelsPeakR",peakRight);
  const clip=$("levelsClip");if(clip)clip.hidden=!(l&&l.clip);
  // Per-channel latch; a host that predates clip_l/clip_r falls back to the overall flag for both.
  const side=name=>!!(l&&(typeof l[name]==="boolean"?l[name]:l.clip));
  $("levelsL")?.classList.toggle("clipping",side("clip_l"));$("levelsR")?.classList.toggle("clipping",side("clip_r"));
  box.classList.toggle("clipping",!!(l&&l.clip));
  const low=typeof floor==="number"&&Number.isFinite(floor)?floor:-60;
  const db=v=>typeof v==="number"&&Number.isFinite(v)?(v<=low?"≤ "+low.toFixed(0).replace("-", "−")+" dBFS":v.toFixed(0)+" dB"):"unavailable";
  if(say)monitorText("levelsText",l?(l.provenance==="sender_estimate"?"Estimated source level · ":l.provenance==="output_sent"?"Output sent to the TV · ":"")+"Left "+db(l.l)+", right "+db(l.r)+((l.clip)?" · clipping":""):why||"Metering unavailable");
}

// App presence is separate from actual playback and never changes transport.
function externalAppPresenceText(s){
  const p=s?.external_app_presence;
  if(s?.active||s?.preparing||s?.external_view||!p||p.provenance!=="receiver_app"||
    p.playback_confirmed!==false||typeof p.app!=="string"||!p.app.trim()||p.app.length>80||
    (Number.isFinite(s.snapshot_age_ms)&&s.snapshot_age_ms>=15000))return "";
  const receiver=typeof p.receiver==="string"&&p.receiver.trim()? " on "+p.receiver.trim().slice(0,120):"";
  return p.app.trim()+" is open"+receiver+" · Playback not confirmed";
}
// #2076: app name and same-origin artwork for an EXTERNAL cast; the poster keeps its title card otherwise.
function renderExternalCast(s){
  const presence=$("externalAppPresence");
  if(presence){const text=externalAppPresenceText(s);if(presence.textContent!==text)presence.textContent=text;presence.hidden=!text}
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
function paintParkedSeek(value){
  // #5480: a seek released while another control is in flight waits its turn, but the thumb still
  // lands where the guest let go. The rollback keeps the truth from before the control in flight.
  if(!playhead||!Number.isFinite(value)||value<0)return;const s=playhead.s;
  if(s.state!=="PLAYING"&&s.state!=="PAUSED")return;
  const d=Number(s.duration)||0;
  playheadHold={state:s.state,title:s.title,session:s.session_id,until:performance.now()+4000,parked:true};
  trackPlayhead({...s,position:d>0?Math.min(value,d):value,snapshot_age_ms:0},true);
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
  if(globalThis.scHostRestarted?.(d))return true;
  if(!acceptRoomSnapshot(d))return true;
    const raw=d.state||{};
    if(!d.state||typeof d.state!=="object")return false;
    // Playback identity for both Live and the pinned current row uses the same
    // normalised view. Queue admission, revisions and transfer receipts stay raw.
    const s=liveView(raw);
    renderStreamHealth(s.stream_health);
    renderLevels(s.levels,s);
    syncScrubPreview(s);
    window.scLivePoster&&window.scLivePoster.update(s,csrf,clientHeaders);
    renderExternalCast(s);
    window.scLocalPreview?.update(s,csrf);
    syncExternalAcquire(raw);
    window.scNoteAudioRevision?.(raw.audio_revision);
    // Queue and contribution progress are independent of pending transport commands.
    // Do not discard their SSE snapshots while a control is awaiting acknowledgement.
    renderRoomTransfers(s);renderSharedQueue(raw);renderLibraryCopies(raw);renderLinkJobs(raw);
    // Mesh and room observations are read-only and must remain live during a
    // pending local playback command, just like the shared contribution queue.
    renderRoom(s.room);renderPeers(s.peers,s.peer_discovery_available);window.scFloatBar?.(s);
    window.scRenderMeshRoom&&window.scRenderMeshRoom(raw);window.scRenderNetwork&&window.scRenderNetwork(raw);renderNetworkActivity(raw.network_activity);
    if(busy)return true;
    clearLiveSnapshotMarker();
    applyAccentPreset(s.accent);shortcutState=s;window.scSyncGetStarted&&window.scSyncGetStarted();window.scSyncReceiverChip&&window.scSyncReceiverChip(s);renderExtraTransport(s);
    renderPlaybackToggle(s.state);
    $("subtitlesToggle").disabled=!s.can_toggle_subtitles;
    // #9530: the TV's caption state is unknown, so YouTube gets explicit on and off, never a toggle.
    $("subtitlesToggle").hidden=Boolean(s.can_set_captions);
    for(const id of ["captionsOn","captionsOff"]){$(id).hidden=!s.can_set_captions;$(id).disabled=!s.can_set_captions||Boolean(s.starting)}
    document.querySelectorAll("[data-subtitle-delay]").forEach(b=>b.disabled=!s.can_delay_subtitles);
    document.querySelectorAll("[data-action]").forEach(b=>{
      const action=b.dataset.action;
      const start=action==="play_pause"?upNextStart(s):null;
      const allowed=action==="stop"?s.can_stop:action==="play_pause"?(start?start.ok:s.can_play_pause):s.external_view?false:undefined;
      b.disabled=typeof allowed==="boolean"?!allowed:!!s.busy||!s.active;
    });
    {const al=$("activityLog"),a=Array.isArray(s.activity)?s.activity:[],sig=a.map(x=>x.seq+":"+x.text).join("|");if(al&&al.dataset.sig!==sig){al.dataset.sig=sig;const stick=al.scrollTop+al.clientHeight>=al.scrollHeight-4;al.replaceChildren(...a.map(x=>{const li=document.createElement("li");li.dataset.level=x.level;li.textContent=new Date(x.at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit",second:"2-digit"})+"  "+x.text;return li}));if(stick)al.scrollTop=al.scrollHeight}}
    {const rc=$("recoverCast"),o=s.cast_recovery;if(rc){const on=!!(o&&typeof o.token==="number"&&o.label);rc.hidden=!on;rc.disabled=!on;rc.dataset.token=on?String(o.token):"";const text=on?String(o.label):"";if(rc.textContent!==text)rc.textContent=text;rc.title=on&&o.reason?String(o.reason):""}}
    renderTakeoverWait(s);
    {const box=$("takeoverRemembered"),f=$("takeoverFailed"),t=s.cast_takeover||{},r=t.remembered,failed=String(t.failed||"");if(f){if(f.textContent!==failed)f.textContent=failed;f.hidden=!failed}if(box){box.hidden=!r;$("takeoverName").textContent=r?String(r.label):"";$("takeoverPlayNow").dataset.token=r?String(r.token):""}}
    {const rb=$("recoveryBanner"),r=s.recovery;if(rb){const on=!!(r&&r.show);rb.hidden=!on;rb.dataset.level=on?r.level:"";rb.textContent=on?r.title+" — "+r.detail:""}}
    const appPresence=externalAppPresenceText(s);
    monitorText("state",appPresence?"External app · Playback unconfirmed":playbackFeedback(s)||(!s.active&&s.preparing?"Preparing playback":s.state_label||"State unavailable"));
    const titleCopy=appPresence?"External app":s.active?(s.title||"Media title unavailable"):s.preparing?"Preparing playback…":"Nothing playing";
    renderNowIdentity(s,titleCopy);
    const mirrorView=String(s.external_app||"").trim().toLowerCase()==="chrome mirroring",sourceClock=s.external_provenance==="sender"&&s.source_position_known,manualClock=s.external_provenance!=="sender"&&s.manual_position_explicit===true;
    $("playback").dataset.mirror=mirrorView?"true":"false";
    $("playback").dataset.sourceClock=mirrorView&&(sourceClock||manualClock)?"true":"false";
    {const h=$("idleHint");if(h)h.hidden=!!(appPresence||s.active||s.preparing)||["OFFLINE","ERROR","UNKNOWN","EXTERNAL"].includes(String(s.state||"").toUpperCase());
      const start=upNextStart(s),text=start&&Array.isArray(s.queue)&&s.queue.length?start.why:"Nothing is playing yet. Choose something under Find & Play.";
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
    monitorText("timelinePositionLabel",mirrorView?(sourceClock?"Source position":manualClock?"Estimated position":"Position"):"Play");
    monitorText("timelineDurationLabel",mirrorView?"Media duration":"End");
    renderTimelineStart(s,mirrorView);
    const seekable=!!s.can_seek&&duration>0;
    seek.hidden=!seekable;pr.hidden=seekable||(mirrorView&&(!(sourceClock||manualClock)||duration<=0));
    pr.title=mirrorView?(manualClock?"Estimated film position, based on your supplied time; read only.":"Source position; read only on the mirrored TV."):"Playback position relative to a known duration.";
    const seekHelp=$("seekHelp");seekHelp.hidden=seekable||!s.active||mirrorView;
    if(!seekHelp.hidden)monitorText("seekHelp",s.starting?"Seeking opens once the TV or speaker confirms playback.":duration>0?"Position is read-only for this playback session.":s.external_provenance==="mirroring"?"Cast elapsed time; video position is controlled in the source tab.":"Source duration unavailable; seeking is disabled.");
    // Tab mirroring hides the film from the receiver; the companion reports it from the source tab (#4241).
    {const hint=$("sourceTabHint"),mirror=s.external_provenance==="mirroring",paired=s.external_provenance==="sender";
      hint.hidden=!(mirror||paired);
      if(!hint.hidden){monitorText("sourceTabText",paired?"Source time from SmoothCast Companion.":"Share the source tab for its real title and timeline.");$("sourceTabLink").hidden=paired}}
    const estimated=typeof s.length_label==="string"&&s.length_label.endsWith(" (estimated)");
    const length=mirrorView&&duration<=0&&s.catalogue_runtime>0?clock(s.catalogue_runtime)+" (estimated)":mirrorView&&duration<=0?"Unknown":duration>0?(estimated?s.length_label:clock(duration)):(typeof s.length_label==="string"&&s.length_label?s.length_label:(s.active?"length not reported":"—"));
    if(durationText.textContent!==length)durationText.textContent=length;
    {const why={receiver:"Duration reported by the TV or speaker",provider:"Estimated from matched catalogue metadata",estimate:"Estimated duration",sender:"Duration reported by the paired source tab",live:"Live stream"}[s.external_provenance]||(s.duration_provisional?"Length read from the file; the host confirms it":"");if(durationText.title!==(s.duration_catalogue_estimate?"Estimated from matched catalogue metadata":why))durationText.title=s.duration_catalogue_estimate?"Estimated from matched catalogue metadata":why}
    trackPlayhead(s);
    if(!editingControls.has("volume")){
      const volume=$("volume"),volumeText=$("volumeText"),value=s.volume||0,limit=s.volume_limit,max=String(limit?Math.max(limit,value):100),label=s.volume==null?"Volume unavailable":`${s.volume}%`+(limit?` (guest limit ${limit}%)`:"");
      if(volume.max!==max)volume.max=max;
      if(volume.disabled!==(s.volume==null))volume.disabled=s.volume==null;
      if(Number(volume.value)!==value)volume.value=value;
      if(volumeText.textContent!==label)volumeText.textContent=label;
    }
$("musicAutogain").checked=!!raw.music_autogain;
renderQueueDestination(raw);
window.scRenderScreens&&window.scRenderScreens(s);
if(statusFailures)showError("errorDash","");
statusFailures=0;lastRoomStatusAt=Date.now();roomUnconfirmed=false;noteRecovery({live:[s,position]});renderRecoveryStrip(true);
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
function sourceResumeStart(s){
  const start=s.source_start,duration=s.duration;
  return s.active===true&&!s.external_view&&s.state!=="EXTERNAL"&&typeof start==="number"&&Number.isFinite(start)&&start>0&&start<1e12
    &&(!(typeof duration==="number"&&Number.isFinite(duration)&&duration>0)||start<=duration)?start:null;
}
function renderTimelineStart(s,mirrorView=false){
  const start=mirrorView?null:sourceResumeStart(s),duration=typeof s.duration==="number"&&Number.isFinite(s.duration)&&s.duration>0?s.duration:0;
  monitorText("timelineStartLabel",mirrorView?"Cast elapsed":start!==null?"Resume from":"Start");
  monitorText("timelineStart",mirrorView?(typeof s.cast_elapsed==="number"?clock(s.cast_elapsed):"—"):start!==null?clock(start):duration>0?"0:00":"—");
  const label=$("timelineStart");
  const title=mirrorView?"Elapsed time of this cast.":start!==null?"Requested source start of this cast; the progress scale still begins at zero.":"Zero-based origin of a known source timeline.";
  if(label.title!==title)label.title=title;
  const marker=$("timelineResumeMarker");
  if(marker){
    const visible=start!==null&&duration>0&&Number.isFinite(duration)&&start<=duration;
    marker.hidden=!visible;
    if(visible){const left=100*start/duration+"%";if(marker.style.left!==left)marker.style.left=left}
  }
}
function liveSnapshotOf(s,position){
  const str=(v,n)=>typeof v==="string"?v.slice(0,n):"",num=v=>typeof v==="number"&&Number.isFinite(v)&&v>=0?v:0;
  const subtitles=s.v===1?null:window.scLiveSubtitles?.line(s);
  return {v:1,subtitle_line:str(subtitles?subtitles.text:s.subtitle_line,200),subtitle_button:str(subtitles?subtitles.label:s.subtitle_button,40),state:str(s.state,24),state_label:str(s.state_label,80),title:str(s.title,300),receiver:str(s.receiver,120),
    media_kind:str(s.media_kind,12),media_details:str(s.media_details,160),media_size:str(s.media_size,40),
    external_view:!!s.external_view,external_app:str(s.external_app,60),length_label:str(s.length_label,40),
    cover_year:Number.isInteger(s.cover_year)&&s.cover_year>=1920&&s.cover_year<=2049?s.cover_year:null,
    external_provenance:str(s.external_provenance,16),
    active:!!s.active,preparing:!!s.preparing,can_seek:!!s.can_seek,position:num(position),duration:num(s.duration),source_start:sourceResumeStart(s),
    volume:typeof s.volume==="number"&&s.volume>=0&&s.volume<=100?Math.round(s.volume):null,
    quick_controls:s.room?s.room.can_manage_receivers!==false:s.quick_controls!==false}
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
  const presence=$("externalAppPresence");if(presence){presence.textContent="";presence.hidden=true}
  card.classList.add("is-stale");card.dataset.stale="1";
  monitorText("state","Last known"+(s.state_label?" · "+s.state_label:"")+" · updating…");
  // Same toggle as renderSmartSubtitles, so the heading does not reflow on reconcile.
  const captions=$("subtitlesOpen");if(captions){captions.hidden=!s.active;captions.disabled=true}
  const words=$("transcriptOpen");if(words){words.hidden=!s.active||s.external_view;words.disabled=true}
  window.scLiveSubtitles?.stale(s);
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
  renderTimelineStart(s);
  $("elapsed").textContent=clock(position);
  $("duration").textContent=duration>0?(s.length_label.endsWith(" (estimated)")?s.length_label:clock(duration)):(s.length_label||(s.active?"length not reported":"—"));
  const volume=$("volume");volume.disabled=true;volume.value=s.volume||0;$("volumeText").textContent=s.volume==null?"Volume unavailable":s.volume+"%";
  renderPlaybackToggle(s.state);
  renderLevels(null); // reserve the output-meter row so the first status never shifts the card
  document.querySelectorAll("[data-action]").forEach(b=>b.disabled=true);
  window.scFloatBar?.({active:s.active,state:s.state,room:{can_manage_receivers:s.quick_controls}}); // its row sits above the card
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
// #5499: an update rollover is already explained by the header control or the
// update splash, so the strip stays out of its way. Bounded: an observed restart
// ends within 90 s; otherwise only an update read from the last 90 s counts,
// because the host announces "restarting" as it drops and a 5 s poll misses it.
function updateRolloverState(d){
  return !!d&&(d.state==="updating"||d.state==="restarting"||
    (d.state==="deferred"&&d.needs_restart!==false&&(d.auto_restart===true||d.restart_armed===true)));
}
// The last good read stays valid for the whole install-and-restart window
// (compileall and a cold start outlast 90 s), not just one poll interval.
function updateRolloverExpected(){
  if(typeof scReloadWhenBack==="function"&&scReloadWhenBack.pending)return true;
  const snap=window.scUpdateSnapshot;
  return !!snap&&Date.now()-snap.at<240000&&updateRolloverState(snap.d);
}
// One compact line on every pane while the room is unreachable; detail and the direct address sit in a disclosure.
function renderRecoveryStrip(live,why,message=""){
  const strip=$("recoveryStrip");if(!strip)return;
  if(live){cancelRecoveryNotice();if(!strip.hidden)strip.hidden=true;return}
  if(updateRolloverExpected()){if(!strip.hidden)strip.hidden=true;return}
  // The startup splash is hidden after joining. Reuse the same strip and
  // listeners outside the pane selector, immediately before the dashboard.
  // During initial connection/rejoin it belongs back inside the splash.
  const dashboard=$("dashboard"),boot=$("scBoot");
  if(dashboard&&!dashboard.hidden&&!window.scBootPending?.()){
    if(dashboard.parentNode&&strip.parentNode!==dashboard.parentNode)
      dashboard.parentNode.insertBefore(strip,dashboard);
  }else if(boot&&strip.parentNode!==boot)boot.appendChild(strip);
  const updating=scRecovery.update==="restarting",target=scRecovery.target_version;
  const head=why==="busy"?"Updates are busy":updating?"Restarting for an update"+(target?" to "+target:""):"Reconnecting to SmoothCast";
  setText($("recoveryLine"),head+(lastRoomStatusAt?" · Last seen "+downFor(Date.now()-lastRoomStatusAt)+" ago":""));
  setText($("recoveryDetail"),updating?"The SmoothCast computer is installing an update and will be back shortly; this page reconnects by itself.":
    why==="busy"?"The SmoothCast computer is busy; this page retries by itself.":
    "Check the SmoothCast computer is awake and connected to the same network. Showing the room as it was; reconnecting automatically."+(scRecovery.version?" Last seen running "+scRecovery.version+".":"")+(message&&message!==OFFLINE_COPY?" "+message:""));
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
    renderRecoveryStrip(false,recoveryNoticeReason,recoveryNoticeError);
    // The recovery strip is the sole connection notice; action errors remain independent.
    if(!strip&&!updateRolloverExpected())showError("errorDash",recoveryNoticeError);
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
  clearTimeout(statusTimer);statusDue=0;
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
  const all=Array.isArray(items)?items:[],playing=typeof queuePlayingId==="string"?queuePlayingId:null;
  const rows=all.filter(item=>playing===null||String(item?.id)!==playing),first=rows[0];
  const title=first&&typeof first.title==="string"&&first.title.trim()?first.title.trim():"Media";
  const more=Math.max(0,(Number.isSafeInteger(total)?Math.max(total,all.length):all.length)-(all.length-rows.length)-1);
  const text=rows.length?(title+(more?` · +${more} more`:"")):"Nothing waiting";
  const label=rows.length?`Up Next: ${title}${more?`, ${more} more waiting`:""}. Open queue`:"Up Next is empty. Open queue";
  if(link.textContent!==text)link.textContent=text;
  if(link.getAttribute("aria-label")!==label)link.setAttribute("aria-label",label);
}
__SC_MAGNET_SCRIPT__
let hostSettingsLoaded=false,hostSettingsLoading=false,hostSettingsRetryAt=0;
let hostSettingsRenders=0,hostSettingsWrites=0,compressorRestorePending=false,eqRestorePending=false;
let confirmedEq=null;
const eqStateFromSettings=s=>typeof s?.eq_preset==="string"&&typeof s.eq_bands==="string"&&typeof s.eq_bypass==="boolean"?
  {preset:s.eq_preset,bands:s.eq_bands,bypass:s.eq_bypass}:null;
const sameEqState=(a,b)=>!!a&&!!b&&a.preset===b.preset&&a.bands===b.bands&&a.bypass===b.bypass;
function renderHostSettings(values){
  hostSettingsRenders++;
  confirmedEq=eqStateFromSettings(values);
  for(const [key,value] of Object.entries(values||{})){
    const input=$("hostSetting-"+key);if(!input)continue;
    if(input.type==="checkbox")input.checked=value===true;
    else input.value=String(value);
    input.disabled=false;
    if(!input.dataset.bound){input.dataset.bound="1";input.addEventListener("change",()=>saveHostSetting(key,input))}
  }
  window.scAudioTabSync?.(); // The media panes mirror these inputs.
  window.scVideoTabSync?.();
}
// Sound controls are shared with guests; the server refuses a guest write to anything else.
const GUEST_AUDIO_KEY=/^(audio|compressor_|ducking_db$|subtitle_boost_db$|music_autogain$|strip_|eq_|preferred_audio_languages$|language_overrides$)/;
let hostSettingsGuest=false;
async function loadHostSettings(guest=typeof lastRoom!=="undefined"&&lastRoom?.can_rename===false){
  if((hostSettingsLoaded&&guest===hostSettingsGuest)||hostSettingsLoading||!csrf||stalePage||Date.now()<hostSettingsRetryAt)return;
  hostSettingsLoading=true;
  try{
    const options={credentials:"same-origin",cache:"no-store",headers:clientHeaders};
    const response=guest?await fetch("/api/settings/shared",options):await fetch("/api/settings",options);
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Host settings are unavailable");
    if(guest)renderHostSettings(Object.fromEntries(Object.entries(data.settings||{}).filter(([key])=>GUEST_AUDIO_KEY.test(key))));
    else renderHostSettings(data.settings);
    const controls=$("hostSettingsControls"),status=$("hostSettingsStatus");
    hostSettingsGuest=guest;
    if(controls?.dataset)controls.dataset.guestAudio=guest?"1":"";
    if(guest){if(controls)controls.hidden=true;hostSettingsLoaded=true;window.scAudioTabSync?.();return}
    if(controls)controls.hidden=false;
    if(status)status.textContent="Saved on this computer. Changes apply to its interface immediately.";
    const storage=$("hostStorageReadout"),path=$("hostStoragePath");
    if(storage&&path&&typeof data.settings.storage_folder==="string"){
      path.textContent=data.settings.storage_folder;storage.hidden=false;
    }
    const secure=data.settings.https,secureLine=$("hostHttpsLine");
    if(secure&&secureLine){
      secureLine.textContent=[secure.on?"The room is also at "+secure.url:"HTTPS is switched on but not working.",secure.problem].filter(Boolean).join(" ");
      $("hostHttps").hidden=false;
    }
    hostSettingsLoaded=true;
  }catch(error){
    // The host must see why its settings are missing (#3148); controls stay disabled until a retry loads them.
    const controls=$("hostSettingsControls"),status=$("hostSettingsStatus"),host=lastRoom?.can_rename===true;
    if(controls){controls.hidden=!host;if(controls.dataset)controls.dataset.guestAudio=""}
    if(host&&status)status.textContent=(error.message||"Host settings are unavailable")+". Retrying shortly…";
    hostSettingsRetryAt=Date.now()+10000;
  }finally{hostSettingsLoading=false}
}
window.scLoadGuestAudio=()=>loadHostSettings(true);
// AUDIO_REFRESH_BEGIN
// #10336: the room status names the current sound settings. When someone else changes them, read
// them once and show them; an unchanged name costs no request and no redraw.
(()=>{
  let seen=null,due=false,loading=false,retryAt=0,editing=null,skipped=false;
  const pointers=new Set();
  const PANES="#audioPanel,#hostSettingsControls,#liveToneStrip,#audioMasterTrim";
  // A control in someone's hand: a pointer is down on a sound control, its text is half typed, or it
  // is a focused list (the page cannot tell whether that is open), which catches up on blur.
  const listInUse=node=>node?.tagName==="SELECT"&&document.activeElement===node;
  window.scControlHeld=node=>pointers.size>0||(!!node&&(node===editing||listInUse(node)));
  async function refreshSharedAudio(){
    if(!due||loading||!hostSettingsLoaded||hostSettingsLoading||hostSettingsWrites||compressorRestorePending||eqRestorePending||
      pointers.size||!csrf||stalePage||Date.now()<retryAt)return;
    const session=csrf,renders=hostSettingsRenders;
    due=false;loading=true;
    try{
      const response=await fetch("/api/settings/shared",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
      const data=await response.json();
      if(csrf!==session||stalePage)return;
      if(!response.ok||!data.settings)throw Error("Sound settings are unavailable");
      // A save, a reload or a hand on a control since then: this answer may be older. Read again.
      if(renders!==hostSettingsRenders||!hostSettingsLoaded||hostSettingsWrites||compressorRestorePending||eqRestorePending||pointers.size)due=true;
      else apply(data.settings);
    }catch(_){due=true;retryAt=Date.now()+10000}
    finally{loading=false}
    void refreshSharedAudio();
  }
  function apply(settings){
    let changed=false;
    for(const [key,value] of Object.entries(settings)){
      const input=GUEST_AUDIO_KEY.test(key)?$("hostSetting-"+key):null;if(!input)continue;
      const box=input.type==="checkbox",next=box?value===true:String(value);
      if((box?input.checked:input.value)===next)continue;
      if(input===editing||listInUse(input)){skipped=true;continue}
      if(box)input.checked=next;else input.value=next;
      changed=true;
    }
    const eq=eqStateFromSettings(settings);
    if(!sameEqState(eq,confirmedEq)){confirmedEq=eq;changed=true}
    if(changed)window.scAudioTabSync?.();
  }
  window.scNoteAudioRevision=revision=>{
    if(typeof revision==="string"&&revision!==seen){
      seen=revision;
      // Before the first load there is nothing to refresh: that load reads the current values.
      if(hostSettingsLoaded||hostSettingsLoading)due=true;
    }
    if(due)void refreshSharedAudio();
  };
  function released(){
    if(skipped){skipped=false;due=true}
    if(due)void refreshSharedAudio();
  }
  const letGo=event=>{if(pointers.delete(event.pointerId)&&!pointers.size){if(editing?.type==="range")editing=null;released();window.scAudioTabSync?.()}};
  document.addEventListener("pointerdown",event=>{
    // A list opens its own popup, which can swallow the release.
    if(event.target?.closest?.(PANES)&&!event.target.closest("select"))pointers.add(event.pointerId);
  },true);
  document.addEventListener("pointerup",letGo);document.addEventListener("pointercancel",letGo);
  window.addEventListener?.("blur",()=>{if(pointers.size){pointers.clear();released()}});
  document.addEventListener("input",event=>{
    const t=event.target;
    if(t?.closest?.(PANES)&&t.type!=="checkbox"&&t.tagName!=="SELECT")editing=t;
  });
  const settled=event=>{if(editing&&event.target===editing){editing=null;released();window.scAudioTabSync?.()}};
  document.addEventListener("change",settled);
  document.addEventListener("focusout",event=>{
    if(event.target?.tagName!=="SELECT"||!event.target.closest(PANES))return settled(event);
    if(document.activeElement===event.target)return; // the window lost focus, not the list
    released();window.scAudioTabSync?.();
  });
})();
// AUDIO_REFRESH_END
async function saveHostSetting(key,input){
  if(stalePage||!csrf||compressorRestorePending||eqRestorePending)return false;
  const previousEq=confirmedEq,recordEq=hostSettingsWrites===0&&["eq_preset","eq_bands","eq_bypass"].includes(key);
  hostSettingsWrites++;
  window.scMarkDraft?.(input);
  input.disabled=true;$("hostSettingsStatus").textContent="Saving host setting…";
  const value=input.type==="checkbox"?input.checked:input.value;
  try{
    const data=await post("/api/settings",{key,value});
    renderHostSettings(data.settings);
    if(recordEq&&hostSettingsWrites===1&&previousEq&&confirmedEq)window.scAudioEqSaved?.(previousEq,confirmedEq);
    if(data.settings&&Object.prototype.hasOwnProperty.call(data.settings,key))window.scDraftSaved?.(input);
    $("hostSettingsStatus").textContent="Saved on this computer. Changes apply to its interface immediately.";
    return true;
  }catch(error){
    if(["eq_preset","eq_bands","eq_bypass"].includes(key)){
      // The request may have succeeded without a response. Do not treat edited DOM as saved.
      confirmedEq=null;hostSettingsLoaded=false;
      await loadHostSettings();
    }
    $("hostSettingsStatus").textContent=error.message||"Could not save this setting.";input.disabled=false;return false
  }
  finally{hostSettingsWrites--;window.scNoteAudioRevision?.();window.scAudioTabSync?.()}
}
// One host-authorized compare-and-set request for all compressor parameters.
window.scRestoreCompressorSnapshot=async snapshot=>{
  const gate=$("hostSettingsControls"),status=$("hostSettingsStatus"),session=csrf;
  if(!hostSettingsLoaded||hostSettingsLoading||stalePage||!session||(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))||hostSettingsWrites||compressorRestorePending||eqRestorePending)return false;
  const names=["threshold_db","ratio","attack_ms","release_ms","knee_db","mix","makeup_db","output_gain_db"];
  const keys=["audio","compressor_preset",...names.map(n=>"compressor_"+n)];
  const inputs=keys.map(k=>$("hostSetting-"+k));
  if(inputs.some(n=>!n||n.disabled||!n.dataset.bound)||inputs[0].value!=="dialogue")return false;
  if(!snapshot||snapshot.expected?.preset!==inputs[1].value||
     names.some((n,i)=>snapshot.expected.parameters?.[n]!==Number(inputs[i+2].value)||
       !Number.isFinite(snapshot.parameters?.[n])))return false;
  compressorRestorePending=true;
  for(const input of inputs)input.disabled=true;
  if(status)status.textContent="Saving compressor snapshot…";
  window.scAudioTabSync?.();
  try{
    const data=await post("/api/settings",{key:"compressor_preset",value:snapshot});
    if(csrf!==session||stalePage||(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1")))return false;
    const settings=data.settings;
    if(!settings||settings.compressor_preset!=="custom"||
       names.some(n=>settings["compressor_"+n]!==snapshot.parameters[n]))throw Error("Compressor restore not confirmed");
    renderHostSettings(settings);
    if(status)status.textContent="Saved compressor snapshot. Applies from the next cast.";
    return true;
  }catch(error){
    if(csrf===session&&!stalePage&&!(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))){
      // A conflict or lost response may mean the saved state changed. Refresh, never replay a write.
      hostSettingsLoaded=false;
      await loadHostSettings();
      if(status)status.textContent=error.message||"Could not restore compressor settings.";
    }
    return false;
  }finally{
    compressorRestorePending=false;
    if(csrf===session&&!stalePage&&!(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))&&hostSettingsLoaded){
      for(const input of inputs)input.disabled=false;
    }
    window.scAudioTabSync?.();
  }
};
// EQ snapshots include the dormant custom curve even while a factory preset is selected.
window.scReadEqSnapshot=()=>{
  const gate=$("hostSettingsControls");
  if(!hostSettingsLoaded||hostSettingsLoading||stalePage||!csrf||(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))||
    hostSettingsWrites||compressorRestorePending||eqRestorePending||!confirmedEq)return null;
  const inputs=["eq_preset","eq_bands","eq_bypass"].map(k=>$("hostSetting-"+k));
  if(inputs.some(n=>!n||n.disabled||!n.dataset.bound))return null;
  const current={preset:inputs[0].value,bands:inputs[1].value,bypass:inputs[2].checked};
  return sameEqState(current,confirmedEq)?{...confirmedEq}:null;
};
// EQ_RESTORE_BEGIN
window.scRestoreEqSnapshot=async snapshot=>{
  const gate=$("hostSettingsControls"),status=$("hostSettingsStatus"),session=csrf;
  const current=window.scReadEqSnapshot(),state=snapshot?.state;
  if(!current||!sameEqState(current,snapshot?.expected)||typeof state?.preset!=="string"||
    typeof state.bands!=="string"||typeof state.bypass!=="boolean")return false;
  if(sameEqState(current,state))return true;
  eqRestorePending=true;
  // Every host mirror shares the same settings response: lock all bound inputs,
  // not just EQ, so another edit cannot disappear behind the full readback.
  const locked=[...gate.querySelectorAll('[id^="hostSetting-"]')].filter(n=>n.dataset.bound&&!n.disabled);
  for(const input of locked)input.disabled=true;
  if(status)status.textContent="Saving EQ snapshot…";
  window.scAudioTabSync?.();window.scVideoTabSync?.();
  try{
    const data=await post("/api/settings",{key:"eq_preset",value:{state:{...state},expected:current}});
    if(csrf!==session||stalePage||(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))){confirmedEq=null;hostSettingsLoaded=false;return false}
    if(!sameEqState(eqStateFromSettings(data.settings),state))throw Error("EQ restore not confirmed");
    renderHostSettings(data.settings);
    if(status)status.textContent="Saved EQ snapshot. Applies from the next cast.";
    return true;
  }catch(error){
    confirmedEq=null;hostSettingsLoaded=false;
    if(csrf===session&&!stalePage&&!(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))){
      await loadHostSettings();
      if(status)status.textContent=error.message||"Could not restore EQ settings.";
    }
    return false;
  }finally{
    eqRestorePending=false;
    if(csrf===session&&!stalePage&&!(!gate||(gate.hidden&&gate.dataset?.guestAudio!=="1"))&&hostSettingsLoaded&&confirmedEq){
      for(const input of locked)input.disabled=false;
    }
    window.scAudioTabSync?.();window.scVideoTabSync?.();
  }
};
// EQ_RESTORE_END
// Serial picture resets reuse the exact same authorized save path. Stop on failure.
window.scSavePictureDefaults=async (entries)=>{
  if(!hostSettingsLoaded||stalePage||!csrf||$("hostSettingsControls")?.hidden)return false;
  const allowed=new Set(["picture_brightness","picture_contrast","picture_saturation","picture_hue"]);
  for(const [key,value] of entries){
    const input=$("hostSetting-"+key);
    if(!allowed.has(key)||!input||input.disabled||!input.dataset.bound)return false;
    if(Number(input.value)===Number(value))continue;
    input.value=value;
    if(!await saveHostSetting(key,input))return false;
  }
  return true;
};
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
// Explicit host reauthentication uses the existing server-side PIN/address check.
(()=>{
  const notice=$("hostAccessRecovery"),form=$("hostAccessLogin"),link=$("hostAccessLocal"),
    pin=$("hostAccessPin"),submit=$("hostAccessSubmit"),status=$("hostAccessStatus");
  if(!notice||!form||!link||!pin||!submit||!status)return;
  let local=false;
  window.scSetLocalHostAccess=value=>{local=value===true};
  window.scRenderHostAccess=room=>{
    const guest=room?.can_rename===false;
    if(notice.hidden===guest)notice.hidden=!guest;
    if(form.hidden===local)form.hidden=!local;
    link.hidden=local;
    pin.hidden=!PIN_REQUIRED;pin.required=PIN_REQUIRED;
    $("hostAccessPinLabel").hidden=!PIN_REQUIRED;
  };
  form.addEventListener("submit",async event=>{
    event.preventDefault();
    if(!local||submit.disabled||stalePage||!csrf)return;
    if(retainedLocalFile()){
      status.textContent="Close your local file before signing in again. Signing in reloads this page.";
      return;
    }
    if(uploading||window.scHasDrafts?.()){
      status.textContent="Finish the active upload or save your edits before signing in again.";
      return;
    }
    submit.disabled=true;status.textContent="Checking host access…";
    try{
      const d=await post("/api/login",{pin:pin.value.trim(),name:$("displayName").value.trim()});
      if(!matchingBuild(d))return;
      if(d.room?.can_rename!==true)throw Error("This connection is not recognised as local to the room host. Host access remains locked.");
      pin.value="";
      location.reload();
    }catch(error){status.textContent=error.message||"Host access could not be confirmed."}
    finally{submit.disabled=false}
  });
})();
// Fit Live's room identity to the real navigation button edges, not guessed columns.
(()=>{
  const box=$("roomIdentityBox"),name=$("homeHeading"),nav=document.querySelector("#dashboard > nav");
  if(!box||!name||!nav)return;
  const row=box.parentElement,links=[...nav.querySelectorAll("a")];
  let frame=0;
  const fit=()=>{
    frame=0;
    if(!row.getClientRects().length||!nav.clientWidth)return;
    const bounds=row.getBoundingClientRect(),n=nav.getBoundingClientRect(),style=getComputedStyle(nav);
    const leftLimit=Math.max(bounds.left,n.left+nav.clientLeft+parseFloat(style.paddingLeft));
    const rightLimit=Math.min(bounds.right,n.left+nav.clientLeft+nav.clientWidth-parseFloat(style.paddingRight));
    const visible=links.map(link=>link.getBoundingClientRect()).filter(r=>r.width>0&&r.left>=leftLimit-1&&r.right<=rightLimit+1);
    const left=visible.length?Math.max(leftLimit,visible[0].left):leftLimit;
    const edges=visible.map(r=>Math.min(rightLimit,r.right)-left);
    const available=Math.max(0,rightLimit-left);
    // Beside a desktop rail there is no edge to share: drop a narrower layout's width (#10117).
    if(!available){box.style.width=box.style.marginLeft="";return}
    // Intrinsic width includes the actual rendered font, prefix, padding and border.
    box.style.width="max-content";box.style.maxWidth="none";
    const wanted=box.getBoundingClientRect().width;
    box.style.maxWidth="";
    box.style.marginLeft=Math.max(0,left-bounds.left)+"px";
    box.style.width=(edges.find(width=>width>=wanted)||edges.at(-1)||available)+"px";
  };
  const schedule=()=>{if(!frame)frame=requestAnimationFrame(fit)};
  if(typeof ResizeObserver!=="undefined"){
    const observer=new ResizeObserver(schedule);
    observer.observe(row);observer.observe(nav);links.forEach(link=>observer.observe(link));
  }
  new MutationObserver(schedule).observe(name,{childList:true,characterData:true,subtree:true});
  nav.addEventListener("scroll",schedule,{passive:true});
  window.addEventListener("resize",schedule,{passive:true});
  document.fonts?.ready.then(schedule);
  schedule();
})();
function renderRoomIdentity(room){
  window.scRenderHostAccess?.(room);
  const canRename=room?.can_rename===true;
  if(!canRename)window.scExpectLiveTone?.(false);
  const hostControls=$("hostSettingsControls"),shareFolder=$("queueShareFolder");
  if(shareFolder)shareFolder.hidden=!canRename;
  if(!canRename&&hostControls)hostControls.hidden=true;
  if(canRename)void loadHostSettings();else void window.scLoadGuestAudio?.();
  const magnetSettings=$("magnetSettingsPanel");
  if(magnetSettings){if(canRename)void loadMagnetSettings();else{magnetSettings.hidden=true;magnetSettingsLoaded=false;void window.scLoadSharedFind?.()}}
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
  if(why!=="busy")window.scFindConnection?.(live);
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
function describe(event){const d=event.data||{},name=d.name||"Someone",q=d.title?" \u201c"+d.title+"\u201d":"";switch(event.type){case "joined":return name+(d.reconnected?" reconnected":" joined");case "left":return name+" left";case "renamed":return "You are now "+name;case "voted":return name+(d.voted===false?" removed a vote from":" voted for")+(q||" an item");case "action":{const a=d.action||"";const words={queue_play:"played"+q+" now",queue_remove:"removed"+q,queue_move:"moved"+q,queue_next:"queued"+q+" next",queue_add_key:"added"+q,play_key:"played"+q+" from search",queue_clear:"cleared Up Next",play_pause:"paused or resumed playback",stop:"stopped playback",seek:"changed the playback position",volume:"changed the volume",mute:"toggled mute",next:"skipped to the next item",previous:"went back to the previous item",music_autogain:"changed music normalisation"};const sentence=name+" "+(words[a]||"used "+(a||"a control").replaceAll("_"," "));const result={accepted:"request accepted; confirmation pending",rejected:"request refused",uncertain:"TV or speaker confirmation unavailable",confirmed:"confirmed"}[d.outcome];return result?sentence+" \u00b7 "+result:sentence}case "screen":return name+" used a browser screen";default:return name+" updated the room"}}
function ago(at){const s=Math.max(0,Date.now()/1000-Number(at));if(!Number.isFinite(s))return "";if(s<45)return "just now";if(s<3600)return Math.max(1,Math.round(s/60))+" min ago";return new Date(at*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})}
function showShortcutHelp(){
  const dialog=$("shortcutsHelp"),list=$("shortcutsList");
  list.replaceChildren();
  for(const entry of SHORTCUTS){
    const item=document.createElement("li"),description=document.createElement("span"),key=document.createElement("kbd");
    description.textContent=entry.action==="seek_back"?"Skip back "+browserJumpSeconds("back")+" seconds":entry.action==="seek_forward"?"Skip forward "+browserJumpSeconds("forward")+" seconds":entry.description;
    key.textContent=entry.label==="space"?"Space":entry.label==="question"?"?":entry.label;
    item.append(description,key);
    list.append(item);
  }
  if(!dialog.open)dialog.showModal();
}
$("shortcutsClose").addEventListener("click",()=>$("shortcutsHelp").close());

function shortcutCommand(action,state,seek,volume,steps={back:10,forward:10}){
  // #9539: the TV's level and mute need no media playing.
  if(state&&(action==="mute"||action==="volume_up"||action==="volume_down"))state={...state,active:true};
  if(!state||state.busy||!state.active)return null;
  // Another app's cast: only what its receiver allows; never SmoothCast's queue skips.
  if(state.external_view&&(action==="next"||action==="previous"||action==="play_pause"&&!state.can_play_pause))return null;
  if(action==="seek_back"||action==="seek_forward"||action==="seek_back30"||action==="seek_forward30"){
    if(!state.can_seek||!Number.isFinite(state.duration)||state.duration<=0)return null;
    const step=value=>[5,10,15,20,30,60].includes(value)?value:10;
    const delta=({seek_back:-step(steps?.back),seek_forward:step(steps?.forward),seek_back30:-30,seek_forward30:30})[action];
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
function extraTransportEnvelope(action,state,seek,volume,steps){
  if(!["seek_back","seek_forward","seek_back30","seek_forward30","mute"].includes(action)||!state||
    typeof state.session_id!=="string"||!/^[a-f0-9]{32}$/.test(state.session_id)||
    !Number.isSafeInteger(state.revision)||state.revision<0)return null;
  if(action!=="mute"&&!Number.isFinite(seek))return null;
  const command=shortcutCommand(action,state,seek,volume,steps);
  if(!command)return null;
  return {action:command.action,client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,
    payload:command.value===undefined?{}:{value:command.value}};
}
const extraTransportControls=[["seekBackThirty","seek_back30"],["seekBackTen","seek_back"],["seekForwardTen","seek_forward"],["seekForwardThirty","seek_forward30"],["toggleMute","mute"]];
(function addSkipThirtyButtons(){
  // Same fences as the 10 s buttons beside the transport; these sit in the Looper (#9362).
  const picture=$("pictureOpen");
  if(!picture||$("seekBackThirty"))return;
  const make=(id,label,spoken)=>{
    const b=document.createElement("button");
    b.id=id;b.type="button";b.className="secondary";b.dataset.entryAction="true";b.disabled=true;
    b.textContent=label;b.setAttribute("aria-label",spoken);return b;
  };
  picture.before(make("seekBackThirty","\u221230 s","Seek back 30 seconds"),make("seekForwardThirty","+30 s","Seek forward 30 seconds"));
})();
// #8818: who takes the TV next and in how many seconds. Status gives the seconds
// once; this tab counts them down itself, so no request is made to tick.
let takeoverTimer=null,takeoverDue=0,takeoverWho="";
function paintTakeoverWait(){
  clearTimeout(takeoverTimer);takeoverTimer=null;
  const line=$("takeoverWaiting");if(!line)return;
  const ms=takeoverDue-performance.now(),left=Math.ceil(ms/1000);
  line.textContent=takeoverWho?takeoverWho+" can take the TV "+(left>0?"in "+left+" s":"now"):"";
  line.hidden=!takeoverWho;
  if(takeoverWho&&left>0)takeoverTimer=setTimeout(paintTakeoverWait,ms-(left-1)*1000+10);
}
function renderTakeoverWait(s){
  takeoverWho=String((s.cast_takeover||{}).waiting||"");
  // A resent frame re-reads an older snapshot: take its age off.
  takeoverDue=performance.now()+(Number(s.cast_takeover_in)||0)*1000-(Number(s.snapshot_age_ms)||0);
  // Announced once per person, not once per second.
  const say=$("takeoverAnnounce"),text=takeoverWho?takeoverWho+" is waiting for the TV":"";
  if(say&&say.textContent!==text)say.textContent=text;
  paintTakeoverWait();
}
function renderExtraTransport(state){
  renderChapters(state);renderSkipMark(state);
  renderAudioTracks(state);
  renderSubtitleTracks(state);
  renderSmartSubtitles(state);window.scLiveSubtitles?.update(state);
  renderPicture(state);
  const valid=state&&typeof state.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  for(const [id,action] of extraTransportControls){
    const button=$(id),disabled=!valid||!shortcutCommand(action,state,0,0);
    if(button&&button.disabled!==disabled)button.disabled=disabled;
  }
  paintMute(state?.muted);
}
// #9823: say what the TV or speaker reports; unknown claims neither way.
function paintMute(muted){
  const button=$("toggleMute");if(!button)return;
  const label=muted===true?"Muted":"Mute";
  if(button.textContent!==label)button.textContent=label;
  if(typeof muted!=="boolean")button.removeAttribute("aria-pressed");
  else if(button.getAttribute("aria-pressed")!==String(muted))button.setAttribute("aria-pressed",String(muted));
}
var skipMarkKey="",skipMarkSince=0,skipMarkDone="";
function currentSkipMark(state){
  if(!state||!state.active||!state.can_seek||!Array.isArray(state.skip_marks))return null;
  const pos=Number(state.position);if(!Number.isFinite(pos))return null;
  return state.skip_marks.find(m=>m&&Number.isFinite(m.start)&&Number.isFinite(m.end)&&m.end>m.start&&
    typeof m.label==="string"&&pos>=m.start&&pos<m.end-1)||null;
}
function sendSkipMark(state,mark){
  if(busy||stalePage||!csrf||typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return false;
  void act("seek",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
    expected_session_id:state.session_id,expected_revision:state.revision,payload:{value:mark.end}});
  return true;
}
function renderSkipMark(state){
  // Skip intro / Skip recap while playback sits inside a chapter the file names as one (#9330).
  const row=$("skipMarkRow"),button=$("skipMark");if(!row||!button)return;
  const mark=currentSkipMark(state);
  if(row.hidden!==!mark)row.hidden=!mark;
  if(!state||!state.active)skipMarkDone="";
  if(!mark){skipMarkKey="";return}
  if(button.textContent!==mark.label)button.textContent=mark.label;
  const title=mark.label+": jump to "+clock(mark.end)+" for everyone.";
  if(button.title!==title)button.title=title;
  // Keyed by the film, not the command session, which changes with every seek.
  const key=String(state.title||"")+":"+mark.start+":"+mark.end;
  if(key!==skipMarkKey){skipMarkKey=key;skipMarkSince=Date.now()}
  // Opt-in automatic skip: wait a second so it is not jarring, and only once per intro.
  if(state.skip_auto===true&&skipMarkDone!==key&&Date.now()-skipMarkSince>=1000&&sendSkipMark(state,mark))skipMarkDone=key;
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
  // What a choice will cost, where the TV must be sent the whole film again.
  let note=$("subtitleTrackNote");const said=!hidden&&typeof state.subtitle_note==="string"?state.subtitle_note:"";
  if(said&&!note){note=document.createElement("p");note.id="subtitleTrackNote";note.className="field-hint";row.append(note);pick.setAttribute("aria-describedby",note.id)}
  if(note&&note.textContent!==said){note.textContent=said;note.hidden=!said}
  const sig=JSON.stringify([state?.session_id||"",tracks.map(t=>[t.id,t.label,t.available,t.reason])]);
  const changed=pick.dataset.sig!==sig;
  if(changed){
    pick.dataset.sig=sig;pick.textContent="";
    if(!state?.subtitle_explicit_off){const automatic=document.createElement("option");automatic.value="off";automatic.textContent="Auto (file default)";pick.append(automatic);}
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
$("skipMark")?.addEventListener("click",()=>{
  const state=shortcutState,mark=currentSkipMark(state);
  if(mark)sendSkipMark(state,mark);
});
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
  // Sent like the other dialog controls, so the dialog follows the rotated session (#9652).
  void changeSubtitles("subtitle_track",{track_id:value});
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
    const command=extraTransportEnvelope(action,shortcutState,Number($("seek").value),Number($("volume").value),browserJumpSteps());
    if(!command)return;
    const {action:transportAction,...envelope}=command;
    void act(transportAction,undefined,envelope);
  });
}
window.addEventListener("keydown",event=>{
  if(event.defaultPrevented||event.repeat||event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
  if(window.scLocalPreview?.active())return; // local preview must never trigger room shortcuts
  if(event.target instanceof Element&&event.target.closest("#openLocal,#localPreview"))return; // nor keys typed in a local player (#5586)
  if(event.target instanceof Element&&event.target.closest("input,textarea,select,button,summary,video,audio,[contenteditable],[role=textbox],[role=slider]"))return;
  if($("shortcutsHelp").open)return;
  const key=event.key.length===1?event.key.toLowerCase():event.key;
  const shortcut=shortcutMap.get(key);
  if(!shortcut)return;
  event.preventDefault();
  if(shortcut.action==="help"){showShortcutHelp();return;}
  const command=shortcutCommand(shortcut.action,shortcutState,Number($("seek").value),Number($("volume").value),browserJumpSteps());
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

let subtitleSession=null;
function smartSubtitleState(state){
  const active=Boolean(state&&state.active);
  const valid=active&&typeof state.session_id==="string"&&/^[a-f0-9]{32}$/.test(state.session_id)&&
    Number.isSafeInteger(state.revision)&&state.revision>=0;
  const available=valid&&!state.busy&&!state.starting&&(state.can_toggle_subtitles||state.can_delay_subtitles||state.can_select_subtitle_track);
  return {active,available:Boolean(available),session:valid?state.session_id:null};
}
function renderSmartSubtitles(state){
  const button=$("subtitlesOpen"),dialog=$("subtitlesDialog"),hint=$("subtitleAvailability");
  if(!button||!dialog||!hint)return;
  const view=smartSubtitleState(state);
  button.hidden=!view.active;button.disabled=false;
  const restarting=view.active&&Boolean(state.starting);
  hint.textContent=restarting?"Playback is restarting. Caption controls come back when it is ready.":
    state?.subtitle_info?.state==="elsewhere"?state.subtitle_info.text:
    state?.subtitle_info?.state==="none"?"No usable subtitles found for this film. Transcribe can make a transcript from its speech.":
    view.available?"Caption controls for the current cast. Some changes may restart the stream.":
    "This playback does not currently expose editable captions. Local subtitle controls are independent.";
  // Every accepted command rotates the session (#9467): the dialog follows its own, no other.
  const ours=dialog.commandPending||view.session===subtitleSession||dialog.commandFrom?.has(view.session);
  if(dialog.open&&(!view.active||!ours))dialog.close();
}
$("subtitlesOpen").addEventListener("click",()=>{
  const view=smartSubtitleState(shortcutState);
  if(!view.active||stalePage||!csrf)return;
  subtitleSession=view.session;
  $("subtitlesDialog").commandFrom=null;
  $("subtitleFeedback").textContent="";
  $("subtitlesDialog").showModal();
});
let subtitlePending=false,captionsNext=null;
async function changeSubtitles(action,payload){
  const state=shortcutState;
  const feedback=$("subtitleFeedback"),dialog=$("subtitlesDialog");
  if(subtitlePending){
    // #9530: the newest captions press made while one is being sent goes next; never dropped.
    if(typeof payload.value!=="boolean"||!dialog.open)return;
    captionsNext=payload.value;
    feedback.textContent="Captions "+(payload.value?"on":"off")+" will be sent next.";
    return;
  }
  // The room status can lag our last accepted command: send from its receipt, never drop the press.
  const behind=Boolean(state)&&state.session_id!==subtitleSession&&Boolean(dialog.commandFrom?.has(state.session_id));
  if(!state||!csrf||stalePage||!subtitleSession||(state.session_id!==subtitleSession&&!behind)||
      !smartSubtitleState(state).available)return;
  subtitlePending=dialog.commandPending=true;
  captionsNext=null;
  let session=subtitleSession,revision=behind?dialog.commandRevision:state.revision;
  const shown=()=>[state.session_id,session,subtitleSession].includes(shortcutState?.session_id);
  try{
    for(;;){
      try{
        const response=await post("/api/action",{
          action,payload,client_id:extraTransportClient,
          command_id:"subtitle-"+(++extraTransportSequence),
          expected_session_id:session,expected_revision:revision
        });
        if(subtitleSession!==session)return;
        (dialog.commandFrom||=new Set()).add(session);
        subtitleSession=response.session_id||session;
        revision=dialog.commandRevision=response.revision??revision;
        if(shown())feedback.textContent=response.message||"Subtitle command accepted.";
      }catch(err){
        if(shown()&&subtitleSession===session)feedback.textContent=err.message;
      }
      if(captionsNext===null||captionsNext===payload.value||!dialog.open||stalePage)return;
      action="subtitle_toggle";payload={value:captionsNext};captionsNext=null;
      session=subtitleSession;
    }
  }
  finally{subtitlePending=dialog.commandPending=false;}
}
$("subtitlesToggle").addEventListener("click",()=>changeSubtitles("subtitle_toggle",{}));
$("captionsOn").addEventListener("click",()=>changeSubtitles("subtitle_toggle",{value:true}));
$("captionsOff").addEventListener("click",()=>changeSubtitles("subtitle_toggle",{value:false}));
document.querySelectorAll("[data-subtitle-delay]").forEach(button=>{
  button.addEventListener("click",()=>pressDelay(Number(button.dataset.subtitleDelay)));
});
// Every change of timing starts the picture again, so presses in a row go out as one.
let delaySteps=0,delayReset=false,delayTimer=0,delayUntil=0;
function pressDelay(value){
  if(value)delaySteps+=value;else{delaySteps=0;delayReset=true}
  $("subtitleFeedback").textContent=(delayReset?"Reset":"")+(delayReset&&delaySteps?", then ":"")+
    (delaySteps?`${(Math.abs(delaySteps)/10).toFixed(1)} s ${delaySteps<0?"earlier":"later"}`:delayReset?"":"No change")+"…";
  delayUntil=Date.now()+20000;clearTimeout(delayTimer);delayTimer=setTimeout(sendDelay,value?700:0);
}
async function sendDelay(){
  if(!delayReset&&!delaySteps)return;
  if(subtitlePending||!shortcutState?.can_delay_subtitles){                 // the last change is still on its way
    if(Date.now()<delayUntil)delayTimer=setTimeout(sendDelay,300);else{delaySteps=0;delayReset=false}
    return;
  }
  const value=delayReset?0:delaySteps;
  if(delayReset)delayReset=false;else delaySteps=0;
  await changeSubtitles("subtitle_delay",{value});
  if(delaySteps){clearTimeout(delayTimer);delayTimer=setTimeout(sendDelay,300)}
}

// Only a deliberate device-play action may request this confirmation.
async function confirmDeviceTarget(session){
  if(!session||csrf!==session||stalePage||statusFailures>0)return null;
  const target=await post("/api/uploads/target",{});
  if(csrf!==session||stalePage||statusFailures>0)return null;
  if(typeof target?.receiver!=="string"||!target.receiver.trim()||!(/^[0-9a-f]{64}$/.test(target.target_id||"")))
    throw Error("No reachable playback device. Choose a TV or speaker first.");
  const warning=target.active?" This replaces current playback.":" This may wake the TV or switch its input to Chromecast.";
  if(!window.confirm("Play this media on "+target.receiver+"?"+warning))return null;
  return csrf===session&&!stalePage&&statusFailures===0?target.target_id:null;
}
async function act(action,value,extra={}){
  if(!csrf||stalePage){showError("errorDash","Reconnect to control this room");return}
  // #317: while room updates are failing, discard the control; never replay it after recovery.
  if(statusFailures>0&&Date.now()>=rateDelayUntil){showError("errorDash","Reconnecting to SmoothCast; that control was not sent. Try again once it is back.");return}
  if(roomUnconfirmed){showError("errorDash","Checking what the room is doing now; that control was not sent. Try again in a moment.");return}
  // Queue edits are revision-fenced on the server, independently of transport.
  const queueEdit=["queue_remove","queue_move","queue_next","queue_clear"].includes(action);
  if(queueEdit&&extra.queue_revision===undefined){
    extra={...extra,queue_revision:queueRevision};
  }
  // The item on screen at press time: a held or second browser's press moves only from it (#9821).
  if((action==="next"||action==="previous")&&extra.current_id===undefined&&typeof shortcutState!=="undefined"&&shortcutState?.active){
    extra={...extra,current_id:shortcutState.queue_playing_id||""};
  }
  if(busy&&action==="queue_play"){showError("errorDash","Finish the current command before choosing Play to Device.");return}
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
    if(action==="seek")paintParkedSeek(value);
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
    if(action==="queue_play"){
      const session=csrf,target=await confirmDeviceTarget(session);
      if(!target||pendingControls.has("stop:")){showError("errorDash","Device playback not requested.");return}
      body.cast_target=target;
    }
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
    // #317: no answer means the link is gone. Controls waiting behind this one are dropped, never sent later.
    const lost=!queueEdit&&pendingControls.size>0&&(err instanceof TypeError||err.name==="AbortError");
    if(lost)pendingControls.clear();
    showError("errorDash",lost?"The connection was lost; the controls you pressed after that were not sent.":err.message);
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
window.addEventListener("sc-play-to-device",event=>{
  const id=event.detail?.id;
  if(typeof id==="string"&&queueState.some(row=>row.id===id))void act("queue_play",undefined,{id});
});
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
    if(input.value===submitted){input.value=confirmed;globalThis.scDraftSaved?.(input)}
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
    if(input.value.trim()===submitted){input.value=data.room.name;globalThis.scDraftSaved?.(input)}
    renderRoomIdentity(data.room);
    feedback.textContent="Room name updated for everyone in this room.";
    refresh();
  }catch(error){if(current())feedback.textContent=error.message||"Could not rename this room. Try again."}
  finally{if(roomRenameEdit===request){roomRenameEdit=null;button.disabled=false}}
}
$("roomNameForm").addEventListener("submit",saveRoomName);
$("takeoverPlayNow").addEventListener("click",()=>{const token=Number($("takeoverPlayNow").dataset.token);if(Number.isInteger(token)&&token>0)act("recover",undefined,{token})});
$("recoverCast").addEventListener("click",()=>{const token=Number($("recoverCast").dataset.token);if(Number.isInteger(token)&&token>0)act("recover",undefined,{token})});
$("musicAutogain").addEventListener("change",()=>act("music_autogain",$("musicAutogain").checked));
""" + UPLOAD_JS + r"""// Smart Upload is storage-only; never fall through to the room uploader.
let smartTransfer=null,smartRunning=false,smartPaused=false,smartShareMode=false,pendingReselectShareId=null;
const smartShareSourceControllers=new Map();
function retainSmartShareSource(file,sourceId,report=()=>{}){
  if(!file||typeof sourceId!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(sourceId)||typeof runBrowserRangeSource!=="function")return;
  smartShareSourceControllers.get(sourceId)?.abort();
  const controller=new AbortController();smartShareSourceControllers.set(sourceId,controller);
  void runBrowserRangeSource(file,sourceId,controller.signal).catch(()=>{
    if(!stalePage)report("The original file source paused. Keep this page open or reselect the file to resume sharing.");
  }).finally(()=>{if(smartShareSourceControllers.get(sourceId)===controller)smartShareSourceControllers.delete(sourceId)});
}
function resetSmartUpload(){
  smartTransfer=null;smartPaused=true;pendingReselectShareId=null;
  $("smartUploadFiles").value="";
  if(smartShareMode){$("smartUploadFiles").setAttribute("accept",$("smartUploadFiles").dataset.mediaAccept||"");smartShareMode=false}
  $("smartUploadProgress").value=0;
  $("smartUploadStatus").textContent="Choose video or audio files to store without playing.";
  syncSmartUpload();
}
function syncSmartUpload(){
  const files=$("smartUploadFiles"),button=$("smartUploadStart");
  files.disabled=smartRunning||!!smartTransfer;
  button.disabled=smartRunning||(!smartTransfer&&!files.files.length);
  button.textContent=smartTransfer?"Resume / retry":(smartTransfer?.shareMode||smartShareMode?"Share file(s)":"Smart Upload");
  $("smartUploadPause").hidden=!smartRunning;
  $("smartUploadForget").hidden=smartRunning||!smartTransfer;
  const box=$("smartUploadBox");if(box?.dataset)box.dataset.transfer=String(smartRunning||!!smartTransfer);
}
function appendSmartShareResult(urlValue,qrValue,name){
  const link=new URL(urlValue,location.href),qr=new URL(qrValue,location.href);
  if(link.origin!==location.origin||qr.origin!==location.origin||!/^\/share\/[A-Za-z0-9_-]{43}$/.test(link.pathname)||!/^\/share\/[A-Za-z0-9_-]{43}\/qr\.png$/.test(qr.pathname))throw Error("Host returned an invalid share link");
  const row=document.createElement("li"),anchor=document.createElement("a"),image=document.createElement("img");
  anchor.href=link.href;anchor.textContent=name;anchor.rel="noreferrer";row.append(anchor);
  image.src=qr.href;image.alt="QR code for "+name;image.width=88;image.height=88;image.loading="lazy";row.append(image);
  $("smartShareLinks").append(row);$("smartShareResults").hidden=false;
}
async function smartUploadRun(){
  if(smartRunning||uploading||pendingUpload||batchFiles||!csrf||stalePage){
    showError("smartUploadStatus","Finish the existing transfer or reconnect first.");return;
  }
  const files=Array.from($("smartUploadFiles").files),session=csrf;
  if(!smartTransfer){
    if(!files.length)return;
    if(files.some(f=>!validUploadProgress(0,f.size)||(!smartShareMode&&!/\.(mp4|m4v|mkv|mov|avi|webm|ts|mpeg|mpg|wmv|m2ts|mts|vob|flv|ogv|3gp|3g2|mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(f.name)))){
      showError("smartUploadStatus","Choose non-empty supported video or audio files.");return;
    }
    smartTransfer={files,index:0,id:null,digest:null,session,shareMode:smartShareMode};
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
      if(!job.id)$("smartUploadProgress").value=0;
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
        try{state=await request("POST","/api/uploads",JSON.stringify({name:file.name,size:file.size,storage_only:true,expected_sha256:job.digest}),json)}
        catch(error){
          if(job.shareMode&&error.status===507&&error.code==="upload.disk_full"){
            const notLocalBody={not_local:true,name:file.name,size:file.size,expected_sha256:job.digest};
            if(pendingReselectShareId)notLocalBody.reselect_id=pendingReselectShareId;
            const notLocal=await request("POST","/api/share",JSON.stringify(notLocalBody),json);
            appendSmartShareResult(notLocal.url,notLocal.qr_url,file.name);
            if(notLocal.source_id)retainSmartShareSource(file,notLocal.source_id,say);
            say(label+" · Not local · link can pull while this page keeps the source open; reselect to resume later");
            pendingReselectShareId=null;job.index++;job.digest=null;continue;
          }
          throw error;
        }
        if(state.storage_only!==true||typeof state.id!=="string"||!/^[A-Za-z0-9_-]{32}$/.test(state.id))
          throw Error("Host did not reserve storage-only media. Nothing will be queued or cast.");
        job.id=state.id;
      }
      const path="/api/uploads/"+job.id;
      state=await request("GET",path);
      const valid=s=>s.storage_only===true&&s.id===job.id&&s.size===file.size&&validUploadProgress(s.received,file.size)&&s.ready_to_cast===false;
      const stored=s=>valid(s)&&s.received===file.size&&s.committed===file.size&&s.complete===true&&s.receipt_saved===true&&s.dispatch_state==="stored";
      if(!valid(state)||!validUploadChunkSize(state.chunk_size))throw Error("Storage-only reservation not confirmed");
      const reportProgress=()=>{
        const received=state.received;
        $("smartUploadProgress").value=received*100/file.size;
        say(label+" · "+fileUnits(received)+" received · "+fileUnits(Math.min(received,Math.max(0,Number(state.committed)||0)))+" durable");
      };
      reportProgress();
      let chunk=initialUploadChunkSize(state.chunk_size),limit=state.chunk_size;
      while(state.received<file.size){
        const offset=state.received,end=Math.min(offset+chunk,file.size),started=performance.now();
        state=await request("PUT",path,file.slice(offset,end),{"Content-Type":"application/octet-stream","Content-Range":`bytes ${offset}-${end-1}/${file.size}`});
        if(state.received!==end||state.size!==file.size||state.ready_to_cast!==false)throw Error("Unexpected upload acknowledgement. Resume to check host progress.");
        chunk=nextUploadChunkSize(chunk,end-offset,Math.max(1,performance.now()-started),limit);
        reportProgress();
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
      if(job.shareMode){
        say(label+" · creating your LAN link…");
        const shareBody={upload_id:job.id};if(pendingReselectShareId)shareBody.reselect_id=pendingReselectShareId;
        const shared=await request("POST","/api/share",JSON.stringify(shareBody),json);
        appendSmartShareResult(shared.url,shared.qr_url,file.name);
        pendingReselectShareId=null;
      }
      job.index++;job.id=null;job.digest=null;
      window.dispatchEvent(new Event("sc-smart-upload-stored"));
    }
    say(job.shareMode?job.files.length+" file(s) stored and ready to share by LAN link or QR. Queue and TV unchanged.":job.files.length+" file(s) verified and stored on this SmoothCast computer. Queue and TV unchanged.");
    smartTransfer=null;$("smartUploadFiles").value="";
    if(smartShareMode){$("smartUploadFiles").setAttribute("accept",$("smartUploadFiles").dataset.mediaAccept||"");smartShareMode=false}
  }catch(error){say((error.message||"Smart Upload interrupted")+" · Retry to check the saved position.")}
  finally{
    smartRunning=uploading=false;syncSmartUpload();
    if(csrf)updateUploadControls();else loginButton.disabled=false;
  }
}
$("smartUploadFiles").addEventListener("change",()=>{
  if(!$("smartUploadFiles").dataset.mediaAccept)$("smartUploadFiles").dataset.mediaAccept=$("smartUploadFiles").getAttribute("accept")||"";
  if(!$("smartUploadFiles").files.length&&smartShareMode){$("smartUploadFiles").setAttribute("accept",$("smartUploadFiles").dataset.mediaAccept);smartShareMode=false}
  $("smartUploadProgress").value=0;showError("smartUploadStatus",$("smartUploadFiles").files.length+" file(s) selected. Review, then "+(smartShareMode?"Share file(s).":"Smart Upload."));syncSmartUpload();
});
$("smartUploadFiles").addEventListener("cancel",()=>{pendingReselectShareId=null;smartShareMode=false;syncSmartUpload()});
$("smartShareOpen").addEventListener("click",()=>{
  if(smartRunning||smartTransfer)return;
  const files=$("smartUploadFiles");if(!files.dataset.mediaAccept)files.dataset.mediaAccept=files.getAttribute("accept")||"";
  smartShareMode=true;$("smartShareLinks").replaceChildren();$("smartShareResults").hidden=true;
  files.removeAttribute("accept");files.click();
});
let activeSmartSharePull=null;
$("smartShareImport").addEventListener("click",async()=>{
  const button=$("smartShareImport"),url=$("smartShareImportUrl").value.trim(),status=$("smartShareImportStatus");
  if(button.disabled||!url)return;
  button.disabled=true;$("smartUploadBox").dataset.pull="true";
  try{
    const started=await uploadRequest("POST","/api/share/pull",JSON.stringify({share_url:url}),{"Content-Type":"application/json"});
    if(!started.ok||!/^[0-9a-f]{24}$/.test(started.id))throw Error("The source did not accept this share.");
    activeSmartSharePull={id:started.id,url};$("smartShareImportPause").hidden=false;
    status.textContent=started.name+" · connecting to source";
    while(true){
      await new Promise(resolve=>setTimeout(resolve,700));
      const progress=await uploadRequest("GET","/api/share/pull/"+started.id);
      status.textContent=progress.name+" · "+fileUnits(progress.committed)+" of "+fileUnits(progress.size)+" durable · "+progress.note;
      if(progress.state==="complete"){
        status.textContent=progress.name+" · verified and added to this computer’s Media pool";
        window.dispatchEvent(new Event("sc-smart-upload-stored"));break;
      }
      if(progress.state==="incomplete"){
        status.textContent=(progress.note.includes("cancelled")?"Paused · ":"Source unavailable · ")+"Paste the same link and retry to resume from the last durable chunk.";break;
      }
    }
  }catch(error){status.textContent=(error.message||"Share transfer failed")+" · Paste the same link to resume."}
  finally{activeSmartSharePull=null;$("smartShareImportPause").hidden=true;button.disabled=false;$("smartUploadBox").dataset.pull="false"}
});
$("smartShareImportPause").addEventListener("click",async()=>{
  const pull=activeSmartSharePull;if(!pull)return;
  try{await uploadRequest("POST","/api/share/pull/"+pull.id+"/pause",null);$("smartShareImportStatus").textContent="Pausing; progress is saved so it can resume…"}
  catch(error){$("smartShareImportStatus").textContent=error.message||"Could not pause the transfer."}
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
  $("smartUploadBox").open=true;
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
  // Torrent-only drops go to the add-link box and leave a pending media selection alone.
  const dropped=Array.from(files);
  if(dropped.length&&dropped.every(f=>/\.torrent$/i.test(f.name))){void stageTorrentFiles(dropped);return}
  try{
    quickCastIntent=false;
    $("uploadQueue").checked=true;
    // The same file dropped twice (same name, size and modified time) is one upload.
    const seen=new Set(),unique=[];
    for(const f of Array.from(files)){
      const key=f.name+"\0"+f.size+"\0"+f.lastModified;
      if(!seen.has(key)){seen.add(key);unique.push(f)}
    }
    const dupes=files.length-unique.length;
    if(dupes>0){const dt=new DataTransfer();unique.forEach(f=>dt.items.add(f));files=dt.files}
    $("videoFile").files=files;
    $("videoFile").dispatchEvent(new Event("change"));
    say(dupes>0?`Files selected (${dupes} duplicate ${dupes===1?"was":"were"} skipped). Review and choose Upload and add.`
      :"Files selected. Review and choose Upload and add.");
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
  if(typeof takeTorrentFiles==="function")takeTorrentFiles();
  const file=$("videoFile").files[0],quick=quickCastIntent;quickCastIntent=false;
  // #4000 ruling 3: read the first few lengths now, so the upload never waits on a header.
  for(const picked of Array.from($("videoFile").files).slice(0,3))void lengthFor(picked);
  if(quick&&file){
    if($("videoFile").files.length!==1||/\.(mp3|aac|m4a|flac|ogg|opus|wav|aiff|aif|wma|oga|mka)$/i.test(file.name)){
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
// #9125: a picked/dropped .torrent uses the same admission route as a pasted magnet.
// Owner, 1 January 2027 (#10581): pasting a link anywhere adds it in one step; dropping a magnet does too.
function magnetFromText(text){
  const match=/^magnet:\?([^#\s]+)$/i.exec(String(text||"").trim());
  if(!match)return null;
  const xt=new URLSearchParams(match[1]).getAll("xt");
  return xt.length===1&&/^urn:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})$/i.test(xt[0])?"magnet:?xt="+xt[0]:null;
}
// The one supported link in a paste, as it should be sent; null for ordinary text.
function linkFromPaste(text){
  const url=String(text||"").trim();
  return magnetFromText(url)||(classifyLink(url).kind==="youtube"?url:null);
}
// Panes switch on the hash, so act only once the box's pane is on screen.
function revealLinkBox(then){
  if(location.hash==="#linkAcquisition"){then();return}
  addEventListener("hashchange",()=>setTimeout(then,0),{once:true});
  location.hash="#linkAcquisition";
}
function stageMagnet(url,message){
  const input=$("linkInput"),button=$("linkSubmit");
  input.value=url;input.dispatchEvent(new Event("input"));
  showError("linkFeedback",message);
  revealLinkBox(()=>{
    input.scrollIntoView({block:"nearest"});
    if(!button.disabled)button.focus({preventScroll:true});
  });
}
// Owner, 1 January 2027 (#10652): a paste outside Queue leaves the viewer where they are.
let pasteNoticeTimer=null;
function pasteNotice(text,bad=false){
  const box=$("pasteNotice");
  clearTimeout(pasteNoticeTimer);
  $("pasteNoticeText").textContent=text;box.dataset.tone=bad?"error":"";box.hidden=!text;
  if(text&&!bad)pasteNoticeTimer=setTimeout(()=>{box.hidden=true},8000);  // a problem stays until the next move
}
window.addEventListener("hashchange",()=>pasteNotice(""));
async function addLinkInPlace(url){
  const session=csrf,input=$("linkInput");
  const keep=reason=>{input.value=url;updateLinkControls();pasteNotice(reason+" The link is kept in Queue.",true)};
  const refusal=linkRefusal(classifyLink(url).kind);
  if(refusal){keep(refusal);return}
  pasteNotice("Adding link…");
  try{const message=await sendLink(url);if(csrf===session)pasteNotice(message)}
  catch(error){if(csrf===session)keep(error.message)}
}
// Uses the link form's own checks. Where it cannot submit, the link stays in the box with the reason.
function addPageLink(url){
  if($("dashboard").getAttribute("data-room-blade")!=="queuePanel"){
    if(linkPosting)pasteNotice("Still sending the last link. Paste this one again in a moment.",true);
    else void addLinkInPlace(url);
    return;
  }
  if(linkPosting){  // never replace the link being sent: its reply clears the box
    revealLinkBox(()=>{});showError("linkFeedback","Still sending the last link. Paste or drop this one again in a moment.");
    return;
  }
  stageMagnet(url,"");
  submitLinkBox();
}
function submitLinkBox(){
  const button=$("linkSubmit");
  if(!button.disabled)$("linkForm").requestSubmit(button); // existing readiness, idempotency and server checks
  else showError("linkFeedback","Link kept here. "+($("linkAvailability")?.textContent||"Downloads are not ready."));
}
async function stageTorrentFiles(files){
  const session=csrf,accepted=[];
  const say=text=>{showError("uploadStatus",text);showError("linkFeedback",text)};
  revealLinkBox(()=>{});
  for(let i=0;i<files.length;i++){
    const file=files[i],progress=accepted.length?"Queued "+accepted.length+" of "+files.length+". ":"";
    if(!(file.size>0&&file.size<=2*1024*1024)){
      say(progress+file.name+" is empty or over 2 MiB, so it is not a usable torrent file.");
      return false;
    }
    say(progress+"Checking "+file.name+"…");
    try{
      const bytes=new Uint8Array(await file.arrayBuffer());
      let binary="";
      for(let offset=0;offset<bytes.length;offset+=32768)
        binary+=String.fromCharCode(...bytes.subarray(offset,offset+32768));
      const found=await post("/api/link-jobs/inspect",{torrent:btoa(binary)});
      if(!session||csrf!==session||stalePage)return false;
      try{
        const result=await sendLink(found.url);
        if(!session||csrf!==session||stalePage)return false;
        accepted.push(found.name);
        say("Added to acquisition: "+found.name+" ("+fileUnits(found.size)+"). "+
          (result||"Follow progress in Queue."));
      }catch(error){
        if(!session||csrf!==session||stalePage)return false;
        const message=progress+"Torrent recognised: "+found.name+" ("+fileUnits(found.size)+"). "+
          (error.message||"Download was not accepted.");
        stageMagnet(found.url,message);
        showError("uploadStatus",message);
        return false;
      }
    }catch(error){
      if(!session||csrf!==session||stalePage)return false;
      say(progress+file.name+": "+(error.message||"Torrent could not be read."));
      return false;
    }
  }
  if(accepted.length>1)say("Added "+accepted.length+" torrents to acquisition: "+accepted.join(", ")+". Follow progress in Queue.");
  return accepted.length===files.length;
}
// Takes .torrent files out of the media selection; true when nothing else is left.
function takeTorrentFiles(){
  const picker=$("videoFile"),all=Array.from(picker.files);
  const torrents=all.filter(f=>/\.torrent$/i.test(f.name));
  if(!torrents.length)return false;
  const media=all.filter(f=>!torrents.includes(f));
  if(!media.length)picker.value="";
  else{const rest=new DataTransfer();media.forEach(f=>rest.items.add(f));picker.files=rest.files}
  if(quickCastIntent){quickCastIntent=false;endQuickCastFlow(0)}
  void stageTorrentFiles(torrents);
  return !media.length;
}
function magnetIntakeAllowed(event){
  return !!csrf&&!stalePage&&!event.defaultPrevented&&!event.target?.closest?.("input,textarea,[contenteditable]");
}
document.addEventListener("paste",event=>{
  const url=linkFromPaste(event.clipboardData?.getData("text/plain"));
  if(!url||!csrf||stalePage||event.defaultPrevented)return;
  const field=event.target,box=field===$("linkInput"),live=field===$("liveLinkInput");
  // Link and Find boxes add at once. Any other text field (a name, a setting) keeps what is pasted into it.
  if(!box&&!live&&field!==$("findInput")&&!magnetIntakeAllowed(event))return;
  if(box&&field.disabled)return;
  event.preventDefault();   // also keeps a long magnet's tracker list from being cut short
  if(!box&&!live){addPageLink(url);return}
  field.value=url;field.dispatchEvent(new Event("input"));
  if(live)$("liveLinkForm").requestSubmit();else submitLinkBox();
});
// Only text/uri-list: the queue's own reorder drag carries plain text. A dragged
// file may carry a uri-list too, and stays with the file drop handlers.
function linkDrag(event){
  const types=event.dataTransfer?.types;
  return !!types?.includes("text/uri-list")&&!types.includes("Files")&&magnetIntakeAllowed(event);
}
window.addEventListener("dragover",event=>{
  if(!linkDrag(event))return;
  event.preventDefault();event.dataTransfer.dropEffect="copy";
});
window.addEventListener("drop",event=>{
  if(!linkDrag(event))return;
  const url=magnetFromText(event.dataTransfer.getData("text/uri-list").split(/\r?\n/).find(line=>line&&line[0]!=="#"));
  if(!url)return;
  event.preventDefault();
  addPageLink(url);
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
  if(document.hidden){hiddenSince=Date.now();stopPlayhead();clearTimeout(statusTimer);statusRequest?.abort("superseded");roomEvents.stop();return}
  if(statusFailures>0||(hiddenSince&&Date.now()-hiddenSince>30000))roomUnconfirmed=true;
  statusFailures=0;
  if(csrf&&!stalePage){
    // A retained room is already usable. Revalidate in place regardless of
    // tab age; status/session recovery still owns freshness and permissions.
    paintPlayhead();schedulePlayhead();
  }
  if(!csrf){if(window.scBootPending?.())window.scRetrySession?.();else void checkUnjoinedBuild()}
  refresh();
});
window.addEventListener("online",()=>{if(statusFailures>0)roomUnconfirmed=true;statusFailures=0;if(!csrf&&window.scBootPending?.())window.scRetrySession?.();else refresh()});
$("scBootRetry")?.addEventListener("click",()=>{
  statusFailures=0;
  if(csrf&&!stalePage)refresh();
  else if(!stalePage)window.scRetrySession?.();
  else window.scReloadAfterUpdate?.();
});

const MEDIA={audio:null,owner:null};
function browserJumpSeconds(direction){
  if(direction!=="back"&&direction!=="forward")return 10;
  try{
    const n=Number(localStorage.getItem("sc_jump_"+direction));
    return [5,10,15,20,30,60].includes(n)?n:10;
  }catch(_){return 10}
}
function browserJumpSteps(){return {back:browserJumpSeconds("back"),forward:browserJumpSeconds("forward")}}
function mediaSeekOffset(d,direction){
  return Number.isFinite(d?.seekOffset)&&d.seekOffset>0?d.seekOffset:browserJumpSeconds(direction);
}
const mediaActions=["play","pause","nexttrack","previoustrack","seekto","seekbackward","seekforward"];
function lockControlsOn(){try{return localStorage.getItem("sc_lockscreen")!=="0"}catch(_){return true}}
function mediaSupported(){return typeof navigator!=="undefined"&&"mediaSession" in navigator&&typeof MediaMetadata==="function"}
function mediaAction(name,fn){try{navigator.mediaSession.setActionHandler(name,fn)}catch(_){} }
function mediaPosition(duration,position,rate){
  try{if(Number.isFinite(duration)&&duration>0&&Number.isFinite(position)&&Number.isFinite(rate)&&rate>0)
    navigator.mediaSession.setPositionState({duration,position:Math.max(0,Math.min(duration,position)),playbackRate:rate});
  else navigator.mediaSession.setPositionState()}catch(_){}
}
function mediaClear(){
  if(MEDIA.audio)MEDIA.audio.pause();
  if(MEDIA.owner){MEDIA.owner=null;for(const name of mediaActions)mediaAction(name,null)}
  navigator.mediaSession.playbackState="none";navigator.mediaSession.metadata=null;mediaPosition();
}
function mediaRoomActive(s){return !!s?.title&&s.active!==false&&["PLAYING","PAUSED","BUFFERING"].includes(s.state)}
// Only one local player owns OS media keys; neither can command the room.
function mediaLocalKind(){
  // Queued preview depends on room authority; private blob playback does not.
  if(csrf&&!stalePage&&window.scLocalPreview?.active())return "local";
  const root=$("openLocal"),video=$("openLocalVideo");
  return root&&!root.hidden&&video?.getAttribute("src")?.startsWith("blob:")?"file":null;
}
function bindMediaSession(kind,key,video=null){
  const previous=MEDIA.owner,session=kind==="file"?null:csrf;
  if(previous?.kind===kind&&previous.key===key&&previous.session===session&&previous.video===video)return;
  const owner=MEDIA.owner={kind,key,session,video},state=()=>shortcutState||{};
  // Only a browser-owned private file can keep its controls without room authority.
  const current=()=>MEDIA.owner===owner&&lockControlsOn()&&
    (kind==="file"||!!csrf&&csrf===owner.session&&!stalePage);
  const local=()=>current()&&mediaLocalKind()===kind&&video&&!video.hidden&&!!key&&video.getAttribute("src")===key&&!video.error;
  const set=(name,fn)=>mediaAction(name,fn);
  if(kind==="local"||kind==="file"){
    const seek=t=>{if(local()&&video.readyState>=1&&Number.isFinite(video.duration)&&video.duration>0&&Number.isFinite(t)){
      try{video.currentTime=Math.min(video.duration,Math.max(0,t))}catch(_){}
    }};
    const move=id=>{if(local()){const button=$(id);if(button&&!button.disabled)button.click()}};
    set("play",()=>{if(local()&&video.paused)void video.play().catch(()=>{})});
    set("pause",()=>{if(local()&&!video.paused)video.pause()});
    set("nexttrack",kind==="local"?()=>move("localPreviewNext"):null);
    set("previoustrack",kind==="local"?()=>move("localPreviewPrevious"):null);
    set("seekto",d=>seek(d?.seekTime));
    set("seekbackward",d=>{if(local())seek(video.currentTime-mediaSeekOffset(d,"back"))});
    set("seekforward",d=>{if(local())seek(video.currentTime+mediaSeekOffset(d,"forward"))});
    return;
  }
  // Room callbacks are invalid once local playback, a new session or opt-out takes over.
  const ok=a=>{if(!current()||mediaLocalKind())return false;const s=state();
    return mediaRoomActive(s)&&(s.session_id||null)===key&&(!s.external_view||(a==="play_pause"?!!s.can_play_pause:a==="seek"?!!s.can_seek:false))};
  set("play",()=>{if(ok("play_pause")&&state().state==="PAUSED")act("play_pause")});
  set("pause",()=>{if(ok("play_pause")&&["PLAYING","BUFFERING"].includes(state().state))act("play_pause")});
  set("nexttrack",()=>{if(ok("next"))act("next")});
  set("previoustrack",()=>{if(ok("previous"))act("previous")});
  set("seekto",d=>{if(ok("seek")&&d&&Number.isFinite(d.seekTime))act("seek",Math.max(0,d.seekTime))});
  set("seekbackward",d=>{if(ok("seek"))act("seek",Math.max(0,(Number(state().position)||0)-mediaSeekOffset(d,"back")))});
  set("seekforward",d=>{if(ok("seek"))act("seek",(Number(state().position)||0)+mediaSeekOffset(d,"forward"))});
}
window.addEventListener("sc-local-preview-change",()=>syncMediaSession(shortcutState));
window.addEventListener("sc-open-local-change",()=>syncMediaSession(shortcutState));
// Local events update the OS view; no extra audio element, timer or network request.
const localSessionVideo=$("localPreviewVideo"),fileSessionVideo=$("openLocalVideo");
for(const [kind,video] of [["local",localSessionVideo],["file",fileSessionVideo]])
  for(const event of ["loadedmetadata","durationchange","play","playing","pause","waiting","seeked","ratechange","ended","emptied","error"])
    video?.addEventListener(event,()=>{if(mediaLocalKind()===kind)syncMediaSession(shortcutState)});
function mediaAudio(){
  if(!MEDIA.audio){const a=new Audio();a.setAttribute("disableremoteplayback","");a.src="/silence.wav";a.loop=true;a.volume=0.0001;a.setAttribute("aria-hidden","true");MEDIA.audio=a}
  return MEDIA.audio;
}
function syncMediaSession(s){
  if(!mediaSupported())return;
  const localKind=mediaLocalKind();
  if(!lockControlsOn()||(localKind!=="file"&&(!csrf||stalePage))){mediaClear();return}
  const ms=navigator.mediaSession;
  if(localKind){
    if(MEDIA.audio&&!MEDIA.audio.paused)MEDIA.audio.pause();
    const video=localKind==="file"?fileSessionVideo:localSessionVideo,key=video?.getAttribute("src")||null;
    bindMediaSession(localKind,key,video);
    const title=(localKind==="file"?$("openLocalTitle")?.textContent:$("localPreviewItem")?.selectedOptions?.[0]?.textContent)||"Local media";
    if(ms.metadata?.title!==title||ms.metadata?.album!=="SmoothCast - This device"){
      try{ms.metadata=new MediaMetadata({title,album:"SmoothCast - This device"})}catch(_){}
    }
    const ready=!!key&&video&&!video.hidden&&!video.error;
    ms.playbackState=!ready||video.ended?"none":video.paused||video.readyState<3?"paused":"playing";
    if(ready&&video.readyState>=1)mediaPosition(video.duration,video.currentTime,video.playbackRate);else mediaPosition();
    return;
  }
  if(!mediaRoomActive(s)){mediaClear();return}
  bindMediaSession("room",s.session_id||null);
  const a=mediaAudio();
  if(a.paused){const p=a.play();if(p&&p.catch)p.catch(()=>{})}
  try{ms.metadata=new MediaMetadata({title:String(s.title),artist:String(s.artist||""),album:s.receiver?"SmoothCast - "+s.receiver:"SmoothCast"})}catch(_){}
  ms.playbackState=s.state==="PLAYING"?"playing":"paused";
  const rate=typeof s.rate==="number"&&Number.isFinite(s.rate)&&s.rate>=0.05&&s.rate<=4?s.rate:1;
  mediaPosition(Number(s.duration)||0,projectPosition(s,s.snapshot_age_ms,0),rate);
}
// Logout, expiry and update-notice paths revoke room ownership immediately; private files survive.
window.scReleaseMediaSession=()=>{try{syncMediaSession(shortcutState)}catch(_){}};
(()=>{
  const status=$("browserJumpStatus");
  const repaint=()=>{
    for(const [direction,id,sign,verb] of [["back","seekBackTen","\u2212","back"],["forward","seekForwardTen","+","forward"]]){
      const button=$(id),n=browserJumpSeconds(direction);
      if(!button)continue;
      button.textContent=sign+n+" s";
      button.setAttribute("aria-label","Seek "+verb+" "+n+" seconds");
      button.title="Move playback "+n+" seconds "+(direction==="back"?"earlier":"later")+" when seeking is supported.";
    }
  };
  for(const [direction,id] of [["back","browserJumpBack"],["forward","browserJumpForward"]]){
    const field=$(id);if(!field)continue;
    field.value=String(browserJumpSeconds(direction));
    field.addEventListener("change",()=>{
      const n=Number(field.value);
      if([5,10,15,20,30,60].includes(n)){
        try{localStorage.setItem("sc_jump_"+direction,String(n));if(status)status.textContent="Saved for this browser."}
        catch(_){if(status)status.textContent="Browser storage is unavailable; the preference could not be saved."}
      }
      field.value=String(browserJumpSeconds(direction));repaint();
    });
  }
  window.addEventListener("storage",event=>{
    if(event.key!==null&&event.key!=="sc_jump_back"&&event.key!=="sc_jump_forward")return;
    for(const [direction,id] of [["back","browserJumpBack"],["forward","browserJumpForward"]]){
      const field=$(id);if(field)field.value=String(browserJumpSeconds(direction));
    }
    repaint();
  });
  repaint();
})();
(()=>{
  const box=$("lockControls");if(!box)return;
  box.checked=lockControlsOn();
  box.addEventListener("change",()=>{
    try{localStorage.setItem("sc_lockscreen",box.checked?"1":"0")}catch(_){}
    syncMediaSession(shortcutState);
  });
})();

// Preserve a visible result's viewport coordinate across a synchronous Find update.
// Capture at delivery time, never when a request starts: the reader may have scrolled.
function captureFindViewport(){
  const pane=$("findPanel"),dash=$("dashboard"),scroll=document.scrollingElement;
  if(!pane||!dash||!scroll||dash.dataset.roomBlade!=="findPanel"||scroll.scrollTop<=1)return ()=>{};
  const top=Math.max(0,$("appBar")?.getBoundingClientRect().bottom||0);
  const selector="[data-find-anchor],h2,h3,.find-group-head,.find-season-head";
  const visible=el=>{
    if(!el.getClientRects().length)return false;
    const r=el.getBoundingClientRect();
    return r.bottom>top&&r.top<window.innerHeight;
  };
  const before=[...pane.querySelectorAll(selector)].filter(visible).map(el=>({
    el,key:el.dataset.findAnchor,top:el.getBoundingClientRect().top
  })).sort((a,b)=>Math.abs(a.top-top)-Math.abs(b.top-top)).slice(0,12);
  const oldTop=scroll.scrollTop;
  return ()=>{
    if(dash.dataset.roomBlade!=="findPanel")return;
    const live=[...pane.querySelectorAll("[data-find-anchor]")];
    for(const a of before){
      const same=a.el.isConnected&&a.el.getClientRects().length?a.el:
        a.key?live.find(el=>el.dataset.findAnchor===a.key&&el.getClientRects().length):null;
      if(!same)continue;
      const delta=same.getBoundingClientRect().top-a.top;
      if(Math.abs(delta)>0.5)scroll.scrollTop+=delta;
      return;
    }
    // The anchor was withdrawn: retain the previous absolute position, clamped by the browser.
    if(Math.abs(scroll.scrollTop-oldTop)>0.5)scroll.scrollTop=oldTop;
  };
}
globalThis.scCaptureFindViewport=captureFindViewport;
(()=>{
  const input=$("findInput"),out=$("findResults"),status=$("findStatus");
  const empty=$("findEmpty"),reset=$("findReset");
  if(!input||!out||!status)return;
  let timer=null,source=null,controller=null,searchGeneration=0,libraryInterrupted=null,librarySession="";
  const clock=s=>{s=Math.round(Number(s)||0);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s%60).padStart(2,"0")};
  const LABELS={films:"Films",shows:"Shows",episodes:"Episodes",artists:"Artists",albums:"Albums",songs:"Songs",other:"Other"};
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
      const go=document.createElement("button");go.className="tiny";go.type="button";go.dataset.entryAction="true";go.textContent="Show";go.setAttribute("aria-label","Show songs for "+(it.name||"this item"));
      go.addEventListener("click",()=>{input.value=(type==="artists"?"artist:":"album:")+JSON.stringify(it.name);input.dispatchEvent(new Event("input"));run()});
      const a=document.createElement("div");a.className="queue-actions";a.append(go);li.append(a);return li;
    }
    if(type==="shows"){
      meta.textContent=it.count+" episode"+(it.count===1?"":"s");text.append(title,meta);li.append(text);
      // Open the show: its episodes by season, each playable, with whole seasons queueable.
      const go=document.createElement("button");go.className="tiny";go.type="button";go.dataset.entryAction="true";go.textContent="Episodes";go.setAttribute("aria-label","Show episodes of "+(it.name||"this show"));
      go.addEventListener("click",()=>{input.value="show:"+JSON.stringify(String(it.name||"").replace(/"/g,""));input.dispatchEvent(new Event("input"));run()});
      const a=document.createElement("div");a.className="queue-actions";a.append(go);li.append(a);return li;
    }
    const bits=[it.year,it.artist,it.album,it.duration?clock(it.duration):""].filter(Boolean);
    meta.textContent=bits.join(" - ");
    const where_=document.createElement("div");where_.className="muted find-availability";where_.textContent=where(it.copies);
    text.append(title,meta,where_);li.append(text);
    const feedback=document.createElement("p");feedback.className="field-hint";feedback.setAttribute("role","status");text.append(feedback);
    const add=document.createElement("button");add.className="tiny";add.type="button";add.dataset.entryAction="true";add.textContent="Add to Up Next";add.setAttribute("aria-label","Add "+(it.title||it.name||"media")+" to Up Next");
    if(!(it.copies||[]).some(c=>c.online)){add.disabled=true;add.title="Its computer is offline"}
    // #4459: a re-add names the row it matched; the guest jumps there or, for a playing title with no row, adds it anyway.
    let warn=true;
    function jumpToQueued(id){
      const go=()=>{const row=[...document.querySelectorAll("#queuePanel [data-queue-id]")].find(r=>r.dataset.queueId===id);
        if(row){row.scrollIntoView({block:"center"});row.querySelector("button")?.focus()}};
      if(location.hash==="#queuePanel")go();
      else{addEventListener("hashchange",()=>setTimeout(go,0),{once:true});location.hash="#queuePanel"}
    }
    function offerDuplicate(dup){
      const choice=document.createElement("button");choice.className="tiny secondary";choice.type="button";
      if(dup.id){choice.textContent="Jump there";choice.addEventListener("click",()=>jumpToQueued(dup.id))}
      else{choice.textContent="Add anyway";choice.addEventListener("click",()=>{warn=false;add.disabled=false;add.click()})}
      feedback.append(" ",choice);
    }
    add.addEventListener("click",async()=>{
      if(add.disabled)return;
      add.disabled=true;feedback.textContent="Submitting request…";
      const session=csrf,warned=warn;warn=true;
      try{
        const d=await post("/api/action",{action:"queue_add_key",key:it.id,queue_revision:queueRevision,...(warned?{warn_duplicate:true}:{}),
          queue_command_id:"qa"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
        if(csrf!==session)return;
        // A remote copy may still be transferring. Acknowledgement is not queue confirmation.
        feedback.textContent=d.message||"Request accepted; check Up Next for confirmation.";
        if(d.duplicate){add.textContent="Add to Up Next";add.disabled=false;offerDuplicate(d.duplicate);void refresh();return}
        add.textContent=d.message==="Added to the queue."?"Added":"Requested";add.dataset.added="Add to Up Next";
        void refresh();
      }catch(err){if(csrf===session){feedback.textContent=err.message||"Could not add media. Retry.";add.disabled=false;void refresh()}}
    });
    const play=document.createElement("button");play.className="tiny";play.type="button";play.dataset.entryAction="true";play.textContent="Play";play.setAttribute("aria-label","Play "+(it.title||it.name||"media")+" now");
    if(!(it.copies||[]).some(c=>c.online)){play.disabled=true;play.title="Its computer is offline"}
    play.addEventListener("click",async()=>{
      if(play.disabled)return;
      play.disabled=true;feedback.textContent="Submitting request…";
      const session=csrf;
      try{
        const target=await confirmDeviceTarget(session);
        if(!target){feedback.textContent="Device playback not requested.";return}
        const d=await post("/api/action",{action:"play_key",cast_target:target,key:it.id,queue_revision:queueRevision,
          queue_command_id:"pk"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
        if(csrf!==session)return;
        feedback.textContent=d.message||"Playback requested; waiting for the TV or speaker.";
        void refresh();
      }catch(err){if(csrf===session){feedback.textContent=err.message||"Could not play media. Retry.";void refresh()}}
      finally{if(csrf===session&&(it.copies||[]).some(c=>c.online))play.disabled=false}
    });
    const a=document.createElement("div");a.className="queue-actions";a.append(play,add);li.append(a);return li;
  }
  const seasonName=season=>season==null?"Other episodes":season===0?"Specials":"Season "+season;
  function episodeTitle(it){
    const number=Number.isInteger(it.episode)?"E"+String(it.episode).padStart(2,"0"):"";
    const name=String(it.title||"").trim();
    return number&&name?number+" · "+name:number||name||"Untitled";
  }
  // A button that sends a list of library rows to Up Next in order, with a status line beside it.
  function queueAllControl(rows,words){
    const note=document.createElement("p");note.className="field-hint";note.setAttribute("role","status");
    const all=document.createElement("button");all.type="button";all.className="tiny";all.dataset.entryAction="true";all.textContent=words.text;
    all.title=words.why;all.setAttribute("aria-label",words.aria);
    const ready=rows.filter(it=>(it.copies||[]).some(c=>c.online));
    if(!ready.length){all.disabled=true;all.title="Its computer is offline"}
    all.addEventListener("click",async()=>{
      if(all.disabled)return;
      all.disabled=true;const session=csrf;let added=0;
      try{
        for(const it of ready){
          note.textContent="Adding "+(added+1)+" of "+ready.length+"…";
          await post("/api/action",{action:"queue_add_key",key:it.id,queue_revision:queueRevision,
            queue_command_id:"qs"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
          if(csrf!==session)return;
          added++;await refresh();
        }
        const skipped=rows.length-ready.length;
        note.textContent="Added "+added+" "+(added===1?words.one:words.many)+" to Up Next."+(skipped?" "+skipped+" on an offline computer "+(skipped===1?"was":"were")+" left out.":"");
        all.textContent=words.done;
      }catch(err){
        if(csrf!==session)return;
        note.textContent=(added?"Added "+added+" of "+ready.length+". ":"")+(err.message||"Could not add them. Retry.");
        all.disabled=false;void refresh();
      }
    });
    return {button:all,note};
  }
  // Open a playlist file the visitor already has: its entries are matched to the shared library by name.
  const playlistOpen=$("findPlaylistOpen"),playlistFile=$("findPlaylistFile");
  function showPlaylist(name,d){
    const rows=d.items||[],left=d.missing||[],leftCount=Number(d.missing_count)||left.length;
    const h=document.createElement("h3");h.textContent="Playlist: "+name;
    const summary=document.createElement("p");summary.className="muted";
    summary.textContent=rows.length+" of "+(Number(d.entries)||rows.length+leftCount)+" found in the shared library."+(d.truncated?" The playlist was longer than this page lists.":"");
    const head=document.createElement("div");head.className="season-head";
    const {button,note}=queueAllControl(rows,{text:"Add playlist to Up Next",done:"Playlist added",one:"item",many:"items",
      aria:"Add playlist "+name+" to Up Next",why:"Why use it: queue everything this playlist found, in the playlist's own order."});
    const close=document.createElement("button");close.type="button";close.className="tiny secondary";close.textContent="Close playlist";
    close.addEventListener("click",()=>{out.replaceChildren();status.textContent="";if(empty)empty.hidden=Boolean(input.value.trim());playlistOpen?.focus()});
    head.append(summary,button,close);
    const ul=document.createElement("ul");ul.className="find-list";ul.setAttribute("aria-label","Playlist "+name);
    rows.forEach((it,i)=>{const row=item(it,"playlist");row.dataset.findAnchor="library:playlist:"+i+":"+String(it.id??"");ul.append(row)});
    const parts=[h,head,note,ul];
    if(leftCount){
      const box=document.createElement("details");box.className="help";
      const sum=document.createElement("summary");sum.textContent="Left out ("+leftCount+")";
      const list=document.createElement("ul");
      for(const m of left){const li=document.createElement("li");li.textContent=String(m.name||"")+": "+String(m.reason||"");list.append(li)}
      if(leftCount>left.length){const li=document.createElement("li");li.textContent="and "+(leftCount-left.length)+" more";list.append(li)}
      box.append(sum,list);parts.push(box);
    }
    out.replaceChildren(...parts);
    if(empty)empty.hidden=true;      // the playlist takes the place of the empty Find page until closed
  }
  if(playlistOpen&&playlistFile){
    playlistOpen.addEventListener("click",()=>playlistFile.click());
    playlistFile.addEventListener("change",async()=>{
      const file=playlistFile.files&&playlistFile.files[0];playlistFile.value="";
      if(!file)return;
      const session=csrf;
      if(file.size>262144){status.textContent="That playlist is too large. The limit is 256 KB.";return}
      playlistOpen.disabled=true;status.textContent="Reading "+file.name+"…";
      try{
        const d=await post("/api/find/playlist",{text:await file.text(),name:file.name.slice(-255)});
        if(csrf!==session)return;
        input.value="";stop();showPlaylist(file.name,d);
        status.textContent=(d.items||[]).length?"":"Nothing in "+file.name+" matches a file in the shared library.";
      }catch(err){if(csrf===session)status.textContent=err.message||"Could not read that playlist. Retry."}
      finally{playlistOpen.disabled=false}
    });
  }
  // One album's songs in playing order, with the whole album queueable.
  function renderAlbum(group,target){
    const rows=(group.items||[]).filter(it=>!availableOnly||(it.copies||[]).some(c=>c.online));
    if(!rows.length)return 0;
    const artists=[...new Set(rows.map(it=>it.artist).filter(Boolean))];
    const h=document.createElement("h3");h.textContent="Album: "+group.album+(artists.length===1?" by "+artists[0]:"");
    const head=document.createElement("div");head.className="season-head";
    const count=document.createElement("span");count.className="muted";count.textContent=rows.length+(rows.length===1?" song":" songs");
    const {button,note}=queueAllControl(rows,{text:"Add album to Up Next",done:"Album added",one:"song",many:"songs",
      aria:"Add album "+group.album+" to Up Next",why:"Why use it: queue the whole album in its playing order."});
    head.append(count,button);
    const ul=document.createElement("ul");ul.className="find-list";ul.setAttribute("aria-label","Album "+group.album);
    const discs=new Set(rows.map(it=>it.disc||1)).size>1;
    for(const it of rows){
      const number=Number.isInteger(it.track)?(discs?(it.disc||1)+"-":"")+String(it.track).padStart(2,"0")+" · ":"";
      const row=item({...it,title:number+String(it.title||"Untitled")},"songs");row.dataset.findAnchor="library:album:"+String(it.id??"");ul.append(row);
    }
    target.append(h,head,note,ul);
    return rows.length;
  }
  // One show's episodes under season headings; a season can be sent to Up Next in viewing order.
  function renderEpisodes(group,target){
    const items=(group.items||[]).filter(it=>!availableOnly||(it.copies||[]).some(c=>c.online));
    if(!items.length)return 0;
    const h=document.createElement("h3");h.textContent=group.show?"Episodes of "+group.show:"Episodes";target.append(h);
    const seasons=new Map();
    for(const it of items){const key=Number.isInteger(it.season)?it.season:null;if(!seasons.has(key))seasons.set(key,[]);seasons.get(key).push(it)}
    for(const [season,rows] of seasons){
      const head=document.createElement("div");head.className="season-head";
      const name=document.createElement("h4");name.textContent=seasonName(season);
      const count=document.createElement("span");count.className="muted";count.textContent=rows.length+(rows.length===1?" episode":" episodes");
      const {button:all,note}=queueAllControl(rows,{text:"Add season to Up Next",done:"Season added",one:"episode",many:"episodes",
        aria:"Add "+seasonName(season)+(group.show?" of "+group.show:"")+" to Up Next",
        why:"Why use it: queue every episode of this season in order, so they play one after another."});
      head.append(name,count,all);
      const ul=document.createElement("ul");ul.className="find-list";ul.setAttribute("aria-label",(group.show?group.show+", ":"")+seasonName(season));
      for(const it of rows){const row=item({...it,title:episodeTitle(it)},"episodes");row.dataset.findAnchor="library:episodes:"+String(it.id??"");ul.append(row)}
      target.append(head,note,ul);
    }
    return items.length;
  }
  // Viewing order, as the server sorts it: season, then episode; specials and unnumbered rows last.
  function episodeRank(it){
    const s=Number.isInteger(it.season)?it.season:null,e=Number.isInteger(it.episode)?it.episode:null;
    return [s===null?1:0,s===0?1:0,s||0,e===null?1:0,e||0];
  }
  function byEpisode(a,b){
    const x=episodeRank(a),y=episodeRank(b);
    for(let i=0;i<x.length;i++)if(x[i]!==y[i])return x[i]-y[i];
    return String(a.title||"").localeCompare(String(b.title||""));
  }
  // A long show arrives a page at a time; this fetches the next page and redraws the whole list in order.
  function moreEpisodes(d,group,settled){
    const wrap=document.createElement("div");wrap.className="season-more";
    const note=document.createElement("p");note.className="field-hint";note.setAttribute("role","status");
    const more=document.createElement("button");more.type="button";more.className="tiny more";more.textContent="Show more episodes";
    more.addEventListener("click",async()=>{
      if(more.disabled)return;
      more.disabled=true;note.textContent="Loading more episodes…";
      const session=csrf,query=String(d.q||input.value);
      try{
        const response=await fetch("/api/search?q="+encodeURIComponent(query)+"&limit=100&cursor="+encodeURIComponent(d.next),{credentials:"same-origin"});
        const page=await response.json();
        if(!response.ok)throw Error(page.error||FAILED_REQUEST_COPY);
        if(csrf!==session||input.value.trim()!==query.trim())return;
        const extra=((page.groups||[]).find(x=>x.type==="episodes")||{}).items||[];
        const seen=new Set((group.items||[]).map(it=>it.id));
        const items=[...(group.items||[]),...extra.filter(it=>!seen.has(it.id))].sort(byEpisode);
        render({...d,next:extra.length?page.next:null,groups:d.groups.map(x=>x===group?{...group,items}:x)},settled);
      }catch(err){
        if(csrf!==session)return;
        note.textContent=err.message||"Could not load more episodes. Retry.";more.disabled=false;
      }
    });
    wrap.append(more,note);return wrap;
  }
  function render(d,settled=false){
    const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
    try{
    out.replaceChildren();let n=0;
    for(const g of d.groups||[]){
      if(g.type==="episodes"){n+=renderEpisodes(g,out);if(d.next)out.append(moreEpisodes(d,g,settled));continue}
      if(g.type==="shows"&&(d.groups||[]).some(x=>x.type==="episodes"))continue; // its episodes are listed below
      if(g.type==="songs"&&g.album){n+=renderAlbum(g,out);continue}
      if(g.type==="albums"&&(d.groups||[]).some(x=>x.type==="songs"&&x.album))continue; // its songs are listed below
      const h=document.createElement("h3");h.textContent=LABELS[g.type]||g.type;
      const ul=document.createElement("ul");ul.setAttribute("aria-label",h.textContent);ul.className="find-list";
      for(const it of g.items||[]){
        if(availableOnly&&g.type!=="artists"&&g.type!=="albums"&&g.type!=="shows"&&!(it.copies||[]).some(c=>c.online))continue;
        const row=item(it,g.type);row.dataset.findAnchor="library:"+g.type+":"+String(it.id??it.name??it.title??"");ul.append(row);n++}
      if(ul.children.length)out.append(h,ul);
    }
    renderedCount=n;renderedPending=(d.pending_origins||[]).length;
    renderMeshStatus(d,n,settled);
    globalThis.scFindSections?.();
    }finally{restore()}
  }
  let renderedCount=0,renderedPending=0;
  function renderMeshStatus(d,n,settled=false){
    const pending=(d.pending_origins||[]).length;
    if(!n&&typeof kind==="string"&&(kind==="book"||kind==="audiobook")){
      const name=kind==="book"?"books":"audiobooks";
      status.textContent="Shared libraries do not list "+name+". "+(input.value.trim()?"Any titles SmartFind found online are listed below.":"Type a title or an author, then select SmartFind to look it up online.");
      return;
    }
    const incomplete=settled&&Boolean(d.partial||pending);
    if(incomplete){
      const count=Array.isArray(d.unavailable_origins)?d.unavailable_origins.length:pending;
      const prefix=n?n+(n===1?" result. ":" results. "):"No matches from checked libraries. ";
      status.textContent=prefix+"Incomplete search: "+(count?count+(count===1?" computer":" computers")+" could not be checked. ":"some libraries could not be checked. ")+"Try again.";
      return;
    }
    status.textContent=n?n+(n===1?" result":" results")+(pending?" - still checking "+pending+(pending===1?" computer":" computers"):""):
      (pending?"Still checking "+pending+(pending===1?" computer":" computers")+"…":availableOnly?"No currently available matches. Turn off Available now to see offline media.":input.value.trim()?globalThis.scFindNotInLibrary?.()||"No shared library matches "+JSON.stringify(input.value.trim())+".":"No shared media matches this filter.");
  }
  // A status line that wraps moves every row below it, just as new rows do (#9452).
  function say(paint){const restore=globalThis.scCaptureFindViewport?.()||(()=>{});try{paint()}finally{restore()}}
  function stop(){searchGeneration++;if(source){source.close();source=null}if(controller){controller.abort();controller=null}}
  async function run(){
    clearTimeout(timer);stop();libraryInterrupted=null;const typed=input.value.trim();
    const generation=searchGeneration,session=csrf;
    const current=()=>generation===searchGeneration&&csrf===session;
    const interrupted=()=>{libraryInterrupted={session,typed,kind,availableOnly};};
    if(!session)return;
    librarySession=session;
    if(reset)reset.hidden=!kind&&!availableOnly;
    if(typeof syncClear==="function")syncClear();
    if(empty)empty.hidden=Boolean(typed||kind);
    if(!typed&&!kind){out.replaceChildren();globalThis.scFindSections?.();status.textContent=availableOnly?"Choose a media type or enter a search term to filter available media.":"";return}
    const q=(typed+(kind?" kind:"+kind:"")).trim();
    const url="/api/search"+(typeof EventSource==="function"?"/stream":"")+"?q="+encodeURIComponent(q);
    renderedCount=0;renderedPending=0;
    say(()=>{out.replaceChildren();status.textContent="Searching shared libraries…";globalThis.scFindSections?.()});  // may start after faster results are being read
    if(typeof EventSource==="function"){
      const stream=new EventSource(url);source=stream;
      const accept=e=>{if(!current()||source!==stream)return;try{render(JSON.parse(e.data))}catch(_){status.textContent="Search update could not be read.";stop()}};
      stream.addEventListener("results",accept);
      stream.addEventListener("more",accept);
      stream.addEventListener("done",e=>{
        if(!current()||source!==stream)return;
        try{
          const d=JSON.parse(e.data);
          say(()=>renderMeshStatus(typeof d.partial==="boolean"?d:{partial:Boolean(renderedPending),pending_origins:Array(renderedPending)},renderedCount,true));
        }catch(_){status.textContent="Search completion could not be read. Try again."}
        stop();
      });
      stream.addEventListener("off",()=>{
        if(!current()||source!==stream)return;
        say(()=>{status.textContent="House search is off on the SmoothCast computer, so shared libraries were not searched."});stop();
      });
      stream.onerror=()=>{if(current()&&source===stream){say(()=>{status.textContent=globalThis.scFindHeld?.()||"Search connection interrupted. Retrying when SmoothCast reconnects."});stop();interrupted()}};
      return;
    }
    const request=new AbortController();controller=request;
    try{const r=await fetch(url,{credentials:"same-origin",signal:request.signal});const d=await r.json();if(!current()||request.signal.aborted)return;if(!r.ok)throw Error(d.error||"Search failed");render(d,true)}
    catch(err){if(current()&&err.name!=="AbortError"){status.textContent=err.message;if(err instanceof TypeError)interrupted()}}
    finally{if(controller===request)controller=null}
  }

  let kind="",availableOnly=false;
  // The same sign-in under a new token (#10860): a search still open, or interrupted, may go on once.
  window.scFindLibraryMoved=(from,to)=>{
    if((source||controller)&&librarySession===from){stop();libraryInterrupted={session:to,typed:input.value.trim(),kind,availableOnly}}
    else if(libraryInterrupted?.session===from)libraryInterrupted={...libraryInterrupted,session:to};
  };
  window.scFindLibraryRecovered=()=>{
    const old=libraryInterrupted;libraryInterrupted=null;
    if(old&&csrf&&old.session===csrf&&old.typed===input.value.trim()&&old.kind===kind&&old.availableOnly===availableOnly&&!stalePage&&!document.hidden&&location.hash==="#findPanel")void run();
  };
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
  function submitFind(){
    input.dispatchEvent(new Event("sc-find-submit"));
    const q=input.value.trim();
    // A pause in typing sends the words the same way (#10772); suggestions ask Wikidata (#8909).
    // Launch both independently; local search and either provider may stall.
    if(csrf&&q.length>=3&&!/[\w-]+:(?=\S)/.test(q))
      input.dispatchEvent(new Event("sc-find-external"));
    run();
  }
  if(form)form.addEventListener("submit",event=>{event.preventDefault();submitFind()});
  function resetFilters(){kind="";availableOnly=false;for(const chip of document.querySelectorAll("#findChips button"))chip.setAttribute("aria-pressed","false");announceKind()}
  if(reset)reset.addEventListener("click",()=>{resetFilters();run()});
  if(clear)clear.addEventListener("click",()=>{resetFilters();input.value="";input.dispatchEvent(new Event("input"));run();input.focus()});
  // The clear control lives inside the search field and shows only when there is something to clear (#10131).
  function syncClear(){const control=$("findClear");if(control)control.hidden=!(input.value||kind||availableOnly)}
  const info=$("findInfo"),hint=$("findInfoPop");
  const setInfo=open=>{if(!info||!hint)return;hint.hidden=!open;info.setAttribute("aria-expanded",String(open))};
  if(info&&hint){
    info.addEventListener("click",()=>setInfo(hint.hidden));
    document.addEventListener("click",event=>{if(!hint.hidden&&!hint.contains(event.target)&&!info.contains(event.target))setInfo(false)});
    document.addEventListener("keydown",event=>{if(event.key==="Escape"&&!hint.hidden){setInfo(false);info.focus()}});
  }
  // Escape clears the query and filters, after an open suggestion list or the info popover has taken it.
  input.addEventListener("keydown",event=>{
    if(event.key!=="Escape"||event.defaultPrevented||input.getAttribute("aria-expanded")==="true")return;
    if(hint&&!hint.hidden)return;
    if(clear&&(input.value||kind||availableOnly)){event.preventDefault();clear.click()}
  });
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
        const b=document.createElement("button");b.type="button";b.className="tiny";b.textContent="Browse";b.setAttribute("aria-label","Browse "+f.label+" on "+o.name);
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
        const b=document.createElement("button");b.type="button";b.className="tiny secondary";b.textContent="Open";b.setAttribute("aria-label","Open folder "+dir.name);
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
  window.addEventListener("sc-rejoined",()=>{if(lib.open&&!libLoaded)showAll()});
  lib.addEventListener("toggle",()=>{if(lib.open&&!libLoaded)showAll()});
  input.addEventListener("input",()=>{clearTimeout(timer);stop();libraryInterrupted=null;out.replaceChildren();if(empty)empty.hidden=Boolean(input.value.trim()||kind);status.textContent="";syncClear();timer=setTimeout(run,120)});
  // Recently added: shown with the empty Find page, loaded the first time that page is on screen.
  const recentBox=$("findRecent"),recentList=$("findRecentList");
  let recentLoaded=false,recentLoading=false,recentGeneration=0;
  function ago(seconds){
    const days=Math.floor((Date.now()/1000-seconds)/86400);
    return days<=0?"added today":days===1?"added yesterday":"added "+days+" days ago";
  }
  async function loadRecent(){
    if(!recentBox||!recentList||!csrf||recentLoading)return;
    const generation=++recentGeneration,session=csrf;
    recentLoading=true;
    try{
      const d=await getJSON("/api/libraries/recent");
      if(generation!==recentGeneration||csrf!==session)return;
      recentLoaded=true;
      const rows=(d.items||[]).filter(it=>it&&typeof it.id==="string");
      recentList.replaceChildren(...rows.map(it=>{
        const label=it.show?it.show+" · "+(Number.isInteger(it.season)?"S"+String(it.season).padStart(2,"0"):"")+episodeTitle(it):it.title;
        const row=item({...it,title:label},"recent");
        row.dataset.findAnchor="library:recent:"+it.id;
        const when=document.createElement("div");when.className="muted";when.textContent=Number.isFinite(it.added)?ago(it.added):"";
        row.querySelector(".find-availability")?.before(when);
        return row;
      }));
      recentBox.hidden=!rows.length;
    }catch(err){if(generation===recentGeneration){recentLoaded=false;recentBox.hidden=true}}
    finally{recentLoading=false}
  }
  if(recentBox&&empty&&"IntersectionObserver" in window)
    new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)&&!recentLoaded)void loadRecent()}).observe($("findPanel")||empty);
  window.addEventListener("sc-rejoined",()=>{recentLoaded=false;if(empty&&empty.getClientRects().length)void loadRecent()});
  window.addEventListener("hashchange",()=>{if(location.hash==="#findPanel"&&!recentLoaded)void loadRecent()});
})();
(()=>{
  const input=$("findInput"),search=$("youtubeSearch"),panel=$("youtubeResultsPanel"),
    status=$("youtubeSearchStatus"),out=$("youtubeResults");
  if(!input||!search||!panel||!status||!out)return;
  let generation=0,pending=null,paging=null;
  const moreButton=$("youtubeMore");
  if(moreButton)moreButton.addEventListener("click",more);
  // Thumbnails load one at a time, inside the artwork fetch slots and read throttle.
  const thumbs=[];let thumbBusy=false;
  function nextThumb(){
    while(thumbs.length&&thumbs[0][2]!==generation)thumbs.shift();  // a replaced search's pictures
    if(thumbBusy||!thumbs.length)return;
    const [image,source]=thumbs.shift();thumbBusy=true;
    const done=()=>{thumbBusy=false;nextThumb()};
    image.addEventListener("load",done,{once:true});
    image.addEventListener("error",()=>{image.removeAttribute("src");done()},{once:true});
    image.src=source;
  }
  // The More control is shown only for a painted search that may have a further page.
  function showMore(label,busy){
    if(!moreButton)return;
    moreButton.hidden=!label;moreButton.disabled=!!busy;
    moreButton.textContent=label||"More YouTube results";
  }
  // The end of the list is said under the last row too: the status line is far above by then.
  function showEnd(text){const note=$("youtubeEnd");if(note){note.textContent=text||"";note.hidden=!text}}
  // The status sits above the rows: when its words wrap differently, hold the row being read (#9452).
  function say(text){const restore=globalThis.scCaptureFindViewport?.()||(()=>{});try{status.textContent=text;quiet()}finally{restore()}}
  // A plain count is already in the line under the search; a screen reader still gets it here.
  function quiet(){status.classList?.toggle("sr-only",/^\d+ YouTube results?\. (?:Choose a video|No further)/.test(status.textContent))}
  function invalidate(event){
    if(globalThis.scFindKeep?.("youtube",event))return;  // the same words
    globalThis.scFindSource?.("youtube","idle");
    generation++;pending=null;paging=null;showMore("");showEnd("");panel.hidden=true;out.replaceChildren();
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("sc-find-submit",invalidate);
  function request(repeat){
    // An excluded source receives no request (#10133).
    if(typeof findSourceOff==="function"&&findSourceOff("youtube"))return;
    if(globalThis.scFindKeep?.("youtube",repeat)){globalThis.scFindStarted?.("youtube",input.value.trim());return}
    const q=input.value.trim(),session=csrf;
    if(!session)return;
    panel.hidden=false;out.replaceChildren();showMore("");showEnd("");
    const current=++generation;
    pending=null;
    if(!q){status.textContent="Type something to search on YouTube.";input.focus();return}
    if(!(linkCapabilities.youtube_search??linkCapabilities.youtube)){
      status.textContent="YouTube search is off: see the note under the YouTube button.";
      return;
    }
    pending={q,session,current,offset:0,seen:new Set(),repeat:repeat===true};
    if(!pending.repeat)globalThis.scFindStarted?.("youtube",q);
    globalThis.scFindSource?.("youtube","searching");
    status.textContent=youtubeSearchBusy?"Waiting for the previous YouTube search…":"Searching YouTube…";quiet();
    void drain();
  }
  // Further pages keep the generation, so rows already shown stay usable.
  function more(){
    if(youtubeSearchBusy||!paging||paging.current!==generation||csrf!==paging.session)return;
    pending=paging;pending.repeat=false;pending.keep=document.activeElement===moreButton;globalThis.scFindStarted?.("youtube",pending.q);showMore("Loading more…",true);void drain();
  }
  async function drain(){
    if(youtubeSearchBusy||!pending)return;
    const page=pending,{q,session,current,offset,seen}=page;pending=null;
    youtubeSearchBusy=true;updateLinkControls();
    say(offset?"Loading more YouTube results…":"Searching YouTube…");
    if(!offset){paging=null;showMore("");showEnd("")}
    const signal=globalThis.scFindSignal?.("youtube");
    try{
      const response=await post("/api/search/youtube",offset?{q,offset}:{q},page.repeat,signal);
      if(current!==generation||csrf!==session)return;
      const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
      try{
      const results=Array.isArray(response.results)?response.results.slice(0,10):[];
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^[A-Za-z0-9_-]{11}$/.test(result.id)||seen.has(result.id))continue;
        seen.add(result.id);
        const row=document.createElement("li");row.className="queue-item";
        row.dataset.findAnchor="youtube:"+result.id;
        const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
        info.className="yt-info";

        title.textContent=result.title||"YouTube video";meta.className="muted";
        const channel=document.createElement("span"),length=document.createElement("span");
        const lasts=Number.isFinite(result.duration)&&result.duration>0?clock(result.duration):"";
        channel.className="yt-channel";channel.textContent=result.channel||"";
        length.className="yt-len";length.textContent=lasts&&result.channel?" · "+lasts:lasts;
        meta.append(channel,length);
        info.append(title,meta);
        const actions=document.createElement("div");actions.className="queue-actions";
        const add=document.createElement("button");add.className="tiny";add.type="button";add.textContent="Add to queue";
        add.setAttribute("aria-label","Add "+title.textContent+" to Up Next");
        const freshId=()=>"yt-"+Date.now()+"-"+Math.random().toString(36).slice(2);
        let request_id=freshId();
        add.addEventListener("click",async()=>{
          if(add.disabled||current!==generation||csrf!==session)return;
          // Cached readiness is advisory; the authenticated server admits or rejects the request.
          add.disabled=true;add.textContent="Submitting…";
          // A deliberate second add needs a new id; a retry after failure keeps the first one.
          if(add.dataset.again){delete add.dataset.again;request_id=freshId()}
          try{
            const native=typeof linkCapabilities!=="undefined"&&linkCapabilities.youtube_playback===true;
            const receipt=await post(native?"/api/link-jobs/playback":"/api/link-jobs",{url:"https://www.youtube.com/watch?v="+result.id,request_id,
              ...(native?{title:title.textContent.slice(0,120)}:{})});
            add.textContent=native?"Queued":"Download requested";add.dataset.added="Add to queue";
            if(current===generation&&csrf===session)say(receipt.message||"Download accepted; follow its progress in Queue.");
            void refresh();
          }catch(err){
            if(current===generation&&csrf===session)say(err.message);
            add.disabled=false;add.textContent="Retry add to Up Next";
          }
        });
        actions.append(add);row.append(info,actions);out.append(row);
        if(typeof result.thumb==="string"&&result.thumb.startsWith("/api/external/artwork?token=")){
          const thumb=document.createElement("img");thumb.className="yt-thumb";thumb.alt="";thumb.width=96;thumb.height=54;
          row.prepend(thumb);thumbs.push([thumb,result.thumb,current]);
        }
      }
      nextThumb();
      const total=seen.size,added=total-(page.total||0),count=total+" YouTube "+(total===1?"result":"results");
      page.total=total;page.offset=offset+10;paging=null;
      globalThis.scFindSource?.("youtube","done",total);
      // Every row in this batch can be a live or upcoming stream while later ones are not.
      const further=response.more===true&&page.offset<=590;
      if(further&&!added){paging=page;status.textContent=(total?count+". ":"")+"Nothing new to add in this batch (live and upcoming streams are left out).";showMore("More YouTube results")}
      else if(!total){status.textContent="No YouTube videos found.";showMore("")}
      else if(!further){
        const end=page.offset>590?"That is the most SmoothCast fetches for one search; refine the words to see others.":"No further results from YouTube.";
        status.textContent=count+". "+end;showMore("");showEnd("End of results.")}
      else{paging=page;status.textContent=count+". Choose a video to add to Up Next.";showMore("More YouTube results")}
      quiet();
      // The button was off while it worked, which drops the keyboard focus: give it back, or go to the first new row.
      if(page.keep){page.keep=false;if(document.activeElement===document.body||document.activeElement===moreButton)(moreButton?.hidden?out.children[total-added]?.querySelector("button"):moreButton)?.focus({preventScroll:true})}
      }finally{restore()}
    }catch(err){if(current===generation&&csrf===session){
      if(err?.status===429)say("Waiting for another search to finish…");
      if(await globalThis.scFindTurn?.(err,page,()=>current===generation&&csrf===session)){pending=page;return}
      if(current!==generation||csrf!==session)return;
      if(!offset)globalThis.scFindSource?.("youtube","failed");
      const held=globalThis.scFindHeld?.();if(held){say(held);void globalThis.scFindThrough?.();return}
      say((err.message||"YouTube search unavailable.")+(offset?" Results already shown are kept.":""));
      if(offset)showMore("Retry more YouTube results");
    }}
    finally{
      youtubeSearchBusy=false;updateLinkControls();
      if(pending)void drain();else globalThis.scFindSettled?.("youtube");
    }
  }
  search.addEventListener("click",()=>request());
  input.addEventListener("sc-find-external",request);
  input.addEventListener("sc-find-resume-youtube",()=>request(true));
  input.addEventListener("sc-find-source-off",event=>{if(event.detail==="youtube")invalidate()});
})();
(()=>{
  const input=$("findInput"),button=$("magnetSearch"),panel=$("magnetResultsPanel"),
    status=$("magnetSearchStatus"),out=$("magnetResults");
  if(!input||!button||!panel||!status||!out)return;
  let generation=0,busy=false,pending=null,activeMagnetController=null,progressBox=null,rejoinedFor="",corrected=null;
  const progressRows=new Map();
  const magnetResultLimit=50; // Match the server policy maximum; retained rows share this cap.
  // #2070: rows keyed by validated infohash, so a repeat search for the shown query
  // updates seed counts in place (focus, collapse and filter survive) instead of re-rendering.
  const rows=new Map(),groupItems=new Map();let shownQuery="",shownSession="",searchNote="";
  const seasonItems=new Map(),seasonOpen={};  // #8070 season sections; declared with the other row maps
  let kindOverride="",kindSession="",kindBox=null,kindChip=null,kindMenu=null;
  let workBox=null,worksHeld=false,magnetIncomplete=false,magnetSetupNeeded=false,magnetCoverageText="";
  function closeKindMenu(refocus){if(!kindMenu||!kindChip)return;kindMenu.hidden=true;kindChip.setAttribute("aria-expanded","false");if(refocus)kindChip.focus()}
  function syncKindSession(session){if(kindSession!==session){kindSession=session;kindOverride="";if(kindBox)kindBox.hidden=true;closeKindMenu(false)}}
  function forget(){rows.clear();groupItems.clear();seasonItems.clear();shownQuery="";shownSession="";staleNote="";searchNote="";magnetIncomplete=false;magnetSetupNeeded=false;addonHint("");magnetCoverageText="";out.replaceChildren();worksHeld=false;if(workBox){workBox._workSignature=null;workBox.replaceChildren();workBox.hidden=true;homeWorks()}if(kindBox)kindBox.hidden=true;closeKindMenu(false);clearOnlineOffers();globalThis.scFindClear?.()}
  function invalidate(event){
    if(globalThis.scFindKeep?.("magnet",event))return;  // the same words
    globalThis.scFindSource?.("magnet","idle");
    syncKindSession(csrf);
    generation++;pending=null;searchNote="";
    activeMagnetController?.abort();activeMagnetController=null;
    if(progressBox){progressBox.hidden=true;progressBox.replaceChildren();progressRows.clear()}
    // Re-submitting the shown query is a refresh, not a new result set.
    // Keep its controls (including acquisition request IDs) until fresh
    // results arrive. Never reuse results across a session change.
    if(event?.type==="sc-find-submit"&&csrf&&csrf===shownSession&&input.value.trim()===shownQuery)return;
    panel.hidden=true;forget();
  }
  function request(repeat){
    // An excluded source receives no request (#10133).
    if(typeof findSourceOff==="function"&&findSourceOff("magnet"))return;
    if(globalThis.scFindKeep?.("magnet",repeat)){globalThis.scFindStarted?.("magnet",input.value.trim());return}
    const q=input.value.trim(),session=csrf;
    syncKindSession(session);
    if(!session){invalidate();return}
    const current=++generation;
    pending=null;searchNote="";
    if(q!==shownQuery||session!==shownSession)forget();
    if(q.length<3){panel.hidden=false;status.textContent="Enter at least three characters.";paintMagnetSummary(status.textContent);input.focus();return}
    pending={q,session,generation:current,kind:kindOverride};
    pending.repeat=repeat===true;
    if(!pending.repeat)globalThis.scFindStarted?.("magnet",q);
    globalThis.scFindSource?.("magnet","searching");
    magnetSetupNeeded=false;addonHint("");magnetCoverageText="";
    if(progressBox){progressBox.hidden=true;progressBox.replaceChildren();progressRows.clear()}
    panel.hidden=false;
    searchNote=busy?"Waiting for the previous search…":"Searching SmoothCast’s known sources…";
    applyKind();
    void drain();
  }
  const groupOpen={};
  let kindFilter="",lastStatus="",staleNote="",pickBar=null,pickSeq=0;
  // #8622: multiselect over the shown rows; the bar drives each row's own Add to queue button.
  const pickedRows=()=>[...(globalThis.scFindAll?.(".find-pick:checked")??out.querySelectorAll(".find-pick:checked"))].filter(c=>!c.closest(".find-group")?.hidden);
  // Select all means the rows on screen: nobody asks for a download still behind Show more.
  const onScreen=list=>[...list.querySelectorAll(".find-pick")].filter(c=>!c.closest?.(".find-later"));
  function syncPicks(){
    for(const g of groupItems.values()){
      const all=onScreen(g.list),on=all.filter(c=>c.checked).length;
      g.all.checked=Boolean(all.length)&&on===all.length;g.all.indeterminate=on>0&&on<all.length;
    }
    const n=pickedRows().length;
    if(!pickBar){
      if(!n||typeof out.after!=="function")return;
      const bar=document.createElement("div"),text=document.createElement("span"),add=document.createElement("button"),clear=document.createElement("button");
      bar.className="find-bar";bar.setAttribute("role","region");bar.setAttribute("aria-label","Selected results");
      text.setAttribute("role","status");text.setAttribute("aria-live","polite");
      add.type="button";add.className="tiny";add.textContent="Add to queue";
      clear.type="button";clear.className="tiny secondary";clear.textContent="Clear selection";
      const cast=document.createElement("button");cast.type="button";cast.className="tiny secondary";cast.textContent="Cast now";
      cast.addEventListener("click",async()=>{
        // Ticked order first; rows ticked by a group checkbox keep their shown order.
        const picks=pickedRows().sort((a,b)=>(Number(a.dataset.picked)||Infinity)-(Number(b.dataset.picked)||Infinity)||0);
        const items=picks.map(c=>c.closest("li")?.castNow).filter(Boolean);
        for(const c of picks)c.checked=false;
        syncPicks();
        await castRows(items);
      });
      add.addEventListener("click",()=>{
        for(const c of pickedRows()){const b=c.closest("li")?.querySelector(".queue-actions button");if(b&&!b.disabled)b.click();c.checked=false}
        syncPicks();
      });
      clear.addEventListener("click",()=>{for(const c of pickedRows())c.checked=false;syncPicks()});
      bar.append(text,add,cast,clear);(globalThis.scFindBarHome?.()||out).after(bar);pickBar={bar,text,add,cast};
    }
    pickBar.bar.hidden=!n;pickBar.text.textContent=n+" selected:"+(globalThis.scFindShort?.()?" (rows on screen only)":"");
    pickBar.cast.disabled=linkCapabilities.magnet===false;
    pickBar.add.disabled=pickBar.cast.disabled&&!linkWaitsForWorker("magnet");
  }
  // No stream addon is a setup step, not a failed search: the host gets the way there.
  function needsStreamAddon(message){return String(message||"").startsWith("No addon that lists torrents is installed")}
  function magnetSummary(count,total,incomplete,setupNeeded,filmsOff){
    if(!count&&!total&&setupNeeded)return (filmsOff?"Open films switched off":"No reviewed built-in match")+" · No enabled torrent-listing addon";
    return (count?count+" magnet "+(count===1?"result":"results"):total?"No magnets match this filter":"No magnets found")+(incomplete?" · Search incomplete":"");
  }
  function magnetCoverageNote(coverage,report){
    if(!coverage||typeof coverage!=="object")return "";
    const labels={searched:"checked",partial:"partial",incomplete:"incomplete",cached:"cached",
      not_configured:"not configured",not_applicable:"no matching title",not_searched:"not checked",switched_off:"switched off",
      no_title_lookup:"none enabled can look up this title",no_torrent_lookup:"none enabled lists torrents for this kind of title",no_torrents:"answered, no torrents listed",resting:"resting after a fault, not asked"};
    const count=n=>Number.isSafeInteger(n)&&n>0?n:0,enabled=count(report?.enabled);
    const some=["partial","incomplete"].includes(coverage.indexers)&&enabled?count(report.answered)+" of "+enabled+" answered"+
      (count(report.failed)?", "+count(report.failed)+" failed":"")+(count(report.resting)?", "+count(report.resting)+" resting":""):"";
    return [["webtorrent","Open films"],["addons","Addons"],["indexers","Indexers"]]
      .filter(([id])=>typeof coverage[id]==="string"&&Object.prototype.hasOwnProperty.call(labels,coverage[id]))
      .map(([id,label])=>label+": "+(id==="indexers"&&some||labels[coverage[id]])).join(" · ");
  }
  // #10463: what this search really asked the addons, and what to do next. Only a host reply carries the counts.
  function addonAttemptsNote(attempts,state){
    const names=["addons","title_lookups","title_answers","torrent_lookups","torrent_answers"];
    if(!attempts||typeof attempts!=="object"||!names.every(name=>Number.isSafeInteger(attempts[name])&&attempts[name]>=0))return "";
    const [on,titles,named,lists,listed]=names.map(name=>attempts[name]);
    const next={no_title_lookup:"Add or switch on an addon that names titles, in Settings under Addons.",
      not_applicable:"Check the spelling. Your addons may not cover this kind of title.",
      no_torrent_lookup:"Add an addon that lists torrents for this kind of title, in Settings under Addons.",
      no_torrents:"Your addons answered, but list no torrents for this title.",
      partial:"Try again shortly. Test in Settings checks an addon's manifest only, not its searches.",
      incomplete:"Try again shortly. Test in Settings checks an addon's manifest only, not its searches."};
    return on+(on===1?" addon":" addons")+" on · Title lookups answered: "+named+" of "+titles+" · Torrent lists answered: "+listed+" of "+lists+
      (Object.prototype.hasOwnProperty.call(next,state)?". "+next[state]:"");
  }
  function addonHint(message,attempts=""){
    let line=$("magnetAddonAttempts");
    if(!line&&attempts){line=document.createElement("p");line.id="magnetAddonAttempts";line.className="field-hint";$("magnetLiveSummary")?.after(line)}
    if(line){line.textContent=attempts;line.hidden=!attempts}
    let link=$("magnetAddonHint");
    const show=typeof lastRoom!=="undefined"&&lastRoom?.can_rename===true&&needsStreamAddon(message);
    if(!link&&show){link=document.createElement("a");link.id="magnetAddonHint";link.href="#addonSection";link.textContent="Open Addons settings";$("magnetLiveSummary")?.after(link)}
    if(link)link.hidden=!show;
  }
  // A show's seasons and episodes, from the catalogue addon that named it (#9462).
  let episodeBox=null,episodeGuide=null;
  function paintEpisodes(guide){
    episodeGuide=guide&&typeof guide.title==="string"&&Array.isArray(guide.seasons)&&guide.seasons.length?guide:null;
    if(!episodeGuide){if(episodeBox)episodeBox.box.hidden=true;return}
    const option=(value,text)=>{const o=document.createElement("option");o.value=String(value);o.textContent=text;return o};
    if(!episodeBox){
      const field=(text,id)=>{const label=document.createElement("label"),select=document.createElement("select");select.id=id;label.append(text+" ",select);return [label,select]};
      const box=document.createElement("div"),go=document.createElement("button"),name=document.createElement("strong");
      const [seasonLabel,season]=field("Season","magnetSeason"),[episodeLabel,episode]=field("Episode","magnetEpisode");
      box.id="magnetEpisodes";box.setAttribute("role","group");box.setAttribute("aria-label","Choose an episode");
      go.type="button";go.id="magnetEpisodeFind";go.dataset.entryAction="true";go.textContent="Find episode";
      const fill=wanted=>{
        const rows=episodeGuide?.seasons.find(s=>String(s.season)===season.value)?.episodes||[];
        episode.replaceChildren(...rows.map(([n,title])=>option(n,title?n+". "+title:String(n))));
        if(rows.some(([n])=>n===wanted))episode.value=String(wanted);
      };
      season.addEventListener("change",()=>fill(1));
      go.addEventListener("click",()=>{
        if(!episodeGuide||!season.value||!episode.value)return;
        const two=n=>String(n).padStart(2,"0");
        input.value=episodeGuide.title+" S"+two(season.value)+"E"+two(episode.value);request();
      });
      box.append(name,seasonLabel,episodeLabel,go);$("magnetLiveSummary")?.after(box);episodeBox={box,name,season,fill};
    }
    episodeBox.name.textContent=episodeGuide.title;
    episodeBox.season.replaceChildren(...episodeGuide.seasons.map(s=>option(s.season,s.season?String(s.season):"Specials")));
    if(episodeGuide.seasons.some(s=>s.season===guide.season))episodeBox.season.value=String(guide.season);
    episodeBox.fill(guide.episode);episodeBox.box.hidden=false;
  }
  // Addons list torrents by episode, so a show searched by name alone is asked for its first one (#10604).
  function episodeNote(on){
    let line=$("magnetEpisodeNote");
    if(!line&&on){line=document.createElement("p");line.id="magnetEpisodeNote";line.className="field-hint";$("magnetLiveSummary")?.after(line)}
    if(!line)return;
    line.textContent="You named no episode, so your addons were asked for season 1, episode 1 only. "+(episodeGuide?"Pick another with Season and Episode.":"Add one to the search, for example S02E03.");
    line.hidden=!on;
  }
  function paintMagnetSummary(text){const line=$("magnetLiveSummary");if(line){line.textContent=text;line.title=status.textContent||"";line.classList?.toggle("sr-only",/^\d+ magnet results?$/.test(text))}}  // the line above says the count
  function visibleProgressCount(){
    let shown=0;
    if(!progressBox||progressBox.hidden)return shown;
    for(const row of progressRows.values()){
      row.hidden=Boolean(kindFilter)&&row.dataset.kind!==kindFilter;
      if(!row.hidden)shown++;
    }
    return shown;
  }
  function applyKind(){
    applyWorkKind();
    let shown=0;
    for(const group of (globalThis.scFindAll?.(".find-group")??out.querySelectorAll(".find-group"))){
      group.hidden=Boolean(kindFilter)&&group.dataset.kind!==kindFilter;
      if(!group.hidden)shown+=group.querySelectorAll(".queue-item").length;
    }
    const total=(globalThis.scFindAll?.(".queue-item")??out.querySelectorAll(".queue-item")).length,partial=visibleProgressCount();
    globalThis.scFindSections?.();
    const provisional=progressBox&&!progressBox.hidden?progressRows.size:0;
    if(searchNote){
      const previous=total?" Showing "+shown+" of "+total+" previous "+(total===1?"result.":"results."):"";
      const note=partial?partial+(partial===1?" result":" results")+" found; checking remaining sources…":
        provisional?"No incoming magnets match this filter; checking remaining sources…":searchNote;
      status.textContent=note+previous+(staleNote?" "+staleNote:"");
      paintMagnetSummary(note+previous);
      return;
    }
    if(total&&kindFilter)status.textContent=(shown?shown+" of "+total+" open torrents match this filter.":"No open torrents match this filter. Clear it to see all "+total+".")+(staleNote?" "+staleNote:"");
    else if(total&&lastStatus)status.textContent=lastStatus+(staleNote?" "+staleNote:"");
    const count=shown+partial;
    const summary=magnetSummary(count,total+provisional,magnetIncomplete,magnetSetupNeeded,magnetCoverageText.includes("Open films: switched off"));
    paintMagnetSummary(summary+((!count||magnetIncomplete)&&!magnetSetupNeeded&&magnetCoverageText?" · "+magnetCoverageText:""));
    return {count,total:total+provisional};
  }
  input.addEventListener("sc-find-kind",event=>{kindFilter=typeof event.detail==="string"?event.detail:"";applyKind();syncPicks()});
  // #8747: age measurements on the host clock, then use a local monotonic deadline.
  const SEED_FRESH_MS=__SC_SEED_FRESH_SECONDS__*1000,seedSeen=new Map();
  let seedTimer=0,seedTimerAt=Infinity;
  function scheduleSeedExpiry(now,until){
    if(until>=seedTimerAt)return;
    if(seedTimer)clearTimeout(seedTimer);
    seedTimerAt=until;seedTimer=setTimeout(expireSeeds,Math.max(0,until-now));
  }
  const seedRank=result=>{
    if(!(Number.isSafeInteger(result.seeders)&&result.seeders>=0&&result.seed_provenance==="observed"&&
      Number.isFinite(result.seeders_observed_at)&&result.seeders_observed_at>0&&Number.isFinite(result.seed_clock)))return -1;
    const age=(result.seed_clock-result.seeders_observed_at)*1000;
    if(age<0||age>=SEED_FRESH_MS)return -1;
    const now=performance.now(),until=now+SEED_FRESH_MS-age;
    let seen=seedSeen.get(result.id);
    if(!seen||seen.at!==result.seeders_observed_at){
      seen={at:result.seeders_observed_at,until};
      seedSeen.delete(result.id);seedSeen.set(result.id,seen);
      if(seedSeen.size>500)seedSeen.delete(seedSeen.keys().next().value);
    }else seen.until=Math.min(seen.until,until);
    if(now>=seen.until)return -1;
    scheduleSeedExpiry(now,seen.until);
    return result.seeders;
  };
  function seedText(result){
    const count=seedRank(result);
    if(count>=0)return count+" seeds (tracker-reported)";
    // An addon's or indexer's own figure is not a measurement: shown apart and never ranked as one.
    return Number.isSafeInteger(result.reported_seeders)&&result.reported_seeders>=0?result.reported_seeders.toLocaleString()+" seeds (reported by "+(result.indexer===true?"indexer)":"addon)"):"Seeds not measured";
  }
  function expireSeeds(){
    seedTimer=0;seedTimerAt=Infinity;
    const now=performance.now(),due=new Set([...seedSeen].filter(([,seen])=>!seen.stripped&&seen.until<=now).map(([id])=>id));
    // Only the last match is the seed segment; a title or creator may look like one.
    const strip=text=>text.replace(/\d+ seeds \(tracker-reported\)(?![^]*seeds \(tracker-reported\))/,"Seeds not measured");
    for(const [id,entry] of rows)if(due.has(id)){entry.meta.textContent=strip(entry.meta.textContent);entry.freshMeta=strip(entry.freshMeta)}
    for(const [id,row] of progressRows)if(due.has(id))row._meta.textContent=strip(row._meta.textContent);
    for(const id of due)seedSeen.get(id).stripped=true;
    const next=Math.min(...[...seedSeen.values()].map(seen=>seen.until).filter(until=>until>now));
    if(Number.isFinite(next))scheduleSeedExpiry(now,next);
  }
  function metaText(result){
    return [result.title_match_rank===2?"Exact title text":result.title_match_rank===1?"Possible title match":result.title_match_rank===0?"Related result · title differs":"",result.discovery_only===true||result.kind==="book"?"Discovery only; book downloads are not supported yet":"",result.source||"",result.format||"",seedText(result),Number.isFinite(result.size)?(result.size/1048576).toFixed(0)+" MiB":""].filter(Boolean).join(" · ");
  }
  // A row stays live while it is still the shown row for this hash and session, so its
  // buttons keep working across in-place count updates and die when the query changes.
  let casting=false;
  // #8641: one TV confirmation, then one request at a time so the download order is the pick order.
  async function castRows(items){
    const session=csrf;
    if(!items.length||casting)return;
    casting=true;  // a second press while the TV is being confirmed must not ask or send again (#7349)
    try{
      const target=await confirmDeviceTarget(session);
      if(!target){status.textContent="Cast now not requested.";return}
      const batch="cast-"+Date.now()+"-"+Math.random().toString(36).slice(2);
      for(const [rank,send] of items.entries()){
        if(csrf!==session)return;
        await send({target,batch,rank});
      }
    }catch(err){status.textContent=err.message}
    finally{casting=false}
  }
  function makeRow(result,session){
    const entry={kind:groupKind(result)},alive=()=>rows.get(result.id)===entry&&csrf===session;
    const row=document.createElement("li");row.className="queue-item";row.dataset.findAnchor="magnet:"+result.id;
    const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
    title.textContent=result.title||"Open media";meta.className="muted";
    meta.textContent=metaText(result);
    info.append(title,meta);
    const discoveryOnly=result.discovery_only===true||result.kind==="book";
    const add=document.createElement("button");add.type="button";add.className="tiny";add.textContent="Add to queue";
    const actions=document.createElement("div");actions.className="queue-actions";if(!discoveryOnly)actions.append(add);
    const copy=document.createElement("button");copy.type="button";copy.className="tiny secondary";copy.textContent="Copy magnet";
    const link=document.createElement("input");link.type="text";link.readOnly=true;link.hidden=true;link.value="magnet:?xt=urn:btih:"+result.id;link.setAttribute("aria-label","Canonical magnet link");
    copy.addEventListener("click",async()=>{
      if(!alive())return;
      const copied=await copyField(link);
      if(!alive())return;
      if(copied){copy.textContent="Copied";status.textContent="Magnet copied.";setTimeout(()=>{copy.textContent="Copy magnet"},2000)}
      else status.textContent="Select and copy the magnet link."
    });
    if(!result.id.startsWith("file-")){actions.append(copy);info.append(link)}   // no magnet is known for a file yet
    const request_id="magnet-"+Date.now()+"-"+Math.random().toString(36).slice(2);
    const cast=document.createElement("button");cast.type="button";cast.className="tiny secondary";cast.textContent="Cast now";
    cast.setAttribute("aria-label","Cast "+(result.title||"Open media")+" when downloaded");if(!discoveryOnly)actions.append(cast);
    const submit=async intent=>{
      if(!alive()||(!intent&&add.disabled))return;
      // Cached readiness is advisory; the authenticated server admits or rejects the request.
      add.disabled=true;cast.disabled=true;add.textContent="Submitting…";
      try{
        // A second request for the same download needs its own id, or it only replays the first receipt.
        const receipt=await post("/api/link-jobs",{...(result.id.startsWith("file-")?{url:result.id}:{url:"magnet:?xt=urn:btih:"+result.id}),
          request_id:intent?"c-"+request_id:request_id,...(intent?{cast_when_ready:intent}:{})});
        if(alive()){
          const waits=linkCapabilities.magnet===false&&linkWaitsForWorker("magnet");
          add.textContent=waits?"Waiting in Up Next":"Download requested";cast.disabled=Boolean(intent)||waits;
          status.textContent=intent&&!intent.rank?"Download requested; takes over the TV when ready.":receipt.message||"Download requested; follow Queue.";
        }
        void refresh();
      }catch(err){if(alive()){status.textContent=err.message;add.disabled=false;cast.disabled=linkCapabilities.magnet===false;add.textContent="Retry download"}}
    };
    add.addEventListener("click",()=>submit(null));
    cast.addEventListener("click",()=>castRows([submit]));
    // #9117: with no qualified download worker Cast now can only fail; Copy still works.
    if(linkCapabilities.magnet===false){
      add.disabled=cast.disabled=true;add.title=cast.title="No download worker is available; copy the magnet instead.";
      // #10581: where the host allows magnets, the server keeps the add as a waiting row.
      if(linkWaitsForWorker("magnet")){add.disabled=false;add.title="Waits in Up Next until the download worker is ready."}
    }
    if(!discoveryOnly)row.castNow=submit;
    const pick=document.createElement("input");pick.type="checkbox";pick.className="find-pick";
    pick.setAttribute("aria-label","Select "+(result.title||"Open media"));pick.addEventListener("change",()=>{pick.dataset.picked=pick.checked?String(++pickSeq):"";syncPicks()});
    row.append(info,actions);if(!discoveryOnly)row.append(pick);entry.row=row;entry.meta=meta;entry.title=title;return entry;
  }
  const groupKind=result=>result.title_match_rank===0?"related":(["book","film","music","show"].includes(result.kind)?result.kind:"other");
  function workSummary(work){
    if(!work||typeof work.title!=="string"||!work.title.trim()||!["book","film","music","show"].includes(work.kind))return "";
    const year=Number.isInteger(work.year)&&work.year>=1800&&work.year<=2199?" ("+work.year+")":"";
    const runtime=Number.isFinite(work.runtime)&&work.runtime>0&&work.runtime<=604800?" · "+Math.round(work.runtime/60)+" min (catalogue estimate)":"";
    return "Identified work: "+work.title+year+" · "+kindNames[work.kind]+runtime+". ";
  }
  // The catalogue rests after the video results, which follow the magnet results (#10131).
  function homeWorks(){
    const videoPanel=$("youtubeResultsPanel"),anchor=videoPanel&&typeof videoPanel.after==="function"?videoPanel:panel;
    if(workBox&&typeof anchor.after==="function")anchor.after(workBox);
  }
  // The recognised film the person typed goes above the video results. It moves
  // once per query, never from under the pointer and never past video rows in use.
  // A compact set of TV and book identities is useful as a whole, not a choice
  // between media kinds. Long lists still start collapsed as before.
  function compactCrossMedia(records){
    if(!Array.isArray(records))return false;
    const count=kind=>records.filter(work=>work?.kind===kind&&work.format!=="audiobook"&&typeof work.title==="string"&&work.title.trim()&&work.title.length<=200).length;
    const shows=count("show"),books=count("book");
    return shows>0&&shows<=3&&books>0&&books<=3;
  }
  function placeWorks(records){
    const videoPanel=$("youtubeResultsPanel"),videos=$("youtubeResults"),query=input.value.trim();
    if(!videoPanel||!videos||!workBox||worksHeld||workBox.nextSibling===videoPanel
      ||!Array.isArray(records)||(!compactCrossMedia(records)&&!records.some(work=>filmTitleHit(work,query))))return;
    worksHeld=panel.matches(":hover")
      ||Boolean(videos.children.length&&(videoPanel.matches(":hover")||videos.contains(document.activeElement)));
    if(!worksHeld)videoPanel.before(workBox);
  }
  // An exact title, or one a typing slip away. A cast-member match is not a title.
  function filmTitleHit(work,query){
    if(!work||work.kind!=="film"||work.matched_person||typeof work.title!=="string")return false;
    const plain=text=>text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu," ").trim().replace(/^the /,"");
    const title=plain(work.title),typed=plain(query);
    return work.match_rank===2||title===typed||(work.match_rank===0&&typingSlip(title,typed));
  }
  // Edit distance with swapped neighbours as one slip: at most one per five letters.
  function typingSlip(a,b){
    const limit=Math.max(1,Math.floor(a.length/5));
    if(a.length<4||Math.abs(a.length-b.length)>limit)return false;
    let before=[],above=Array.from({length:b.length+1},(_,j)=>j);
    for(let i=1;i<=a.length;i++){
      const line=[i];
      for(let j=1;j<=b.length;j++){
        line[j]=Math.min(above[j]+1,line[j-1]+1,above[j-1]+(a[i-1]===b[j-1]?0:1));
        if(i>1&&j>1&&a[i-1]===b[j-2]&&a[i-2]===b[j-1])line[j]=Math.min(line[j],before[j-2]+1);
      }
      before=above;above=line;
    }
    return above[b.length]<=limit;
  }
  // Metadata works are independent of acquisition rows. A work has no
  // queue action until an authorised variant has been bound to its identity.
  function showWorks(works,coverage=null){
    const searched=coverage!==null&&typeof coverage==="object";
    // An audiobook is an edition of its book; it also has a place of its own to filter by (#10604).
    const spoken=[],records=(Array.isArray(works)?works:[]).filter(w=>{
      if(w?.kind!=="book")return true;
      if(w.format==="audiobook")spoken.push({...w,kind:"audiobook"});
      else if(w.audiobook)spoken.push({...w.audiobook,kind:"audiobook",author:w.author,match_rank:w.match_rank,edition_of:w.title});
      return w.format!=="audiobook";
    }).concat(spoken);
    const signature=JSON.stringify([records,coverage]);
    if(workBox&&signature===workBox._workSignature){applyWorkKind();return}
    if(!records.length&&!searched){if(workBox){workBox._workSignature=signature;workBox.replaceChildren();workBox.hidden=true;for(const kind of ["music","book"])globalThis.scFindWorkHome?.(kind)?.replaceChildren()}return}
    if(!workBox){
      if(typeof panel.after!=="function")return;
      workBox=document.createElement("section");workBox.className="find-work-catalogue";
      workBox.setAttribute("aria-label","Recognised media (not magnet results)");
      if(typeof homeWorks==="function")homeWorks();else panel.after(workBox);
    }
    const previous=new Map([...workNodes("details[data-kind]")].map(group=>[group.dataset.kind,{group,open:group.open,hadWorks:group.dataset.hasWorks==="true"}]));
    const previousWorks=new Map([...workNodes("details[data-work-id]")].map(row=>[row.dataset.workId,row.open]));
    const categories=[["film","Movies"],["show","TV"],["music","Music"],["book","Books"],["audiobook","Audiobooks"]];
    // #8908: keep loaded posters across redraws; replies are no-store.
    const posters=new Map([...workNodes("img")].map(img=>[img.getAttribute("src"),img]));
    const sections=[];
    for(const [kind,label] of categories){
      const entries=records.slice(0,100).filter(w=>w&&w.kind===kind&&typeof w.title==="string"&&w.title.trim()&&w.title.length<=200).slice(0,20);
      if(!entries.length&&(!searched||kind==="audiobook"))continue;
      const prior=previous.get(kind),observed=searched?coverage[kind==="audiobook"?"book":kind]:null;
      const linked=entries.map(w=>workLinks(w,records));
      const groupSignature=JSON.stringify([entries,searched,observed,linked]);
      if(prior?.group._workSignature===groupSignature){sections.push(prior.group);continue}
      const group=document.createElement("details"),head=document.createElement("summary"),list=document.createElement("ul");
      group._workSignature=groupSignature;
      group.className="find-work-group";group.dataset.kind=kind;head.dataset.findAnchor="work-group:"+kind;
      group.dataset.hasWorks=String(Boolean(entries.length));
      group.dataset.blank=String(!entries.length&&observed==="searched");  // asked, and nothing to list
      // Long Music and Books lists start closed. A small TV/book result set
      // exposes both interpretations, but never overrides a reader's choice.
      group.open=prior&&prior.hadWorks?prior.open:Boolean(entries.length)&&kind!=="music"&&(!["book","audiobook"].includes(kind)||compactCrossMedia(records));
      const note=observed==="searched"?(entries.length?"":" · no matches"):
        observed==="partial"?" · partial coverage":observed==="unavailable"?" · live lookup unavailable":searched?" · live lookup not checked":"";
      head.className="find-group-head";head.textContent=label+" · recognised works ("+entries.length+")"+note;
      list.className="find-list";list.setAttribute("aria-label",label+" recognised works");
      if(!entries.length){
        const empty=document.createElement("li");empty.className="find-work-empty muted";
        empty.textContent=observed==="searched"?"No matching works from the checked metadata sources.":"No recognised works returned; metadata coverage is incomplete.";
        list.append(empty);
      }
      for(const work of entries){
        const item=document.createElement("li"),title=document.createElement("strong"),meta=document.createElement("div");
        item.className="queue-item";meta.className="muted";
        const year=Number.isInteger(work.year)&&work.year>=1800&&work.year<=2199?" ("+work.year+")":"";
        title.textContent=work.title+year;
        const person=kind==="film"&&typeof work.matched_person==="string"&&work.matched_person.length<=160?work.matched_person.trim():"";
        meta.textContent=[typeof work.artist==="string"?work.artist:typeof work.author==="string"?work.author:"",person?"Cast match":work.match_rank===2?"Exact title":work.match_rank===1?"Title match":"Catalogue match","Catalogue metadata · file availability not established"].filter(Boolean).join(" · ");
        const details=document.createElement("details"),summary=document.createElement("summary");
        details.className="find-work-details";
        // #9109: every card keeps its open state across redraws, with or without a catalogue id.
        const key=typeof work.identity_id==="string"&&work.identity_id.length<=80?work.identity_id:kind+":"+work.title+year;
        details.dataset.workId=key;item.dataset.findAnchor="work:"+kind+":"+key;details.open=previousWorks.get(key)===true;
        const creator=typeof work.artist==="string"?work.artist:typeof work.author==="string"?work.author:"";
        if(creator)title.textContent+=" · "+creator;
        if(person)title.textContent+=" · Featuring "+person;
        if(work.unreleased===true)title.textContent+=" · not released yet";
        // #8908: TMDB poster (same-origin receipt only) and synopsis.
        // #9016: film rows without a poster keep the same height behind a blank tile.
        const tile=()=>{const blank=document.createElement("span");blank.className="find-work-noposter";blank.setAttribute("aria-hidden","true");return blank};
        if(typeof work.poster==="string"&&work.poster.startsWith("/api/external/artwork?token=")){
          let poster=posters.get(work.poster);
          if(!poster){
            poster=document.createElement("img");poster.alt="";poster.width=46;poster.height=69;poster.loading="lazy";
            poster.addEventListener("error",()=>{poster.hidden=true;poster.after(tile())});poster.src=work.poster;
          }
          summary.append(poster.hidden?tile():poster," ");
        }else if(kind==="film")summary.append(tile()," ");
        summary.append(title);details.append(summary,meta);
        const relation=linked[entries.indexOf(work)];
        if(relation){const line=document.createElement("span");line.className="find-work-link muted";line.textContent=relation;title.append(line)}
        if(work.details_source==="TMDB"&&typeof work.description==="string"){
          const synopsis=document.createElement("p");synopsis.textContent=work.description.slice(0,500);details.append(synopsis);
        }
        // Only TMDB-matched films: that marker means a key is saved and title lookups are on.
        if(kind==="film"&&work.details_source==="TMDB")addCardWatch(details,work.title+year);
        const page=workCataloguePage(work);
        if(page){
          const link=document.createElement("a");
          link.className="find-watch-chip";link.href=page;link.target="_blank";link.rel="noopener noreferrer";
          link.textContent=work.identity_id.startsWith("apple:")?"View in Apple catalogue":"View on TVmaze";
          details.append(link);
        }
        item.append(details);list.append(item);
      }
      group.append(head,list);
      if(entries.some(w=>w.details_source==="TMDB")){
        const credit=document.createElement("p");credit.className="muted";
        credit.textContent="Posters and synopses from TMDB. This product uses the TMDB API but is not endorsed or certified by TMDB.";
        group.append(credit);
      }
      sections.push(group);
    }
    const away=new Map();
    for(const group of sections.splice(0)){
      const home=globalThis.scFindWorkHome?.(group.dataset.kind);
      if(home)away.set(home,[...(away.get(home)||[]),group]);else sections.push(group);
    }
    if(sections.length){
      const heading=workBox.children[0]?.tagName==="H3"?workBox.children[0]:document.createElement("h3");heading.textContent="Titles found online";sections.unshift(heading);
    }
    // Leave unchanged categories connected; a coverage update in Books must not
    // detach a film card the reader is using. Keep the fallback for small DOM harnesses.
    const fill=(box,nodes)=>{
      if(typeof box.insertBefore!=="function"){box.replaceChildren(...nodes);return}
      for(let i=0;i<nodes.length;i++)if(box.children[i]!==nodes[i])box.insertBefore(nodes[i],box.children[i]||null);
      while(box.children.length>nodes.length)box.lastElementChild.remove();
    };
    fill(workBox,sections);
    for(const kind of ["music","book"]){const home=globalThis.scFindWorkHome?.(kind);if(home)fill(home,away.get(home)||[])}
    workBox._workSignature=signature;workBox._booksChecked=searched&&coverage.book==="searched";applyWorkKind();
  }
  // The title groups, wherever their section is on the page.
  function workNodes(selector){return [...(workBox?.querySelectorAll(selector)||[]),...(globalThis.scFindWorks?.(selector)||[])]}
  // How a book, its audiobook and its TV series belong together: only what the host found evidence for.
  function workLinks(work,records){
    const name=w=>"“"+w.title+"”",ids=w=>Array.isArray(w.adapted_as)?w.adapted_as:[];
    const listed=rows=>{const names=[...new Set(rows.map(name))];return names.slice(0,3).join(", ")+(names.length>3?" and "+(names.length-3)+" more":"")};
    if(work.kind==="audiobook")return work.edition_of?"Audiobook edition of the book “"+work.edition_of+"”":"";
    if(work.kind==="book"){
      const series=records.filter(w=>w?.kind==="show"&&w.identity_id&&ids(work).includes(w.identity_id));
      return [series.length?"Book of the TV series "+listed(series):"",work.audiobook?"Also an audiobook":""].filter(Boolean).join(" · ");
    }
    if(work.kind!=="show"||!work.identity_id)return "";
    const books=records.filter(w=>w?.kind==="book"&&ids(w).includes(work.identity_id));
    return books.length?"TV series of the "+(new Set(books.map(name)).size===1?"book ":"books ")+listed(books):"";
  }
  function workCataloguePage(work){
    if(!work||typeof work.identity_id!=="string"||typeof work.catalogue_url!=="string"||work.catalogue_url.length>1024)return "";
    if(/[^\x21-\x7e]/.test(work.identity_id)||/[^\x21-\x7e]/.test(work.catalogue_url))return "";
    const match=/^(apple:(?:movie|song|ebook|audiobook)|tvmaze:show):([1-9][0-9]{0,15})$/.exec(work.identity_id);
    if(!match||Number(match[2])>Number.MAX_SAFE_INTEGER)return "";
    const [,kind,id]=match,page=work.catalogue_url;
    if(kind==="tvmaze:show")return new RegExp("^https://www\\.tvmaze\\.com/shows/"+id+"(?:/[A-Za-z0-9_-]+)?/?$").test(page)?page:"";
    const rules={"apple:movie":["itunes\\.apple\\.com","movie"],"apple:song":["(?:music|itunes)\\.apple\\.com","song"],"apple:ebook":["(?:books|itunes)\\.apple\\.com","book"],"apple:audiobook":["(?:books|itunes)\\.apple\\.com","audiobook"]};
    const [host,route]=rules[kind],prefix="^https://"+host+"/[a-z]{2}/";
    const direct=new RegExp(prefix+route+"(?:/[A-Za-z0-9_-]+)?/id"+id+"/?$");
    if(direct.test(page))return page;
    if(kind==="apple:song"&&new RegExp(prefix+"album(?:/[A-Za-z0-9_-]+)?/id[1-9][0-9]{0,15}/?\\?i="+id+"$").test(page))return page;
    return "";
  }
  function applyWorkKind(){
    if(!workBox)return;
    let shown=false,own=false;
    for(const group of workNodes("details[data-kind]")){
      // A kind that was asked for and had nothing is not an empty panel: its section says so in one line.
      const hidden=kindFilter?group.dataset.kind!==kindFilter:group.dataset.blank==="true";
      if(group.hidden!==hidden)group.hidden=hidden;
      shown=shown||!group.hidden;
      own=own||(!group.hidden&&!globalThis.scFindWorkHome?.(group.dataset.kind));
    }
    const books=globalThis.scFindWorkHome?.("audiobook");
    const none=kindFilter==="audiobook"&&!shown&&workNodes("details[data-kind]").length>0;
    let line=workBox._noAudio;
    if(none&&!line){line=workBox._noAudio=document.createElement("p");line.className="muted find-work-empty"}
    if(none)line.textContent=workBox._booksChecked?"No audiobooks found online for this search.":"No audiobooks found online so far. The lookup is not complete.";
    if(line&&!none){line.remove();workBox._noAudio=null}else if(none&&!line.isConnected)(books||workBox).append(line);
    own=own||(none&&!books);
    if(workBox.hidden===own)workBox.hidden=!own;
    globalThis.scFindSections?.();
  }
  function boundedMagnetRows(response){
    return Array.isArray(response.results)?response.results.slice(0,magnetResultLimit):[];
  }
  function retainUnavailableRows(rows,seen,groups,response){
    let retained=0;
    // Fresh rows have priority. When an addon did not answer, keep what was shown, within
    // the same bounded result set; never treat old seed counts as fresh.
    for(const [id,entry] of rows){
      if(seen.has(id))continue;
      if(seen.size<magnetResultLimit&&(typeof response.discovery_error==="string"||response.incomplete===true)){
        entry.meta.textContent=entry.freshMeta+" · Previous result; seed count not refreshed";
        groups[entry.kind].push(entry.row);seen.add(id);retained++;
      }else{entry.row.remove();rows.delete(id)}
    }
    return retained;
  }
  // #8070: additive response.seasons (ids only) nests show rows in collapsible season
  // sections: pack row first, episodes in order, anything unplaced under Other.
  function seasonRows(showRows,seasons){
    if(!Array.isArray(seasons)||!seasons.length){for(const s of seasonItems.values())s.item.remove();seasonItems.clear();return showRows}
    const byRow=new Map();for(const [id,entry] of rows)byRow.set(entry.row,id);
    const left=new Set(showRows),out_=[],live=new Set();
    const section=(label,ids)=>{
      const list=[...new Set(ids)].map(id=>rows.get(id)).filter(e=>e&&left.has(e.row)).map(e=>e.row);
      if(!list.length)return;
      for(const r of list)left.delete(r);
      let s=seasonItems.get(label);
      if(!s){
        const item=document.createElement("li"),box=document.createElement("details"),head=document.createElement("summary"),ul=document.createElement("ul");
        item.className="find-season";box.open=seasonOpen[label]!==false;ul.className="find-list";ul.setAttribute("aria-label",label);head.className="find-season-head";
        head.dataset.findAnchor="magnet-season:"+label;
        box.addEventListener("toggle",()=>{seasonOpen[label]=box.open});
        box.append(head,ul);item.append(box);s={item,head,ul};seasonItems.set(label,s);
      }
      const text=label+" ("+list.length+")";if(s.head.textContent!==text)s.head.textContent=text;
      const now=s.ul.children;
      if(now.length!==list.length||list.some((r,n)=>now[n]!==r))s.ul.append(...list);
      live.add(label);out_.push(s.item);
    };
    for(const g of seasons){
      if(!g||typeof g.label!=="string"||g.label==="Other")continue;
      const packs=Array.isArray(g.pack_variants)?g.pack_variants:[g.pack];
      const episodes=Array.isArray(g.episodes)?g.episodes.flatMap(e=>e?(Array.isArray(e.variants)?e.variants:[e.id]):[]):[];
      section(g.label,[...packs,...episodes].filter(x=>typeof x==="string"));
    }
    const named=seasons.find(g=>g&&g.label==="Other");
    section("Other",[...(named&&Array.isArray(named.other)?named.other:[]),...[...left].map(r=>byRow.get(r))].filter(x=>typeof x==="string"));
    for(const [label,s] of seasonItems)if(!live.has(label)){s.item.remove();seasonItems.delete(label)}
    return out_;
  }
  function coverageNote(response){
    const metadata=response.metadata_coverage,short=["partial","incomplete","resting"],from=response.magnet_coverage||{};
    const quiet=short.includes(from.indexers)&&!short.includes(from.addons);
    const kinds=[["film","Movies"],["show","TV"],["music","Music"],["book","Books"]];
    const unavailableMetadata=metadata&&typeof metadata==="object"?kinds.filter(([id])=>metadata[id]==="unavailable").map(([,label])=>label):[];
    const missing=metadata&&typeof metadata==="object"?kinds.filter(([id])=>metadata[id]==="not_searched").map(([,label])=>label):[];
    const incomplete=metadata&&typeof metadata==="object"?kinds.filter(([id])=>metadata[id]==="partial").map(([,label])=>label):[];
    return [unavailableMetadata.length?"Live metadata unavailable: "+unavailableMetadata.join(", ")+". Cached matches may still be shown.":"",
      missing.length?"Live metadata not checked: "+missing.join(", ")+". Cached matches may still be shown.":"",
      incomplete.length?"Partial live metadata: "+incomplete.join(", ")+". More titles may exist.":"",
      typeof response.discovery_error==="string"&&response.discovery_error?"Incomplete search: "+response.discovery_error:"",
      response.incomplete===true&&!response.discovery_error?"Incomplete search: one of the "+(quiet?"indexers":"addons")+" did not answer. The others may have more results.":""].filter(Boolean).join(" ");
  }
  // #8070: identified-kind chip + change menu; the override lives in page memory only (session).
  const kindNames={show:"TV show",film:"Film",music:"Music",book:"Book",unknown:"Not sure"};
  function mountKindChip(){
  kindBox=document.createElement("div");kindChip=document.createElement("button");kindMenu=document.createElement("div");
  kindBox.className="find-kind";kindBox.hidden=true;
  kindChip.type="button";kindChip.className="tiny secondary find-kind-chip";kindChip.setAttribute("aria-haspopup","true");kindChip.setAttribute("aria-expanded","false");
  kindMenu.className="find-kind-menu";kindMenu.hidden=true;kindMenu.setAttribute("role","group");kindMenu.setAttribute("aria-label","Change what this search is for");
  for(const [value,name] of [["","Detect automatically"],["show","TV show"],["film","Film"],["music","Music"],["book","Book"]]){
    const item=document.createElement("button");item.type="button";item.className="tiny secondary";item.dataset.kind=value;item.textContent=name;
    item.addEventListener("click",()=>{kindOverride=value;closeKindMenu(true);if(input.value.trim())request()});
    kindMenu.append(item);
  }
  kindChip.addEventListener("click",()=>{
    const open=kindMenu.hidden;kindMenu.hidden=!open;kindChip.setAttribute("aria-expanded",String(open));
    if(open)(kindMenu.querySelector("[aria-pressed=true]")||kindMenu.firstElementChild).focus();
  });
  kindBox.addEventListener("keydown",event=>{
    if(event.key==="Escape"&&!kindMenu.hidden){event.preventDefault();closeKindMenu(true);return}
    if((event.key==="ArrowDown"||event.key==="ArrowUp")&&!kindMenu.hidden){
      const items=[...kindMenu.children],at=items.indexOf(document.activeElement);
      if(at<0)return;event.preventDefault();items[(at+(event.key==="ArrowDown"?1:items.length-1))%items.length].focus();
    }
  });
  kindBox.append(kindChip,kindMenu);panel.before(kindBox);
  }
  if(typeof document!=="undefined"&&panel&&typeof panel.before==="function")mountKindChip();
  function showKind(classification){
    if(!kindBox)return;
    const c=classification&&typeof classification==="object"?classification:null;
    if(!c){kindBox.hidden=true;return}
    const key=Object.prototype.hasOwnProperty.call(kindNames,c.kind)?c.kind:"unknown",name=kindNames[key];
    kindChip.textContent=name;kindChip.title=typeof c.reason==="string"?c.reason:"";
    kindChip.setAttribute("aria-label","Identified as "+name+(kindOverride?" (set by you)":"")+". Change kind.");
    for(const item of kindMenu.children)item.setAttribute("aria-pressed",String(item.dataset.kind===kindOverride));
    kindBox.hidden=false;
  }
  // Where to watch (#7708): chips only when the host configured a TMDB key (response.watch_available).
  let watchSeq=0;
  function clearOnlineOffers(){
    watchSeq++;
    $("findOnlineWatch")?.replaceChildren();
    const summary=$("findOnlineSummary");if(summary)summary.textContent="";
  }
  const watchOffer={subscription:"Stream",free:"Free",rent:"Rent",buy:"Buy"};
  async function showWatch(response,job,current){
    const mine=++watchSeq,c=response&&response.classification;
    const watchBox=$("findOnlineWatch"),summary=$("findOnlineSummary");
    if(!watchBox||!summary)return;
    watchBox.replaceChildren();summary.textContent=workSummary(response?.work);
    if(!response||response.watch_available!==true||!c||(c.kind!=="film"&&c.kind!=="show"))return;
    let data;
    try{data=await post("/api/find/watch",{q:job.q,kind:c.kind})}catch(error){return}
    if(mine!==watchSeq||!current()||!data||!Array.isArray(data.providers))return;
    const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
    try{
    watchLinks(watchBox,data.providers,false);
    }finally{restore()}
  }
  function watchLinks(box,providers,named){
    for(const p of providers.slice(0,8)){
      let url=null;
      try{url=new URL(p&&p.link)}catch(error){continue}
      if(url.protocol!=="https:"||typeof p.provider!=="string"||!p.provider)continue;
      const a=document.createElement("a");a.className="find-watch-chip";a.href=url.href;a.target="_blank";a.rel="noopener noreferrer";
      const offer=watchOffer[p.offer_type]||"Watch";
      a.textContent=named?p.provider+" · "+offer:p.provider;a.title=offer+" · data from TMDB";
      box.append(a);
    }
  }
  // #9100: each film card says where it can be watched, asked only when the card is opened.
  const cardWatch=new Map();
  function addCardWatch(details,q){
    const box=document.createElement("div");box.className="find-watch";
    box.setAttribute("role","group");box.setAttribute("aria-label","Where to watch");details.append(box);
    details.addEventListener("toggle",async()=>{
      if(!details.open||box.dataset.asked)return;
      box.dataset.asked="1";
      let providers=cardWatch.get(q);
      if(!providers){
        try{providers=(await post("/api/find/watch",{q,kind:"film"})).providers}catch(error){}
        if(!Array.isArray(providers)){delete box.dataset.asked;return}
        if(providers.length)cardWatch.set(q,providers);
      }
      if(!details.isConnected)return;
      const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
      try{
        watchLinks(box,providers,true);
        if(!box.childElementCount){box.textContent="No streaming or rental listing found.";box.className="muted"}
      }finally{restore()}
    });
  }
  function updateProgressRows(payload,current){
    if(!current()||!Array.isArray(payload.results))return;
    if(!progressBox){
      progressBox=document.createElement("ul");
      progressBox.className="find-list find-progress-results";
      progressBox.setAttribute("aria-label","New magnet results");
      out.before(progressBox);
    }
    progressBox.hidden=false;
    // "file-…" names an indexer's .torrent that the computer reads when it is picked (#10479).
    for(const result of payload.results.slice(0,magnetResultLimit)){
      if(!result||typeof result.id!=="string"||!/^(?:file-)?[a-f0-9]{40}$/.test(result.id))continue;
      const id=result.id;
      if(rows.has(id))continue;
      let row=progressRows.get(id);
      if(!row){
        if(rows.size+progressRows.size>=magnetResultLimit)continue;
        row=document.createElement("li");row.className="queue-item";row.dataset.findAnchor="magnet:"+id;
        const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div");
        const link=document.createElement("input"),copy=document.createElement("button"),actions=document.createElement("div");
        link.type="text";link.readOnly=true;link.hidden=true;link.value="magnet:?xt=urn:btih:"+id;
        link.setAttribute("aria-label","Canonical magnet link");
        copy.type="button";copy.className="tiny secondary";copy.textContent="Copy magnet";
        const alive=()=>current()&&!progressBox.hidden&&!row.hidden&&progressRows.get(id)===row;
        copy.addEventListener("click",async()=>{
          if(!alive())return;
          const copied=await copyField(link);
          if(!alive())return;
          copy.textContent=copied?"Copied":"Copy magnet";
          status.textContent=copied?"Magnet copied.":"Select and copy the magnet link.";
        });
        meta.className="muted";actions.className="queue-actions";info.append(title,meta);
        if(!id.startsWith("file-")){actions.append(copy);info.append(link)}
        row.append(info,actions);row._title=title;row._meta=meta;
        progressRows.set(id,row);progressBox.append(row);
      }
      row.dataset.kind=groupKind(result);
      row.hidden=Boolean(kindFilter)&&row.dataset.kind!==kindFilter;
      const title=result.title||"Open media",meta=metaText({...result,seed_clock:payload.seed_clock});
      if(row._title.textContent!==title)row._title.textContent=title;
      if(row._meta.textContent!==meta)row._meta.textContent=meta;
    }
    progressBox.hidden=!progressRows.size;
  }
  async function drain(){
    if(busy||!pending)return;
    const job=pending;pending=null;busy=true;
    const current=()=>job.generation===generation&&csrf===job.session;
    try{
      if(!current())return;
      searchNote="Searching SmoothCast’s known sources…";
      applyKind();
      activeMagnetController=new AbortController();
      const showProgress=payload=>{
        if(!current()||!payload)return;
        const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
        try{
        // #9237: preserve query identity, disclosure state and visible anchor.
        if(Array.isArray(payload.works)){shownQuery=job.q;shownSession=job.session;panel.hidden=false;showWorks(payload.works,payload.metadata_coverage);placeWorks(payload.works);if(payload.works.length)worksHeld=true;return}  // its place is settled as its first rows appear (#10772)
        if(!Array.isArray(payload.results))return;
        updateProgressRows(payload,current);
        searchNote="Searching SmoothCast’s known sources…";
        applyKind();
        }finally{restore()}
      };
      const response=await postMagnetStream(job.kind?{q:job.q,kind:job.kind}:{q:job.q},
        activeMagnetController.signal,showProgress,job.repeat);
      rejoinedFor="";
      if(!current())return;
      const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
      try{
      if(progressBox)progressBox.hidden=true;
      // #8820: the typed words named one film but no download; search its title.
      const named=(Array.isArray(response.works)?response.works:[]).filter(w=>w&&w.kind==="film"&&w.match_rank===0&&typeof w.title==="string");
      // Editions share a title ("The Godfather", "Godfather"): search it once.
      if(new Set(named.map(w=>w.title.toLowerCase().replace(/^the /,""))).size===1&&(!job.kind||job.kind==="film")&&!boundedMagnetRows(response).length&&input.value.trim()===job.q){
        corrected={from:job.q,title:named[0].title};input.value=named[0].title;request(job.repeat);return;
      }
      const ranks=response.title_matches&&typeof response.title_matches==="object"?response.title_matches:{};
      // A title sharing no word with the search goes below those that do.
      const titleWords=t=>String(t||"").toLowerCase().match(/[\p{L}\p{N}]+/gu)||[],asked=new Set(titleWords(job.q));
      const unrelated=r=>Number(asked.size>0&&!titleWords(r.title).some(w=>asked.has(w)));
      const results=boundedMagnetRows(response).map((r,i)=>{
        const rank=r&&Object.prototype.hasOwnProperty.call(ranks,r.id)?ranks[r.id]:null;
        const row=r?{...r,seed_clock:response.seed_clock}:r;
        return [row&&[0,1,2].includes(rank)?{...row,title_match_rank:rank}:row,i];
      }).sort((a,b)=>(a[0]&&b[0]?((b[0].title_match_rank||0)-(a[0].title_match_rank||0))||unrelated(a[0])-unrelated(b[0])||seedRank(b[0])-seedRank(a[0]):0)||a[1]-b[1]).map(x=>x[0]);
      const active=document.activeElement,hadFocus=Boolean(active&&(out.contains(active)||active.closest?.(".find-rows")));
      // request() already reset for a first answer: forgetting again would wipe its search links (#9731).
      if(shownQuery&&(job.q!==shownQuery||job.session!==shownSession))forget();
      shownQuery=job.q;shownSession=job.session;
      showKind(response.classification);paintEpisodes(response.episode_guide);episodeNote(response.episode_assumed===true);
      showWorks(response.works,response.metadata_coverage||{});
      // Keep the original per-query placement decision; never move results again at completion.
      placeWorks(response.works);
      void showWatch(response,job,current);
      const groups={film:[],show:[],other:[],related:[],music:[],book:[]},seen=new Set();
      for(const result of results){
        if(!result||typeof result.id!=="string"||!/^(?:file-)?[a-f0-9]{40}$/.test(result.id)||seen.has(result.id))continue;
        seen.add(result.id);
        let entry=rows.get(result.id);
        if(entry&&entry.kind!==groupKind(result)){entry.row.remove();entry=null}
        if(entry){entry.meta.textContent=metaText(result);entry.title.textContent=result.title||"Open media"}
        else{entry=makeRow(result,job.session);rows.set(result.id,entry)}
        entry.freshMeta=metaText(result);
        groups[entry.kind].push(entry.row);
      }
      const retained=retainUnavailableRows(rows,seen,groups,response);
      groups.show=seasonRows(groups.show,response.seasons);
      const heads={book:"Books",film:"Films",music:"Music",show:"TV Shows",other:"Other",related:"Related results (different title)"};
      const order=[];
      for(const kind of Object.keys(groups)){
        const kindRows=groups[kind];let group=groupItems.get(kind);
        if(!kindRows.length){if(group){group.item.remove();groupItems.delete(kind)}continue}
        if(!group){
          const item=document.createElement("li"),box=document.createElement("details"),head=document.createElement("summary"),list=document.createElement("ul");
          item.className="find-group";item.dataset.kind=kind;box.open=groupOpen[kind]??(kind!=="related");list.className="find-list";list.setAttribute("aria-label",heads[kind]);
          head.className="find-group-head";head.dataset.findAnchor="magnet-group:"+kind;
          const all=document.createElement("input"),name=document.createElement("span");
          all.type="checkbox";all.className="find-pick-all";all.setAttribute("aria-label","Select all "+heads[kind]);
          // The checkbox sits in the summary: stop it toggling the details.
          all.addEventListener("click",e=>e.stopPropagation());
          all.addEventListener("keydown",e=>e.stopPropagation());all.addEventListener("keyup",e=>e.stopPropagation());
          all.addEventListener("change",()=>{for(const c of onScreen(list))c.checked=all.checked;syncPicks()});
          head.append(all,name);
          box.addEventListener("toggle",()=>{groupOpen[kind]=box.open});
          box.append(head,list);item.append(box);group={item,head:name,list,all};groupItems.set(kind,group);
        }
        const label=heads[kind]+" ("+kindRows.length+")";if(group.head.textContent!==label)group.head.textContent=label;
        // Move nodes only when the seed order really changed; moving a focused node blurs it.
        const now=group.list.children;
        if(now.length!==kindRows.length||kindRows.some((row,n)=>now[n]!==row))group.list.append(...kindRows);
        order.push(group.item);
      }
      // Films and shows stay with the magnets; music and books have their own places below YouTube.
      const homeOf=kind=>globalThis.scFindHome?.(kind)||out;
      for(const home of new Set([out,...Object.keys(groups).map(homeOf)])){
        const items=order.filter(item=>homeOf(item.dataset.kind)===home),placed=home.children;
        if(placed.length!==items.length||items.some((item,n)=>placed[n]!==item))home.append(...items);
      }
      syncPicks();
      if(hadFocus&&active.isConnected&&document.activeElement!==active)active.focus({preventScroll:true});
      magnetIncomplete=Boolean(response.discovery_error||response.incomplete===true);magnetSetupNeeded=needsStreamAddon(response.discovery_error);
      addonHint(response.discovery_error,!results.length||magnetIncomplete?addonAttemptsNote(response.addon_attempts,response.magnet_coverage?.addons):"");
      magnetCoverageText=magnetCoverageNote(response.magnet_coverage,response.indexer_report);
      staleNote=[coverageNote(response),magnetCoverageText].filter(Boolean).join(" ")+(retained?" "+retained+" previous "+(retained===1?"result retained.":"results retained."):"");searchNote="";
      const shown=(globalThis.scFindAll?.(".queue-item")??out.querySelectorAll(".queue-item")).length;
      globalThis.scFindSource?.("magnet",!shown&&magnetIncomplete?"failed":"done",shown);
      const relatedOnly=results.length>0&&results.every(r=>r&&r.title_match_rank===0)?"No exact or possible title matches; related results only. ":"";
      const matched=corrected&&corrected.title===job.q?"Showing downloads for “"+corrected.title+"”, matched from “"+corrected.from+"”. ":"";
      status.textContent=lastStatus=matched+relatedOnly+(response.discovery_error&&!results.length?"No fresh results.":shown?shown+" magnet "+(shown===1?"result":"results")+". "+(linkCapabilities.magnet?"Make sure you may use what you pick.":linkWaitsForWorker("magnet")?"No download worker yet: what you add waits in Up Next. Make sure you may use what you pick.":"Copy a magnet; no qualified download worker available."):"No magnets returned.");
      if(!shown&&staleNote)status.textContent=lastStatus+" "+staleNote;
      if(globalThis.scKeptPage?.())status.textContent=lastStatus=status.textContent+" "+globalThis.scFindHeld();
      if(!shown&&magnetSetupNeeded)status.textContent=response.discovery_error+(magnetCoverageText?" "+magnetCoverageText:"");
      applyKind();
      }finally{restore()}
    }catch(err){
      if(err&&err.status===401&&job.generation===generation&&rejoinedFor!==job.q){
        rejoinedFor=job.q;
        status.textContent="SmoothCast restarted. Rejoining and searching again…";paintMagnetSummary(status.textContent);
        if(await rejoinForSearch(job.session)&&job.generation===generation&&input.value.trim()===job.q){if(!await globalThis.scFindThrough?.())request(job.repeat);return}
      }
      if(!current())return;
      if(err?.status===429){searchNote="Waiting for another search to finish…";applyKind()}
      if(await globalThis.scFindTurn?.(err,job,current)){pending=job;return}
      if(!current())return;
      globalThis.scFindSource?.("magnet","failed");
      const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
      try{
      const held=globalThis.scFindHeld?.();if(held){searchNote=held;status.textContent=held;applyKind();void globalThis.scFindThrough?.();return}
      searchNote="";magnetIncomplete=true;
      const message=err.message||"Magnet search unavailable.";
      magnetCoverageText=message.includes("open films are switched off")?magnetCoverageNote({webtorrent:"switched_off"}):"";
      magnetSetupNeeded=needsStreamAddon(message);addonHint(message);
      const haveProgress=Boolean(progressBox&&progressRows.size);
      if(haveProgress)progressBox.hidden=false;
      // Kept rows from the last good search must not pass for fresh counts (#2070).
      if(rows.size&&job.q===shownQuery){staleNote="Seed counts could not be refreshed ("+message+"); the counts shown are from the previous search.";applyKind();if(!status.textContent.includes(staleNote))status.textContent=staleNote}
      else status.textContent=haveProgress?"Some results arrived before search stopped. "+message:message;
      const kept=applyKind();
      paintMagnetSummary(!kept.count&&!kept.total&&magnetSetupNeeded?magnetSummary(0,0,true,true):(kept.count?kept.count+" magnet "+(kept.count===1?"result":"results")+" retained":kept.total?"No magnets match this filter":"No magnets returned")+" · Search incomplete"+(kept.total?"":": "+message));  // #9138: the sr-only status is not enough
      }finally{restore()}
    }
    finally{activeMagnetController=null;busy=false;if(pending)void drain();else globalThis.scFindSettled?.("magnet")}
  }
  input.addEventListener("input",invalidate);
  input.addEventListener("input",event=>{if(globalThis.scFindKeep?.("magnet",event))return;paintEpisodes(null);episodeNote(false)});
  input.addEventListener("sc-find-submit",invalidate);
  input.addEventListener("sc-find-external",request);
  input.addEventListener("sc-find-resume-magnet",()=>request(true));
  input.addEventListener("sc-find-shown",()=>syncPicks());  // Show more changes what Select all covers
  button.addEventListener("click",()=>request());
  input.addEventListener("sc-find-source-off",event=>{if(event.detail==="magnet")invalidate()});
})();
// #591: the Home control is always in the sticky app bar. It returns to the top
// of the room and moves keyboard/screen-reader focus there; the now-playing pill
// mirrors the playback card so the current item is visible from any section.
(()=>{
  const home=$("homeButton"),top=$("roomTop"),pill=$("barNow"),pillTitle=$("barNowTitle");
  const title=$("title"),state=$("state"),dash=$("dashboard");
  if(!home||!top||!pill||!pillTitle||!title||!state||!dash||!home.addEventListener)return;
  let lastNavigatedHash=null;
  let focusDuringNavigation=null;
  function syncRoomBlade(navigate=false,focusHeading=navigate){
    const target=$(location.hash.slice(1));
    const owner=target&&dash.contains(target)&&target.closest("#homePanel,#projectsPanel,#queuePanel,#findPanel,#mediaPanel,#audioPanel,#videoPanel,#peoplePanel,#meshPanel,#advancedPanel");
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
    const newNavigation=navigate&&!dash.hidden&&lastNavigatedHash!==location.hash;
    if(newNavigation){
      lastNavigatedHash=location.hash;
      if(!blade||target===blade)window.scrollTo({top:0,behavior:"auto"});
      else if(target.getClientRects().length)target.scrollIntoView({block:"start",behavior:"auto"});
    }
    const alreadyFocused=focusDuringNavigation&&focusDuringNavigation===document.activeElement;
    if(newNavigation)focusDuringNavigation=null;
    if(newNavigation&&focusHeading&&blade&&target&&!alreadyFocused){
      if((blade===target||["uploadCard","queuePanel","playback","screensPanel"].includes(target.id))&&!target.contains(document.activeElement)){
        const heading=$(target.id==="queuePanel"?"queueHeading":target.id==="uploadCard"?"uploadHeading":target.id==="playback"?"playbackHeading":selected==="homePanel"?"homeHeading":selected==="projectsPanel"?"projectsHeading":selected==="findPanel"?"findHeading":selected==="mediaPanel"?"mediaHeading":selected==="peoplePanel"?"peopleHeading":target.id==="screensPanel"?"screensPanelHeading":selected==="audioPanel"?"audioHeading":selected==="videoPanel"?"videoHeading":selected==="meshPanel"?"meshTitle":selected==="advancedPanel"?"roomSettingsHeading":"localLiveHeading");
        if(heading&&heading.focus)heading.focus({preventScroll:true});
      }
    }
  }
  window.scBootRoute=()=>{
    // Restore the route and scroll, not an interactive navigation focus target.
    if(location.hash&&!dash.hidden)syncRoomBlade(true,false);
    window.scRestoreScroll?.();
  };
  window.addEventListener("hashchange",()=>syncRoomBlade(true));
  // A keyboard user can reach the next control before hashchange runs.
  window.addEventListener("focusin",event=>{
    if(location.hash!==lastNavigatedHash)focusDuringNavigation=event.target;
  });
  $("openFindEntry")?.addEventListener("click",event=>{
    // The input is hidden until the blade switches. Preserve modified-link navigation.
    if(event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    event.preventDefault();
    location.hash="#findPanel";
    syncRoomBlade(true,false);
    focusContributionControl("findInput");
  });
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
// #6850: collapse the desktop section rail without removing its links or names.
(()=>{
  const dash=$("dashboard"),toggle=$("roomRailToggle");
  if(!dash||!toggle||!toggle.addEventListener||typeof window.matchMedia!=="function")return;
  const wide=window.matchMedia("(min-width: 1100px)");
  const setCollapsed=collapsed=>{
    if(!wide.matches)collapsed=false;
    if(collapsed)dash.setAttribute("data-room-rail-collapsed","true");
    else dash.removeAttribute("data-room-rail-collapsed");
    const expanded=!collapsed,label=expanded?"Collapse navigation rail":"Expand navigation rail";
    toggle.setAttribute("aria-expanded",expanded?"true":"false");
    toggle.setAttribute("aria-label",label);toggle.title=label;
    const text=toggle.querySelector(".sc-nav-label");if(text)text.textContent=expanded?"Collapse":"Expand";
  };
  toggle.addEventListener("click",()=>setCollapsed(dash.getAttribute("data-room-rail-collapsed")!=="true"));
  const viewportChange=()=>setCollapsed(false);
  if(wide.addEventListener)wide.addEventListener("change",viewportChange);
  else if(wide.addListener)wide.addListener(viewportChange);
  setCollapsed(false);
})();
// Ticket 592: one live server invitation for the QR, visible address and copy link.
(()=>{
  const img=$("inviteQr"),fallback=$("inviteQrFallback"),link=$("roomLinkText"),copy=$("roomLinkCopy"),hint=$("roomLinkHint");
  if(!img||!fallback||!link||!copy||!hint||!img.addEventListener)return;
  let requested="",loading=false,confirmedUrl="";
  // The code is small beside the player; pressing it makes it scannable across a room.
  const zoom=$("inviteQrZoom");
  function setZoom(open=false){
    if(!zoom)return;
    zoom.disabled=img.hidden;zoom.setAttribute("aria-expanded",String(open&&!img.hidden));
    zoom.setAttribute("aria-label",open&&!img.hidden?"Shrink the QR code":"Enlarge the QR code");
  }
  zoom?.addEventListener?.("click",()=>setZoom(zoom.getAttribute("aria-expanded")!=="true"));
  function setHint(message){if(hint.textContent!==message)hint.textContent=message}
  function clearInvite(message){
    requested="";confirmedUrl="";img.hidden=true;img.removeAttribute("src");fallback.hidden=false;setZoom();
    if(link.value!=="")link.value="";
    copy.disabled=true;setHint(message);
  }
  img.addEventListener("load",()=>{if(requested){img.hidden=false;fallback.hidden=true}setZoom()});
  img.addEventListener("error",()=>{requested="";img.hidden=true;img.removeAttribute("src");fallback.hidden=false;setZoom()});
  async function refreshInvite(){
    if(loading||document.hidden)return;
    loading=true;
    const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),5000);
    try{
      const r=await fetch("/join-info.json",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if(!r.ok)throw Error("Invitation unavailable");
      const d=await r.json();
      if(typeof d.url!=="string"||!d.url){clearInvite("No LAN invitation is available on this machine.");return}
      confirmedUrl=d.url;
      if(link.value!==d.url)link.value=d.url;
      if(copy.disabled)copy.disabled=false;
      window.scNoteRecovery?.({direct_url:d.direct_url||null});
      setHint(d.direct_url&&d.direct_url!==d.url?
        "If the name does not open, use "+d.direct_url+" — no PIN is in the link.":
        "The link contains no PIN or account information.");
      if(requested!==d.url){
        requested=d.url;img.hidden=true;fallback.hidden=false;
        img.src="/join-qr.png?url="+encodeURIComponent(d.url);
      }
    }catch(_){
      // A missed read is not an authoritative withdrawal. Keep the confirmed
      // QR/link geometry while reconnecting, but disable copying stale data.
      if(confirmedUrl){copy.disabled=true;setHint("Last confirmed room address. Reconnecting…")}
      else clearInvite("Invitation unavailable. Reconnect to the room and try again.");
    }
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

from portal_pane_fingerprint_js import SCRIPT as PANE_FINGERPRINT_JS

JS = JS.replace("@@PANE_FINGERPRINT_JS@@\n", PANE_FINGERPRINT_JS, 1)  # #8237

from portal_page_refresh_carry_js import SCRIPT as REFRESH_CARRY_JS

JS = JS.replace("@@REFRESH_CARRY_JS@@\n", REFRESH_CARRY_JS, 1)  # #8352

from portal_page_build_js import SCRIPT as PAGE_BUILD_JS

JS = JS.replace("@@PAGE_BUILD_JS@@\n", PAGE_BUILD_JS, 1)  # #8237

from portal_rate_limit_js import SCRIPT as RATE_LIMIT_JS

JS = JS.replace("@@RATE_LIMIT_JS@@\n", RATE_LIMIT_JS, 1)  # #8237

from portal_project_position_js import SCRIPT as PROJECT_POSITION_JS

JS = JS.replace("@@PROJECT_POSITION_JS@@\n", PROJECT_POSITION_JS, 1)  # #8237

from portal_clock_js import SCRIPT as CLOCK_JS

JS = JS.replace("@@CLOCK_JS@@\n", CLOCK_JS, 1)  # #8237

from portal_media_kind_label_js import SCRIPT as MEDIA_KIND_LABEL_JS

JS = JS.replace("@@MEDIA_KIND_LABEL_JS@@\n", MEDIA_KIND_LABEL_JS, 1)  # #8237

import find_schema

JS = JS.replace("__SC_SEED_FRESH_SECONDS__", str(find_schema.FRESH_SECONDS), 1)  # #8747

import portal_receiver_chip

JS += portal_receiver_chip.SCRIPT  # masthead default-TV chip (#7884)

# Explains the header update control (#5487). Runs first so it sees every status that control reads.
from portal_page_update_details_js import JS as UPDATE_DETAILS_JS

JS += UPDATE_DETAILS_JS

from portal_find_suggest_js import JS as FIND_SUGGEST_JS

JS += FIND_SUGGEST_JS  # #8909

from portal_find_hold_js import JS as FIND_HOLD_JS

JS += FIND_HOLD_JS  # #10131

from portal_find_sources_js import JS as FIND_SOURCES_JS

JS += FIND_SOURCES_JS  # #10133

from portal_find_online_js import JS as FIND_ONLINE_JS, KEPT_JS as FIND_KEPT_JS

JS += FIND_KEPT_JS  # #10860
JS += FIND_ONLINE_JS  # #10772, after the scripts whose searches it starts

from portal_find_sections_js import JS as FIND_SECTIONS_JS

JS += FIND_SECTIONS_JS  # #10772, the order of the results and Show more

from portal_media_servers_js import JS as MEDIA_SERVERS_JS

JS += MEDIA_SERVERS_JS  # #493

from portal_page_update_js import JS as UPDATE_JS

JS += UPDATE_JS

from portal_launcher_tab import SCRIPT as LAUNCHER_TAB_JS

JS += LAUNCHER_TAB_JS


import portal_music_folder

JS += portal_music_folder.SCRIPT  # folder import with order review (#3063)

import portal_first_run

JS += portal_first_run.SCRIPT  # first-run Get started card (#2007, #211)
