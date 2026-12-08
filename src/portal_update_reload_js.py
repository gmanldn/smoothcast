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
  let down=false;
  for(let i=0;i<180;i++){
    await new Promise(r=>setTimeout(r,500));
    try{
      const options={credentials:"same-origin",cache:"no-store"};
      if(typeof AbortSignal!=="undefined"&&typeof AbortSignal.timeout==="function")options.signal=AbortSignal.timeout(1500);
      const response=await fetch("/api/session",options);
      if(!response.ok&&response.status!==401){down=true;continue}
      if(typeof reloadForChangedBuild==="function"){
        let data=null;
        try{data=await response.json()}catch(_){}
        if(reloadForChangedBuild(data))return;
        // A transient network error or a rolled-back restart is not a new
        // page generation. Resume the existing page once its build is proven.
        if(down&&typeof data?.build==="string"&&data.build&&Number.isInteger(data.client_schema)){
          if(gaveUp)gaveUp();
          return;
        }
        // An error or truncated response is not proof of a recovered build.
        if(down)continue;
      }
      if(down){
        if(typeof window!=="undefined"&&window.scReloadAfterUpdate)return window.scReloadAfterUpdate();
        return location.reload();
      }
    }catch(_){down=true}
    if(!down&&i>=41)break;
  }
  if(gaveUp)gaveUp();
}
"""
