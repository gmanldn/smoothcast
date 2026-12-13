"""Browser launcher lease heartbeat and safe same-tab refresh."""

SCRIPT = r"""
// Only a locally launched tab carries this opaque, session-local refresh lease.
(()=>{
  if(typeof sessionStorage==="undefined"||typeof history==="undefined")return;
  const key="sc_launcher_tab",ack="sc_launcher_refresh";
  let token="";
  try{
    const initial=/^#sc-launch=([0-9a-f]{32})$/.exec(location.hash);
    if(initial){sessionStorage.setItem(key,initial[1]);history.replaceState(null,"",location.pathname+location.search)}
    token=sessionStorage.getItem(key)||"";
  }catch(_){return}
  if(!/^[0-9a-f]{32}$/.test(token))return;
  let pending=false,missing=0;
  // An older/restarting backend or a transient store failure can omit the
  // lease field. Do not permanently retire the existing tab on one response.
  async function pulse(){
    if(pending||missing>=6)return;
    pending=true;
    const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),3000);
    try{
      const response=await fetch("/api/config",{cache:"no-store",credentials:"same-origin",
        headers:{"X-SmoothCast-Launch-Tab":token},signal:controller.signal});
      if(!response.ok)return;
      const data=await response.json();
      if(typeof data.launch_refresh!=="string"){missing++;return}
      missing=0;
      const request=data.launch_refresh;
      if(!request||request===sessionStorage.getItem(ack))return;
      // An explicit relaunch refreshes the tab only when local drafts are safe.
      if(uploading||casting||document.getElementById("videoFile")?.files?.length||window.scHasDrafts?.())return;
      sessionStorage.setItem(ack,request);
      window.scSaveDrafts?.();window.scBootShow?.();location.reload();
    }catch(_){}finally{clearTimeout(deadline);pending=false}
  }
  // A closed tab frees its lease at once. Reload and navigation also fire pagehide; the
  // lease is revived by this tab's next pulse, and a bfcache stay (persisted) is not a close.
  window.addEventListener("pagehide",event=>{
    if(event.persisted||typeof navigator.sendBeacon!=="function")return;
    try{navigator.sendBeacon("/api/launch-tab/release",new Blob([JSON.stringify({token})],{type:"application/json"}))}catch(_){}
  });
  void pulse();
  setInterval(pulse,10000);
  function resume(){missing=0;void pulse()}
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)resume()});
  window.addEventListener("online",resume);
  window.addEventListener("pageshow",resume);
})();
"""
