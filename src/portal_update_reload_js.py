"""Page script: reload only once the restarted portal answers again (#2285).

An update restarts the portal, so the page cannot know when it is back. Guessing a delay
reloads into a dead page (too soon) or leaves a stale tab (too late). Instead watch
``/api/session``: reload on verified changed build identity; a recovered same-build portal
needs no reload. Legacy callers without a build matcher still reload after an outage. ``scReloadWhenBack`` is shared by every
page control that starts an update; GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""
async function scReloadWhenBack(gaveUp){
  // Header and Settings can observe the same restart concurrently. Only one
  // operation may probe the recovering host or request a page replacement.
  if(!scReloadWhenBack.pending){
    scReloadWhenBack.pending=observeUpdateReturn().finally(()=>{scReloadWhenBack.pending=null});
  }
  const reconcile=await scReloadWhenBack.pending;
  if(reconcile&&typeof gaveUp==="function")gaveUp();
}
async function observeUpdateReturn(){
  let down=false,failures=0;
  const started=Date.now();
  // Snapshot once per single-flight observation, not once per probe. A long-
  // lived page may already have survived several compatible release bumps.
  const baseline=typeof lastCompatiblePageBuild==="string"?lastCompatiblePageBuild:null;
  for(let i=0;i<180&&Date.now()-started<90000;i++){
    await new Promise(r=>setTimeout(r,Math.min(2000,500*2**Math.max(0,failures-1))));
    try{
      const options={credentials:"same-origin",cache:"no-store"};
      if(typeof AbortSignal!=="undefined"&&typeof AbortSignal.timeout==="function")options.signal=AbortSignal.timeout(1500);
      const response=await fetch("/api/session",options);
      if(!response.ok&&response.status!==401){down=true;failures=Math.min(3,failures+1);continue}
      if(typeof reloadForChangedBuild==="function"){
        let data=null;
        try{data=await response.json()}catch(_){}
        if(reloadForChangedBuild(data))return false;
        // A compatible but different host identity proves a transition even
        // if the portal never disappeared. Reconcile status (not a claim of
        // successful activation); auth and mutation fences remain unchanged.
        if(baseline!==null&&data?.build!==baseline
           &&typeof samePageBuild==="function"&&samePageBuild(data))return true;
        // Same-build recovery never needs a page replacement; all interested
        // controls reconcile from this one observation.
        if(down&&typeof data?.build==="string"&&data.build&&Number.isInteger(data.client_schema))return true;
        if(down){failures=Math.min(3,failures+1);continue}
      }
      if(down){
        if(typeof window!=="undefined"&&window.scReloadAfterUpdate)window.scReloadAfterUpdate();
        else location.reload();
        return false;
      }
      failures=0;
    }catch(_){down=true;failures=Math.min(3,failures+1)}
    if(!down&&i>=41)break;
  }
  return true;
}
"""
