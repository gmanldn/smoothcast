"""Find search completion (#8909): an ARIA combobox over ``/api/find/suggest``."""

JS = r"""
(()=>{
  const input=$("findInput"),form=$("findForm");
  if(!input||!form||!input.parentNode)return;
  const list=document.createElement("ul"),note=document.createElement("p");
  list.id="findSuggest";list.className="find-suggest";list.hidden=true;
  list.setAttribute("role","listbox");list.setAttribute("aria-label","Search suggestions");
  note.className="sr-only";note.setAttribute("role","status");note.setAttribute("aria-live","polite");
  input.parentNode.append(list,note);
  input.setAttribute("role","combobox");input.setAttribute("aria-autocomplete","list");
  input.setAttribute("aria-controls",list.id);input.setAttribute("aria-expanded","false");
  const KINDS={film:"Film",show:"Show",artist:"Artist",album:"Album",song:"Song",book:"Book"};
  const SOURCES={library:"In a shared library",catalogue:"Seen before",wikidata:"Wikidata"};
  let rows=[],active=-1,generation=0,timers=[],requests=[],online=true,remoteShown=0,choosing=false;
  function cancel(){generation++;for(const timer of timers)clearTimeout(timer);for(const r of requests)r.abort();timers=[];requests=[]}
  function highlight(next){
    active=next;
    [...list.children].forEach((option,index)=>{
      option.setAttribute("aria-selected",String(index===active));
      if(index===active)option.scrollIntoView({block:"nearest"});
    });
    if(active<0)input.removeAttribute("aria-activedescendant");
    else input.setAttribute("aria-activedescendant","findSuggest"+active);
  }
  function close(){rows=[];list.replaceChildren();list.hidden=true;note.textContent="";input.setAttribute("aria-expanded","false");highlight(-1)}
  const identity=row=>row?row.title+"\n"+row.year:"";
  function show(next){
    const kept=identity(rows[active]);
    if(!next.length){close();return}
    rows=next;list.replaceChildren();
    rows.forEach((row,index)=>{
      const option=document.createElement("li"),title=document.createElement("strong"),meta=document.createElement("span");
      option.id="findSuggest"+index;option.setAttribute("role","option");
      title.textContent=row.title;meta.className="muted";
      meta.textContent=[KINDS[row.kind],row.year,SOURCES[row.source]].filter(Boolean).join(" - ");
      option.append(title,meta);option.addEventListener("click",()=>choose(index));
      list.append(option);
    });
    list.hidden=false;input.setAttribute("aria-expanded","true");
    highlight(rows.findIndex(row=>identity(row)===kept));
    const spoken=rows.length+(rows.length===1?" suggestion":" suggestions")+". Use the up and down arrows to choose.";
    if(note.textContent!==spoken)note.textContent=spoken;
  }
  function choose(index){
    const row=rows[index];if(!row)return;
    cancel();close();choosing=true;
    // "Title: Subtitle" would read as library filter syntax and skip the online providers.
    input.value=row.title.replace(/:(?=\s|$)/g,"");
    input.dispatchEvent(new Event("input"));
    choosing=false;form.requestSubmit();
  }
  async function ask(typed,remote){
    const mine=generation,session=csrf,request=new AbortController();requests.push(request);
    try{
      const response=await fetch("/api/find/suggest",{method:"POST",credentials:"same-origin",signal:request.signal,
        headers:{"Content-Type":"application/json","X-CSRF-Token":session,...clientHeaders},body:JSON.stringify({q:typed,online:remote})});
      if(!response.ok)return;
      const data=await response.json();
      if(mine!==generation||session!==csrf||input.value.trim()!==typed)return;
      online=data.online===true;
      if(remote)remoteShown=mine;else if(remoteShown===mine)return;
      show(Array.isArray(data.suggestions)?data.suggestions:[]);
    }catch(_){}  // Suggestions are optional; the normal search reports its own errors.
  }
  function schedule(){
    cancel();highlight(-1);
    const typed=input.value.trim();
    if(typed.length<2||!csrf||(stalePage&&!globalThis.scKeptPage?.())){close();return}
    timers.push(setTimeout(()=>ask(typed,false),150));
    if(typed.length>=3)timers.push(setTimeout(()=>{if(online)ask(typed,true)},320));
  }
  input.addEventListener("input",event=>{if(!choosing&&!event.isComposing&&document.activeElement===input)schedule();else if(!choosing){cancel();close()}});
  input.addEventListener("compositionend",schedule);
  input.addEventListener("keydown",event=>{
    if(event.isComposing)return;
    if(list.hidden){
      if(event.key==="Escape")cancel();
      else if(event.key==="ArrowDown"&&input.value.trim()){event.preventDefault();schedule()}
      return;
    }
    if(event.key==="ArrowDown"||event.key==="ArrowUp"){
      event.preventDefault();
      // One extra stop (-1) returns to the typed text.
      const step=event.key==="ArrowDown"?1:-1;
      highlight((active+1+step+rows.length+1)%(rows.length+1)-1);
    }else if(event.key==="Escape"){event.preventDefault();event.stopPropagation();cancel();close()}
    else if(event.key==="Enter"&&active>=0){event.preventDefault();choose(active)}
    else if(event.key==="Enter"||event.key==="Tab"){cancel();close()}
  });
  list.addEventListener("mousedown",event=>event.preventDefault());  // keep focus in the box
  input.addEventListener("blur",()=>{cancel();close()});
  input.addEventListener("sc-find-submit",()=>{cancel();close()});
})();
"""
