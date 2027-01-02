"""Find: search online after a pause in typing, and say truthfully how that is going (#10772).

The words go out through the same ``sc-find-external`` event as SmartFind, so the source
choices, limits and cancellation are shared. One line says what is being searched, what was
found and how to start it; the library line never reads as a failed search before that is over.
"""

JS = r"""
(()=>{
  const input=$("findInput"),line=$("findOnlineStatus"),library=$("findStatus");
  if(!input||!line)return;
  const PAUSE_MS=1000,NAMES=["magnet","youtube"],LABEL={magnet:"magnets",youtube:"YouTube"};
  // Library filters such as artist:name, links, mail addresses, file paths and torrent hashes stay at home.
  const FILTER=/[\w-]+:(?=\S)/;
  const LINK=/(?:^|\s)(?:www\.\S|[^\s\/]+\.[a-z]{2,}[\/?#])|^\S+@\S+\.\S+$|^(?:[\/\\]|~\/)|^(?:[a-f0-9]{40}|[a-z2-7]{32})$/i;
  const sources=new Map(),inFlight=new Map();  // what each source is doing for the words in the box
  let timer=null,composing=false,bySelf=false,said="",disconnected=false,retryTimer=null;
  const interrupted=new Map();
  const words=()=>input.value.trim();
  const online=q=>q.length>=3&&!FILTER.test(q)&&!LINK.test(q);
  const wanted=()=>NAMES.filter(name=>!window.findSourceOff?.(name));
  const ready=name=>name==="youtube"?!!(linkCapabilities.youtube_search??linkCapabilities.youtube):!!linkCapabilities.magnet_search;
  const asked=name=>{const source=sources.get(name);return source&&source.session===csrf?source:null};
  // A source this computer cannot search is no reason to wait, and its refusal is no unfinished search.
  const usable=()=>wanted().filter(name=>ready(name)||["searching","done"].includes(asked(name)?.state));
  const list=names=>names.join(" and ");
  function overall(){
    const q=words(),use=usable();
    if(!q||!csrf)return q&&window.scFindHeld?.()||"";
    // A page that an update left open has its own way back (KEPT_JS); it no longer follows the room.
    if(disconnected&&!stalePage)return "SmoothCast is reconnecting. Interrupted searches will retry when the room returns.";
    if(q.length<3)return "Type 3 or more letters to search online too.";
    if(!online(q)&&!use.some(asked))return "";
    if(!wanted().length)return "Online search is switched off in this browser. The information button turns it on.";
    if(!use.length)return "Online search is not available on the SmoothCast computer.";
    const idle=use.filter(name=>!asked(name)),at=state=>use.filter(name=>asked(name)?.state===state);
    if(idle.length===use.length)return timer?"Searching online in a moment…":"Press SmartFind to search online.";
    const searching=at("searching"),failed=at("failed"),done=at("done"),held=failed.length?window.scFindHeld?.():"";
    if(held)return held;
    const rows=done.filter(name=>asked(name).count),none=done.filter(name=>!asked(name).count);
    if(none.length===use.length)return "Nothing found online. Try another title.";
    const parts=[];
    if(rows.length)parts.push("Found "+list(rows.map(name=>{const n=asked(name).count;
      return n+(name==="youtube"?" YouTube":" magnet")+(n===1?" result":" results")}))+".");
    if(none.length)parts.push("Nothing from "+list(none.map(name=>LABEL[name]))+".");
    if(failed.length)parts.push("Search of "+list(failed.map(name=>LABEL[name]))+" did not finish.");
    if(searching.length)parts.push((parts.length?"Still searching ":"Searching ")+list(searching.map(name=>LABEL[name]))+"…");
    else if(failed.length)parts.push("Press SmartFind to try again.");
    else if(idle.length)parts.push("Press SmartFind to search "+list(idle.map(name=>LABEL[name]))+" too.");
    return parts.join(" ");
  }
  // "No match" is said only once nothing online is left to ask, still running or already found.
  function notInLibrary(){
    const q=words(),use=usable(),started=use.filter(asked);
    const over=started.length?started.length===use.length&&started.every(name=>asked(name).state==="done"&&!asked(name).count):
      q.length>=3&&(!online(q)||!use.length);
    return over?"No shared library matches "+JSON.stringify(q)+".":"Not in your shared libraries.";
  }
  function paint(){
    const next=overall(),same=said&&library?.textContent===said,home=same?notInLibrary():said;
    if(line.textContent===next&&home===said)return;
    const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
    try{line.textContent=next;line.hidden=!next;if(same)library.textContent=said=home}finally{restore()}
  }
  const canStart=q=>!!csrf&&(stalePage?window.scKeptPage?.():!disconnected)&&!composing&&online(q)&&linkCapabilities.auto_search===true&&wanted().some(ready);
  const wait=()=>{clearTimeout(timer);timer=null};
  function typed(event){
    wait();
    const q=words();
    // Only words typed here: a restored or suggested title changes the box without the cursor in it.
    if(!event?.isComposing&&document.activeElement===input&&canStart(q)&&!wanted().some(asked))
      timer=setTimeout(()=>{timer=null;bySelf=true;try{if(words()===q&&canStart(q))input.dispatchEvent(new Event("sc-find-external"))}finally{bySelf=false}paint()},PAUSE_MS);
    paint();
  }
  // A successful authenticated room snapshot, not the browser's network event,
  // authorises one replay of an interrupted read. Never replay a download action.
  function retryInterrupted(){
    clearTimeout(retryTimer);
    retryTimer=setTimeout(()=>{
      retryTimer=null;
      if(disconnected||stalePage||!csrf||document.hidden||location.hash!=="#findPanel")return;
      for(const [name,old] of interrupted){
        const source=asked(name);
        if(old.session!==csrf||old.q!==words()||!wanted().includes(name)){interrupted.delete(name);continue}
        if(!source||source.state==="done"){interrupted.delete(name);continue}
        if(source.state!=="failed"||!ready(name))continue;
        interrupted.delete(name);
        input.dispatchEvent(new Event("sc-find-resume-"+name));
      }
    },0);
  }
  window.scFindConnection=live=>{
    if(!live){
      if(!disconnected)interrupted.clear();
      disconnected=true;
      wait();
      for(const name of wanted()){
        const source=asked(name);
        if(source&&["searching","failed"].includes(source.state))interrupted.set(name,source);
      }
    }else if(disconnected){
      disconnected=false;
      window.scFindLibraryRecovered?.();
      retryInterrupted();
    }
    paint();
  };
  // After a restart the same browser goes on under a new token (#10860). What was not finished under the
  // old one is interrupted: its answer no longer counts. It is asked again once, here or by its own script.
  window.scFindSessionMoved=(from,to)=>{
    if(!from||!to||from===to)return;
    for(const [name,old] of sources)if(old.session===from&&old.state!=="done"){
      const moved={...old,session:to,state:"failed"};
      sources.set(name,moved);interrupted.set(name,moved);
    }
    window.scFindLibraryMoved?.(from,to);
    if(!disconnected){window.scFindLibraryRecovered?.();retryInterrupted()}
    paint();
  };
  window.scFindNotInLibrary=()=>said=notInLibrary();
  window.scFindPaint=paint;
  window.scFindState=name=>asked(name)?.state||"";
  // A space at the end changes no words. SmartFind takes over a search that had just started by itself
  // for these words; pressing it again after that starts afresh.
  window.scFindKeep=(name,event)=>{
    const source=asked(name);
    if(!source||source.q!==words())return false;
    if(event?.type==="input")return true;
    if(!source.bySelf||source.state!=="searching"||!["sc-find-submit","sc-find-external"].includes(event?.type))return false;
    if(event.type==="sc-find-external")source.bySelf=false;
    return true;
  };
  window.scFindSource=(name,state,count=0)=>{
    if(state==="idle"){interrupted.delete(name);sources.delete(name);inFlight.get(name)?.abort();inFlight.delete(name)}
    else{wait();sources.set(name,{state,count,q:words(),session:csrf,bySelf});
      if(disconnected&&state!=="done")interrupted.set(name,sources.get(name));
      else if(state!=="failed")interrupted.delete(name);  // a new search takes the place of the interrupted one
      else if(interrupted.has(name))retryInterrupted()}
    paint();
  };
  // A request made with this signal ends when its words no longer count, which frees the host's one slot.
  window.scFindSignal=name=>{const request=new AbortController();inFlight.set(name,request);return request.signal};
  // The host runs one search of each kind at a time. Wait for a turn instead of failing.
  window.scFindTurn=async(error,job,current)=>{
    if(error?.status!==429||(job.turns=(job.turns||0)+1)>8)return false;
    const until=Date.now()+Math.max(1500,(error.retryAfter||0)*1000);
    while(current()&&Date.now()<until)await new Promise(done=>setTimeout(done,150));
    return current();
  };
  input.addEventListener("input",typed);
  input.addEventListener("compositionstart",()=>{composing=true;wait();paint()});
  input.addEventListener("compositionend",()=>{composing=false;typed()});
  input.addEventListener("sc-find-submit",()=>{wait();paint()});
  input.addEventListener("sc-find-source-off",paint);
  window.addEventListener("sc-rejoined",paint);
  paint();
})();
"""

# Find on a page that an update left open: search again without losing what holds it (#10860).
# A chosen file, a cast, a film on this device or an unfinished draft keeps an older page from
# refreshing. Its sign-in came back with the restart, limited to reading and searching
# (``portal_sign_ins.LIMITED_ROUTES``) until the page refreshes. Nobody joins again here.
KEPT_JS = r"""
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
