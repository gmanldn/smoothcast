"""Page script: reload only once the restarted portal answers again (#2285).

An update restarts the portal, so the page cannot know when it is back. Guessing a delay
reloads into a dead page (too soon) or leaves a stale tab (too late). Instead watch
``/api/session``: reload when it fails and then answers again, and give up quietly when it
never went down (the update did not need a restart). ``scReloadWhenBack`` is shared by every
page control that starts an update; GTK-free and dependency-free.
"""
from __future__ import annotations

SCRIPT = r"""
async function scReloadWhenBack(gaveUp){
  let down=false;
  for(let i=0;i<90;i++){
    await new Promise(r=>setTimeout(r,1000));
    try{await fetch("/api/session",{credentials:"same-origin",cache:"no-store"});if(down)return location.reload()}
    catch(_){down=true}
    if(!down&&i>=20)break;
  }
  if(gaveUp)gaveUp();
}
"""
