"""Find online sources (#10133): which ones SmartFind asks, and each pill's live state.

A pill always searches its source now, as before. Whether SmartFind includes a
source is chosen with the checkboxes in the info popover and remembered in this
browser only. Tapping the pill of an excluded source includes it again.
"""

JS = r"""
(()=>{
  const input=$("findInput"),group=$("findSourcePills");
  if(!input||!group)return;
  const KEY="sc_find_sources_off",NAMES=["magnet","youtube"];
  let off=new Set();
  try{const saved=JSON.parse(localStorage.getItem(KEY)||"[]");if(Array.isArray(saved))off=new Set(saved.filter(name=>NAMES.includes(name)))}catch(_){}
  const save=()=>{try{localStorage.setItem(KEY,JSON.stringify([...off]))}catch(_){}};
  const sources={
    magnet:{label:"Magnet",pill:$("magnetSearch"),box:$("findUseMagnet"),panel:$("magnetResultsPanel"),out:$("magnetResults"),status:$("magnetSearchStatus"),avail:$("magnetAvailability")},
    youtube:{label:"YouTube",pill:$("youtubeSearch"),box:$("findUseYoutube"),panel:$("youtubeResultsPanel"),out:$("youtubeResults"),status:$("youtubeSearchStatus"),avail:$("youtubeAvailability")}};
  // The search scripts ask this before any request leaves the page.
  window.findSourceOff=name=>off.has(name);
  const ready=name=>name==="youtube"?!!(linkCapabilities.youtube_search??linkCapabilities.youtube):!!linkCapabilities.magnet_search;
  function paint(){
    for(const name of NAMES){
      const source=sources[name],pill=source.pill;
      if(!pill)continue;
      const on=!off.has(name),shown=source.panel&&!source.panel.hidden;
      // Music and books found as magnets are listed below YouTube, and still count here.
      const rows=shown&&source.out?(name==="magnet"&&globalThis.scFindAll?.("li.queue-item")||source.out.querySelectorAll("li.queue-item")).length:0;
      const text=source.status?.textContent||"";
      let state="idle",note="",tip="Search "+source.label+" now. SmartFind includes it.";
      if(!on){state="off";tip="SmartFind skips "+source.label+". Select to include it again and search it now."}
      else if(source.avail&&!source.avail.hidden&&!ready(name)){state="unavailable";note="unavailable";tip=source.avail.textContent||"Unavailable."}
      else if(rows){state="results";note=String(rows);tip=rows+(rows===1?" result":" results")+" showing. Select to search "+source.label+" again."}
      else if(shown&&/^(Searching|Waiting|Loading)|searching again/i.test(text)){state="searching";note="…";tip="Searching "+source.label+"…"}
      pill.setAttribute("aria-pressed",String(on));
      pill.dataset.state=state;
      if(note)pill.dataset.note=note;else delete pill.dataset.note;
      pill.title=tip;
      if(source.box)source.box.checked=on;
    }
  }
  let queued=false;
  const schedule=()=>{if(queued)return;queued=true;queueMicrotask(()=>{queued=false;paint()})};
  const watch=(node,options)=>{if(node&&typeof MutationObserver==="function")new MutationObserver(schedule).observe(node,options)};
  for(const name of NAMES){
    const source=sources[name];
    watch(source.out,{childList:true,subtree:true});
    watch(source.status,{childList:true,characterData:true,subtree:true});
    watch(source.panel,{attributes:true,attributeFilter:["hidden"]});
    watch(source.avail,{attributes:true,attributeFilter:["hidden"],childList:true,characterData:true,subtree:true});
    source.box?.addEventListener("change",()=>{
      if(source.box.checked){
        off.delete(name);save();
        // A source switched back on joins a search already under way; otherwise it waits for SmartFind.
        const committed=NAMES.some(other=>other!==name&&sources[other].panel&&!sources[other].panel.hidden);
        if(committed&&input.value.trim().length>=3)source.pill?.click();
      }else{
        off.add(name);save();
        input.dispatchEvent(new CustomEvent("sc-find-source-off",{detail:name}));
      }
      paint();
    });
  }
  // Capture on the group: tapping an excluded source's pill includes it before its own handler searches.
  group.addEventListener("click",event=>{
    const pill=event.target instanceof Element?event.target.closest("button"):null;
    const name=NAMES.find(key=>sources[key].pill===pill);
    if(name&&off.has(name)){off.delete(name);save();paint()}
  },true);
  paint();
})();
"""
