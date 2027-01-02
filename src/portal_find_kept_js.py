"""Find on a page that an update left open: search again without losing what holds it (#10860).

A chosen file, a cast, a film on this device or an unfinished draft keeps an older page from
refreshing. Its sign-in came back with the restart, limited to reading and searching
(``portal_sign_ins.LIMITED_ROUTES``) until the page refreshes. Nobody joins again here.
"""

JS = r"""
(()=>{
  const input=$("findInput"),button=$("findRefresh");
  if(!input)return;
  const SEARCHES=["/api/search/youtube","/api/search/magnets","/api/search/magnets/stream"];
  // "through" is the session this older page may search in; "tried" the words already given one chance.
  let through="",tried="",refused=false,going=null,timer=null;
  const words=()=>input.value.trim();
  const held=()=>stalePage&&reloadBlocked();
  const passed=()=>!!through&&through===csrf;
  const offer=()=>{if(button)button.hidden=!(refused&&held()&&words())};
  window.scKeptPage=path=>held()&&passed()&&(!path||SEARCHES.includes(path));
  window.scKeptRefused=()=>refused&&held();
  async function recover(){
    try{
      const {response,data}=await fetchSession();
      if(!held())return false;
      if(response.ok&&data?.ok&&data.limited===true&&data.csrf&&data.client_schema===CLIENT_SCHEMA){through=csrf=data.csrf;return true}
      // Signed out, or another tab already has the full session: only a refresh helps now.
      refused=response.ok||response.status===401;
    }catch(_){}
    return false;
  }
  // True once the words in the box are being searched again.
  window.scFindThrough=async()=>{
    const q=words();
    if(!held()||refused||tried===q)return false;
    if(!going)going=recover().then(ok=>{
      if(ok&&words()){
        for(const name of ["magnet","youtube"])window.scFindSource?.(name,"idle");
        $("findForm")?.requestSubmit();
        tried=words();
      }
      return ok;
    }).finally(()=>{going=null;offer();window.scFindPaint?.()});
    return going;
  };
  const wants=()=>held()&&!refused&&!passed();
  // The page may notice the update before anyone types; its first session is gone by then.
  input.addEventListener("input",()=>{
    tried="";clearTimeout(timer);offer();
    if(wants()&&linkCapabilities.auto_search===true&&words().length>2)timer=setTimeout(()=>void window.scFindThrough(),1000);
  });
  input.addEventListener("sc-find-submit",()=>{clearTimeout(timer);tried="";if(wants())void window.scFindThrough()});
  button?.addEventListener("click",()=>window.scRequestPageReload?.());
})();
"""
