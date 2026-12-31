"""Update control and reload-draft script, concatenated into the room page."""

JS = r"""(function(){
  const btn=document.getElementById("updateBtn"),line=document.getElementById("updateStatus");if(!btn)return;
  let busy=false,timer=0,stashFiles=[],loading=false,checkUntil=0,checkShown=0,updateFailures=0;
  // Observing an update is not proof the room is unavailable (#5086).
  // Keep the joined page intact; only actual build replacement owns reload.
  let rolling=false,rolloverAttempted=false;
  const sessionCurrent=session=>session===csrf&&!stalePage;
  function rollOver(d){
    if(rolling||rolloverAttempted)return;rolling=true;rolloverAttempted=true;
    const joined=!!csrf&&document.getElementById("dashboard")?.hidden===false;
    // A visible sign-in is also a usable surface. Only an unhydrated page
    // may use the splash while waiting for a genuinely changed build.
    const splash=!joined&&document.getElementById("login")?.hidden!==false
      &&!(typeof aheadUnchanged==="function"&&aheadUnchanged(d));
    window.scSaveDrafts?.();
    if(splash){window.scBootShow?.();window.scBootUpdate?.()}
    const back=()=>{rolling=false;busy=false;
      if(splash)window.scBootReady?.();
      // The recovery strip owns connectivity errors; the header owns update
      // status. Same-build recovery is not itself a global error.
      void load()};
    if(typeof scReloadWhenBack==="function")void scReloadWhenBack(back);else back();
  }
  function name(text,detail){btn.textContent=text;const b=btn.dataset.build,full=detail?text+". "+detail:text;btn.setAttribute?.("aria-label",b?full+". Host version "+b:full)}
  function show(d){
    // The pending page refresh owns this control until navigation. Do not replace
    // it with an install action or claim the new version is loaded early.
    if(btn.dataset.pageRollPending==="1")return;
    if(!d||!d.ok){
      // The host drops while it installs: keep saying so (calm), not "unavailable" (#3987).
      const last=window.scUpdateSnapshot?.d,going=last&&(last.state==="updating"||last.state==="restarting");
      if(going&&typeof updateRolloverExpected==="function"&&updateRolloverExpected()){
        btn.hidden=false;btn.disabled=true;btn.dataset.statusTone="";btn.dataset.statusDetail="In progress";
        delete btn.dataset.updateAction;delete btn.dataset.updateReady;delete btn.dataset.updateHint;delete btn.dataset.stash;
        name(last.state==="updating"?"Updating…":"Restarting…","Back in a moment; this page reconnects by itself.");
        btn.title="Update in progress. Back in a moment.";
        if(line)line.hidden=true;
        return;
      }
      btn.hidden=false;btn.disabled=true;btn.dataset.statusTone="warn";btn.dataset.statusDetail="Reconnecting";
      delete btn.dataset.updateAction;delete btn.dataset.updateReady;delete btn.dataset.updateHint;delete btn.dataset.stash;
      name("Update status unavailable","Open Settings or retry after reconnecting.");
      btn.title="Update status unavailable. Open Settings or retry after reconnecting.";
      if(line)line.hidden=true;
      return;
    }
    if(d.state!=="restarting"&&!rolling)rolloverAttempted=false;
    // Every branch whose control fires a manual check must acknowledge the click;
    // one shared bounded window keeps the label honest after it ends (#3987).
    const manualChecking=Date.now()<checkShown;
    const label=d.display_identity?.label;
    {const id=d.display_identity||{},ver=typeof id.version==="string"&&id.version?id.version:null,rev=typeof id.revision==="string"&&/^[0-9a-f]{7,40}$/i.test(id.revision)?id.revision.slice(0,7):null;
      window.scNoteRecovery?.({version:ver?(ver.startsWith("v")?ver:"v"+ver):null,build:rev,update:d.state==="restarting"?"restarting":null,
        target_version:typeof d.target_version==="string"&&d.target_version?d.target_version:null,service:d.install?.available===true})}
    // Version and codename live inside the update button; the commit date is not shown.
    if(typeof label==="string"&&label.length<=160){
      const build=label.replace(/ - (?:\d{4}-\d{2}-\d{2}(?: \d{4}(?:\d{2})?)?|Unknown) - /," - ");
      if(btn.dataset.build!==build)btn.dataset.build=build;
    }
    const h=d.home;delete btn.dataset.stash;stashFiles=d.can_stash?(d.dirty_files||[]):[];
    if(line){line.hidden=true;line.textContent="";delete line.dataset.tone}
    delete btn.dataset.statusDetail;delete btn.dataset.statusTone;
    if(line&&h){line.hidden=false;line.dataset.tone=h.tone||"";line.textContent=h.headline+(h.detail?" — "+h.detail:"")}
    const inst=d.install;
    if(line&&inst&&inst.available&&inst.restart_needed&&d.state!=="current"&&(!h||["idle","current"].includes(h.state))){line.hidden=false;line.dataset.tone=inst.tone||"";line.textContent=inst.headline+(inst.detail?" — "+inst.detail:"")}
    else if(line&&inst&&inst.available&&(inst.tone==="warn")&&!(d.state==="current"&&inst.restart_needed)&&(!h||h.state==="idle"||h.state==="current")){line.hidden=false;line.dataset.tone="warn";line.textContent=inst.headline+(inst.detail?" — "+inst.detail:"")}
    // Old code still loaded outranks a remote candidate, as on the desktop (#3394).
    const rt=d.runtime,runtimeStale=rt?.stale===true&&(!h||["idle","current"].includes(h.state));
    if(line&&runtimeStale){line.hidden=false;line.dataset.tone="warn";line.textContent=(typeof rt.headline==="string"&&rt.headline?rt.headline:"Running build needs a restart")+(typeof rt.detail==="string"&&rt.detail?" — "+rt.detail:"")}
    if(line&&d.state==="current"&&d.display_identity?.applied===true)line.hidden=true;
    btn.title=d.message||"";
    btn.dataset.updateState=d.state||"";
    delete btn.dataset.updateAction;delete btn.dataset.updateReady;delete btn.dataset.updateHint;btn.removeAttribute?.("aria-label");
    // #1976: a candidate whose scope is determined "none" needs no restart, so
    // the host applies it quietly in the background. The page then shows the
    // headline only - no control at all. "core" and unknown keep the button.
    const candidate=d.state==="available"||d.state==="deferred";
    const rechecking=candidate&&d.rechecking===true;
    const retained=candidate&&d.discovery_failed===true;
    const silentScope=d.state==="available"&&!rechecking&&!retained&&h&&h.restarts===false&&h.action===null;
    if(!d.can_start&&!silentScope&&!rechecking&&!retained&&line&&d.state==="available")line.textContent+=" — Open the browser on the SmoothCast computer to install.";
    if(rechecking){btn.hidden=false;btn.disabled=true;btn.title=h?.detail||"Checking the retained candidate.";name("Checking updates…",btn.title)}
    else if(retained){btn.hidden=false;btn.disabled=busy||!d.can_start||manualChecking;btn.title=h?.detail||"A successful check is needed before activation.";name(manualChecking?"Checking updates…":d.can_start?"Check for updates":"Update check needed",btn.title);if(d.can_start)btn.dataset.updateAction="check"}
    else if(d.state==="available"&&d.can_start&&d.can_update!==false&&!silentScope&&!retained){btn.hidden=false;btn.disabled=busy;btn.dataset.updateReady="ready";name(h&&h.restarts?"Update and restart page":"Update","Update ready")}
    // The installed supervisor already retries at idle. A host may request
    // a fresh check, but cannot bypass the playback/transfer fence here.
    else if(d.state==="deferred"&&(d.auto_restart===true||(d.needs_restart===true&&d.restart_armed===true))){
      // The label states what is happening, never an instruction: this update
      // installs by itself, so "recheck" beside it read as a step still owed.
      // Pressing it still fires a manual check, announced in the tooltip and
      // accessible name; the bounded window acknowledges the click (#3987).
      btn.hidden=false;btn.disabled=busy||!d.can_start||manualChecking;btn.dataset.updateReady="queued";
      // Only open pages hold it (#9009): a press is the request to restart now.
      const held=d.bounce_blocked==="page_open"&&d.casting!==true;
      if(d.can_start&&!held)btn.dataset.updateAction="check";
      const detail=d.message||"Applies automatically when the room is ready";
      const pending=d.bounce_blocked==="restart_unproven"?"Verifying update":
        d.needs_restart===false?"Update pending":"Update ready";
      // The host is offered the restart itself while pages are all that hold it (#9048).
      const offer=held&&d.can_start&&d.needs_restart===true;
      name(manualChecking?"Checking updates…":offer?"Restart now":pending,
           manualChecking?"Asking the host for a fresh check":detail);
      btn.title=[d.candidate_label||d.target_version||"",detail,d.message||""].filter(Boolean).join(" — ");
      if(d.can_start&&!manualChecking)btn.dataset.updateHint=held?"Press to restart now":"Press to check again now";
      if(line)line.hidden=true;
    }
    else if(d.state==="deferred"&&d.can_start&&d.needs_restart===true&&d.casting===true){btn.hidden=false;btn.disabled=busy;btn.dataset.updateReady="cast";name("Update ready",d.message||"Applies automatically when the room is ready")}
    else if(d.state==="deferred"&&d.can_start){btn.hidden=false;btn.disabled=busy;btn.dataset.updateReady="ready";name(d.needs_restart===false?"Applying update":"Update ready",d.message||"Applies automatically when the room is ready")}
    else if(d.state==="updating"||d.state==="restarting"){btn.hidden=false;btn.disabled=true;name(d.state==="updating"?"Updating…":rolloverAttempted&&!rolling?"Restart not verified":"Restarting…","Update in progress");if(d.state==="restarting")rollOver(d)}
    else if(d.state==="blocked"&&d.can_start&&d.can_stash){btn.hidden=false;btn.disabled=busy;btn.textContent="Stash my changes and update";btn.dataset.stash="1"}
    else if(d.state==="blocked"&&d.can_start){btn.hidden=false;btn.disabled=true;btn.textContent="Update unavailable"}
    else if(d.can_start&&d.state==="checking"){
      btn.hidden=false;btn.disabled=true;btn.textContent="Checking updates…";
    }
    else if(d.can_start&&h?.action==="check"){
      btn.hidden=false;btn.disabled=busy||manualChecking;
      btn.textContent=manualChecking?"Checking updates…":h.action_label||"Check for updates";btn.dataset.updateAction="check";
    }
    else btn.hidden=true;
    // Move routine state and full diagnostic copy into the header control.
    let detail=line?.textContent||d.message||"";
    const tone=line?.dataset.tone||h?.tone||"";
    if(btn.hidden){
      btn.hidden=false;btn.disabled=true;
      name(d.state==="unavailable"?"Updates unavailable":d.state==="current"&&runtimeStale?"Restart needed":h?.headline||(d.state==="current"?"Up to date":"Update status"),detail);
    }
    if(d.state==="current"){
      // One live state, one compact label. An offline stage is not a
      // restart instruction when the runner reports current.
      const warning=runtimeStale||tone==="warn";
      const pending=manualChecking&&d.can_start&&h?.action==="check";
      btn.hidden=false;btn.disabled=busy||!d.can_start||h?.action!=="check"||pending;
      if(d.can_start&&h?.action==="check")btn.dataset.updateAction="check";
      else delete btn.dataset.updateAction;
      const label=pending?"Checking updates…":runtimeStale?"Restart needed":warning?"Update status":"Up to date";
      detail=pending?"Checking the current update status.":warning?detail:"Up to date";
      // A current runner message must not contradict a real runtime warning.
      btn.title=detail;
      name(label,detail);
      if(d.can_start&&h?.action==="check"&&!pending)btn.dataset.updateHint="Press to check for updates";
      btn.dataset.statusTone=warning?"warn":"ok";
    }
    else if(rechecking||retained){
      btn.dataset.statusDetail=rechecking||manualChecking?"Checking…":"Check again";
      btn.dataset.statusTone=rechecking?"":"warn";
      detail=h?.detail||btn.title;
    }else if(d.state==="available"||d.state==="deferred"){
      const blockers={restart_unproven:"Checking update",not_wired:"Restart unavailable",
        candidate_changed:"Checking newer update",no_candidate:"Checking update",uptime:"Installs in a moment",page_open:"Waiting for open pages",
        prepare_refused:"Getting ready",prepare_busy:"Waiting for room",admission_busy:"Waiting for room",
        admission_changed:"Waiting for room",claim_refused:"Waiting to restart",preparation_stale:"Getting ready",
        settlement_pending:"Finishing update",bounce_error:"Retrying restart"};
      btn.dataset.statusDetail=d.state==="deferred"?(manualChecking?"Checking…":
        (Object.hasOwn(blockers,d.bounce_blocked)?blockers[d.bounce_blocked]:d.casting===true?"Waiting for room":d.target_version||"Ready")):
        retained?(manualChecking?"Checking…":"Check again"):d.target_version||"Ready";
      btn.dataset.statusTone="warn";
    }else if(d.state==="checking"||d.state==="updating"||d.state==="restarting"){
      btn.dataset.statusDetail="In progress";
    }else if(tone==="warn"){btn.dataset.statusDetail="See details";btn.dataset.statusTone="warn"}
    if(tone==="warn")btn.dataset.statusTone="warn";
    const hint=btn.dataset.updateHint||"";
    btn.title=[btn.title,detail,hint].filter(Boolean).filter((v,i,a)=>a.indexOf(v)===i).join(" — ");
    if(detail||hint)btn.setAttribute("aria-label",[btn.textContent,detail,hint].filter(Boolean).filter((v,i,a)=>a.indexOf(v)===i).join(". "));
    if(line)line.hidden=true;
    const fast=(h&&h.busy)||Date.now()<checkUntil;if(fast&&!timer)timer=setInterval(load,3000);else if(!fast&&timer){clearInterval(timer);timer=0}
  }
  async function load(){
    if(document.hidden||stalePage||loading)return;
    loading=true;
    const session=csrf;
    let settle;window.scUpdateInflight=new Promise(done=>{settle=done});
    const controller=new AbortController();
    const deadline=setTimeout(()=>controller.abort(),8000);
    try{
      if(!session){
        const r=await fetch("/api/config",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
        if(!sessionCurrent(session))return;
        if(r.ok){const d=await r.json();if(!sessionCurrent(session))return;updateFailures=0;reloadForChangedBuild(d)}
        else updateFailures=Math.min(updateFailures+1,3);
        return;
      }
      const r=await fetch("/api/update",{credentials:"same-origin",cache:"no-store",headers:clientHeaders,signal:controller.signal});
      if(!sessionCurrent(session))return;
      const d=await r.json();
      if(!sessionCurrent(session))return;
      updateFailures=r.ok?0:Math.min(updateFailures+1,3);
      if(reloadForChangedBuild(d)){window.scUpdateSnapshot=null;return}
      show(r.ok?d:null);
      if(r.ok)window.scUpdateSnapshot={at:Date.now(),d};else if(!updateRolloverState(window.scUpdateSnapshot?.d))window.scUpdateSnapshot=null;
      if(!r.ok){
        // A restarted host may have invalidated the old session. Check the
        // public build endpoint rather than depending on room traffic.
        const config=await fetch("/api/config",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
        if(config.ok&&sessionCurrent(session)){const data=await config.json();if(sessionCurrent(session))reloadForChangedBuild(data)}
      }
    }catch(_){if(sessionCurrent(session)){updateFailures=Math.min(updateFailures+1,3);if(csrf)show(null);if(!updateRolloverState(window.scUpdateSnapshot?.d))window.scUpdateSnapshot=null}}
    finally{
      if(updateFailures&&timer){clearInterval(timer);timer=0}clearTimeout(deadline);loading=false;window.scUpdateInflight=null;settle();
      // A refresh can restore a session while the public identity read is
      // still pending. Immediately reconcile the new session, not its old backoff.
      // A session that was lost (logout) must not re-arm the poll: the page has
      // already torn its timers down, so only a restored session reconciles here.
      if(session!==csrf&&csrf)window.updateTick();
    }
  }
  // A response may overlap an older status poll. Wait for that bounded
  // poll, then reconcile with a new GET instead of replaying the command.
  async function refreshAfterCommand(session){
    const pending=window.scUpdateInflight;
    if(pending)await pending;
    busy=false;
    if(!sessionCurrent(session)){
      checkUntil=0;checkShown=0;
      // Never let an old command publish errors or acknowledgement into a new
      // session. A joined replacement room needs only a fresh read, not a POST.
      if(!csrf||stalePage)return;
    }
    return load();
  }
  btn.addEventListener("click",async()=>{
    if(btn.dataset.pageRollPending==="1"){
      if(!btn.disabled&&!btn.hidden)window.scRequestPageReload?.();
      return;
    }
    if(!csrf||stalePage||busy||btn.disabled||btn.hidden)return;
    const session=csrf;
    busy=true;btn.disabled=true;
    try{
      if(btn.dataset.updateAction==="check"){
        // Arm the visible pending window before the request, so a click is
        // acknowledged even when the check answers instantly (#3987).
        btn.textContent="Checking updates…";
        checkUntil=Date.now()+15000;checkShown=Date.now()+3000;
        await post("/api/update",{action:"check"});
        return refreshAfterCommand(session);
      }
      if(btn.dataset.stash){
        const shown=stashFiles.slice(0,5).join(", ")+(stashFiles.length>5?" and "+(stashFiles.length-5)+" more":"");
        if(!confirm("These local changes will be stashed (kept, not discarded) so SmoothCast can update: "+shown+". If the update fails they are restored. Continue?")){return refreshAfterCommand(session)}
        if(!sessionCurrent(session))return refreshAfterCommand(session);
        const s=await post("/api/update",{action:"stash_update",confirmed:true});
        if(!sessionCurrent(session))return refreshAfterCommand(session);
        if(s?.ok!==true||s.restarted!==true){checkUntil=Date.now()+15000;return refreshAfterCommand(session)}
        btn.textContent="Restarting…";btn.title=s.message||"Restarting SmoothCast…";
        rollOver();return;
      }
      let d=await post("/api/update",{});
      if(!sessionCurrent(session))return refreshAfterCommand(session);
      if(d.needs_confirmation){
        if(!confirm(d.message+" Update anyway?")||!sessionCurrent(session))return refreshAfterCommand(session);
        d=await post("/api/update",{confirmed:true});
        if(!sessionCurrent(session))return refreshAfterCommand(session);
      }
      if(d.armed===true){btn.dataset.statusDetail="Scheduled";btn.title=d.message||"Applies automatically when the room is ready.";btn.setAttribute("aria-label",btn.title);if(line)line.hidden=true}
      if(d?.ok!==true||d.restarted!==true){checkUntil=Date.now()+15000;return refreshAfterCommand(session)}
      btn.textContent="Restarting…";
      btn.title=d.message||"Restarting SmoothCast…";
      rollOver();
    }catch(e){
      if(!sessionCurrent(session))return refreshAfterCommand(session);
      showError("errorDash",e.message);
      btn.dataset.statusTone="warn";btn.dataset.statusDetail="Retry";btn.title=e.message||"Update request failed.";btn.setAttribute("aria-label",btn.title);if(line)line.hidden=true;
      // A timeout or lost response does not prove the server rejected it.
      // Keep the action fenced until fresh status makes it available again.
      // The optimistic acknowledgement belongs only to a successful check.
      checkShown=0;btn.disabled=true;
      await refreshAfterCommand(session);
    }
  });
  // Every answer ends with this control shown, so hold its place as the joined
  // room appears: the header must not grow when the first answer lands (#9799).
  const room=document.getElementById("dashboard");
  function reserve(){if(room.hidden||!btn.hidden)return;btn.hidden=false;btn.disabled=true;btn.textContent="Checking updates…"}
  if(room&&typeof MutationObserver==="function"){new MutationObserver(reserve).observe(room,{attributes:true,attributeFilter:["hidden"]});reserve()}
  // Visible healthy status every 5 s; failed responses retain 20/40/60 s backoff.
  let last=-Infinity,lastSession=null;
  window.updateTick=function(){
    if(document.hidden||stalePage||loading)return;
    if(lastSession!==csrf){window.scUpdateSnapshot=null;lastSession=csrf;last=-Infinity;updateFailures=0;checkUntil=0;checkShown=0}
    const n=Date.now();if(n-last<(updateFailures?Math.min(60000,10000*2**updateFailures):5000))return;last=n;void load();
  };
  // Independent of SSE traffic: an idle room and an unjoined tab both
  // discover changes, including after losing a session during restart.
  setInterval(window.updateTick,5000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden){last=-Infinity;window.updateTick()}});
  window.addEventListener("online",()=>{last=-Infinity;window.updateTick()});
})();

// Session-local restoration of harmless navigation state. File handles and
// unsaved settings are not serializable: block auto reload rather than replay.
(()=>{
  const key="sc_reload_draft_v1",find=$("findInput");
  let restored=null,read=false;
  // One interrupted Find search is repeated once by the page that replaces this one. Only
  // reads are noted here. "asked" is what this page still waits for; "resume" is what the
  // last page left. A repeat is never noted, so it can neither be saved nor repeated again.
  const KEEP_MS=600000,SOURCES=["magnet","youtube"];
  let asked=null,resume=null,expiry,leaving=false;
  const onFind=()=>location.hash==="#findPanel";
  const recent=at=>Number.isFinite(at)&&Date.now()>=at&&Date.now()-at<KEEP_MS;
  const drop=()=>{try{sessionStorage.removeItem(key)}catch(_){}};
  const dropIn=ms=>{clearTimeout(expiry);expiry=setTimeout(drop,ms)};
  // Nobody may sign in again on this page: the words still go away on time.
  try{
    const left=JSON.parse(sessionStorage.getItem(key)||"null");
    if(left){if(Number.isFinite(left.saved)&&!recent(left.saved))drop();else dropIn(KEEP_MS-(Date.now()-left.saved)||KEEP_MS)}
  }catch(_){}
  const forgetFind=()=>{asked=resume=null};
  find?.addEventListener?.("input",forgetFind);
  find?.addEventListener?.("sc-find-submit",forgetFind);
  window.scFindStarted=(source,q)=>{
    if(asked?.q!==q)asked={q,from:new Set()};
    asked.from.add(source);asked.at=Date.now();
  };
  window.scFindSettled=source=>{if(!stalePage)asked?.from.delete(source)};
  // What a search says while its page is out of date; empty means show the real error.
  window.scFindHeld=()=>!stalePage&&!leaving?"":!leaving&&reloadBlocked()?
    "SmoothCast was updated. This page refreshes by itself when your playback, transfer or unsaved changes are finished.":
    "Waiting for this page to refresh…";
  window.scResumeFind=()=>{
    if(!resume||!csrf||stalePage)return;
    const {q,at,from,begun}=resume;resume=null;
    if(!recent(at)||!onFind()||find.value.trim()!==q)return;
    // Just after a restart the host may not offer YouTube yet; a later status asks again.
    const wanted=from.filter(source=>!window.findSourceOff?.(source)),
      ready=wanted.filter(source=>source!=="youtube"||(linkCapabilities.youtube_search??linkCapabilities.youtube)),
      later=wanted.filter(source=>!ready.includes(source));
    if(ready.length&&!begun)find.dispatchEvent(new Event("sc-find-submit"));
    if(later.length)resume={q,at,from:later,begun:begun||ready.length>0};
    for(const source of ready)find.dispatchEvent(new Event("sc-find-resume-"+source));
  };
  const dirty=new Set();
  window.scMarkDraft=control=>{if(control)dirty.add(control)};
  window.scDraftSaved=control=>dirty.delete(control);
  document.addEventListener("input",event=>{
    const t=event.target;
    // A typed list is a draft until it is emptied or searched; it stays in its box after that.
    if(t?.id==="findListText"){if(t.value.trim())window.scMarkDraft(t);else window.scDraftSaved(t)}
    // Navigation is not a pending write; a link draft is tracked by its actual value.
    if(t?.matches?.('#advancedPanel input,#advancedPanel select,#advancedPanel textarea')&&
        !["settingsFilter","settingsGroupSelect","linkInput","hostAccessPin"].includes(t.id))window.scMarkDraft(t);
  });
  // Neither form is emptied once used, so what was used is remembered: it no longer waits.
  // The share link may be private: it holds the refresh and is never stored.
  const SEASON=["findSeasonShow","findSeasonNumber","findSeasonEpisodes"],used={share:"",season:""};
  const shareLink=()=>$("smartShareImportUrl")?.value?.trim()||"";
  const seasonForm=()=>{
    if($("findSeason")?.hidden||$("findLists")?.hidden)return "";
    const fields=SEASON.map($).filter(Boolean);
    return fields.some(field=>field.value.trim()!==(field.defaultValue??""))?fields.map(field=>field.value.trim()).join("\n"):"";
  };
  const unused=(name,value)=>!!value&&value!==used[name];
  $("findSeasonSearch")?.addEventListener?.("click",()=>{if($("findSeasonShow").value.trim())used.season=seasonForm()});
  let sending="";
  $("smartShareImport")?.addEventListener?.("click",()=>{sending=shareLink()});
  window.addEventListener?.("sc-smart-upload-stored",()=>{if(sending){used.share=sending;sending=""}});
  window.scHasDrafts=()=>dirty.size>0||["linkInput","liveLinkInput","projectCreateName"].some(id=>!!$(id)?.value?.trim())||
    unused("share",shareLink())||unused("season",seasonForm());
  const POOL_TABS=["mediaTabVideo","mediaTabMusic","mediaTabPictures","mediaTabOther"],POOL_FILTERS=["mediaSort","mediaAvailability","mediaSource"];
  const poolTab=()=>POOL_TABS.find(id=>$(id)?.getAttribute?.("aria-selected")==="true");
  const restorePool=pool=>{
    // The list reads the filters when it next draws. A choice this version lacks keeps its default.
    for(const id of POOL_FILTERS){
      const select=$(id);
      if([...(select?.options||[])].some(option=>option.value===pool?.[id]))select.value=pool[id];
    }
    if(POOL_TABS.includes(pool?.tab)&&pool.tab!==poolTab())$(pool.tab)?.click?.();
  };
  // Only a page that really reloads hands its search on; other callers may stay.
  window.scSaveDrafts=(reloading=false)=>{
    leaving=reloading===true;
    const again=leaving&&asked?.from.size&&recent(asked.at)&&onFind()&&find.value.trim()===asked.q;
    try{sessionStorage.setItem(key,JSON.stringify({find:(find?.value||"").slice(0,512),library:($("mediaSearch")?.value||"").slice(0,80),
      pool:{tab:poolTab(),...Object.fromEntries(POOL_FILTERS.map(id=>[id,$(id)?.value]))},
      hash:location.hash,scroll:Math.max(0,window.scrollY||0),saved:Date.now(),
      ...(again?{again:{at:asked.at,from:[...asked.from]}}:{})}));dropIn(KEEP_MS)}catch(_){}
  };
  window.scRestoreDrafts=()=>{
    if(read)return;read=true;
    try{
      const value=JSON.parse(sessionStorage.getItem(key)||"null");sessionStorage.removeItem(key);
      if(!value||value.hash!==location.hash||(Number.isFinite(value.saved)&&!recent(value.saved)))return;
      restored=value;
      restorePool(value.pool);
      const library=$("mediaSearch");
      if(library&&typeof value.library==="string"&&value.library){library.value=value.library.slice(0,80);library.dispatchEvent(new Event("input"))}
      if(find&&typeof value.find==="string"&&value.find){find.value=value.find.slice(0,512);find.dispatchEvent(new Event("input"));
        if(Array.isArray(value.again?.from))resume={q:find.value.trim(),at:value.again.at,from:SOURCES.filter(name=>value.again.from.includes(name))}}
    }catch(_){}
  };
  window.scRestoreScroll=()=>{
    if(restored&&Number.isFinite(restored.scroll))window.scrollTo({top:Math.max(0,restored.scroll),behavior:"auto"});
    restored=null;
  };
})();
"""
