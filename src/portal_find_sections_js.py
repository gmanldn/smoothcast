"""Find: one order for the results, and a short first set of each with Show more (#10772).

The order on the page is the shared libraries, magnet videos, YouTube, music, then books.
The magnet and title scripts ask here where a kind belongs. Each list starts with a few
rows, and every group in it with a share of them, so many films never hide a series. Show
more reveals rows already fetched, and a row once shown is not hidden again.
"""

JS = r"""
(()=>{
  const input=$("findInput"),pane=$("findPanel"),magnets=$("magnetResults"),music=$("findMusicResults"),books=$("findBooksResults"),library=$("findResults");
  if(!input||!pane||!magnets||!music||!books||!library||typeof MutationObserver!=="function")return;
  const FIRST=10,SHARE=3,STEP=20,MOST=50,EXTRA="[data-kind=book],[data-kind=audiobook],[data-kind=video],[data-available]";
  const lists=[magnets,music,books],titles=[$("findMusicTitles"),$("findBooksTitles")];
  window.scFindHome=kind=>kind==="music"?music:kind==="book"?books:magnets;
  window.scFindWorkHome=kind=>kind==="music"?titles[0]:kind==="book"||kind==="audiobook"?titles[1]:null;
  window.scFindAll=selector=>lists.flatMap(list=>[...list.querySelectorAll(selector)]);
  window.scFindWorks=selector=>titles.flatMap(box=>[...box.querySelectorAll(selector)]);
  window.scFindClear=()=>{for(const box of [music,books,...titles])box.replaceChildren();sections()};
  // One entry for each list that can be long: how many rows it shows, and which were already on screen.
  const units=new Map();
  function limit(name,groups,place,noun){
    const rows=groups.flat();let unit=units.get(name);
    if(!unit){
      const box=document.createElement("div"),button=document.createElement("button"),end=document.createElement("p");
      box.className="find-more";button.type="button";button.className="secondary";button.dataset.more=name;end.className="field-hint";
      box.append(button,end);
      unit={box,button,end,words:null};units.set(name,unit);
      button.addEventListener("click",()=>{
        const next=unit.hidden[0];
        unit.size=unit.rows-unit.hidden.length+STEP;sections();input.dispatchEvent(new Event("sc-find-shown"));
        // The button goes when nothing is left: move on to the first new row instead of losing the place.
        if(button.hidden&&next)next.querySelector("button:not([disabled]),input:not([hidden]),summary,a[href]")?.focus({preventScroll:true});
      });
    }
    const words=input.value.trim();
    if(unit.words!==words){unit.words=words;unit.size=FIRST;unit.seen=new Set()}
    const key=row=>row.dataset.findAnchor||"",keep=new Set(rows.filter(row=>unit.seen.has(key(row))||
      row.contains(document.activeElement)||row.querySelector(".find-pick:checked")));
    for(const group of groups)for(const row of group.slice(0,SHARE))keep.add(row);
    for(const row of rows){if(keep.size>=unit.size)break;keep.add(row)}
    for(const row of rows){row.classList.toggle("find-later",!keep.has(row));if(keep.has(row))unit.seen.add(key(row))}
    unit.rows=rows.length;unit.hidden=rows.filter(row=>!keep.has(row));
    const left=unit.hidden.length;
    unit.button.hidden=!left;unit.end.hidden=Boolean(left)||rows.length<=FIRST;unit.box.hidden=unit.button.hidden&&unit.end.hidden;
    unit.button.textContent="Show "+Math.min(STEP,left)+" more "+noun;
    unit.end.textContent=name==="magnet"&&rows.length>=MOST?"That is the most SmoothCast lists for one search; refine the words to see others.":"End of results.";
    if(!unit.box.isConnected&&!unit.box.hidden)place(unit.box);
  }
  const shown=node=>!node.hidden;
  // A heading goes with its rows: no "Films (24)" above nothing.
  function headings(nodes){for(const node of nodes){const rows=[...node.querySelectorAll(".queue-item")];node.classList.toggle("find-later",rows.length>0&&rows.every(row=>row.classList.contains("find-later")))}}
  function rowsOf(list){return [...list.querySelectorAll(".find-group")].filter(group=>shown(group)&&group.dataset.kind!=="related").map(group=>[...group.querySelectorAll(".queue-item")])}
  function sections(){
    const arriving=pane.querySelector(".find-progress-results:not([hidden])");
    limit("magnet",[arriving?[...arriving.children].filter(shown):[],...rowsOf(magnets)],box=>magnets.after(box),"magnet videos");
    limit("music",rowsOf(music),box=>music.after(box),"music results");
    limit("book",rowsOf(books),box=>books.after(box),"books");
    for(const list of lists){headings(list.querySelectorAll(".find-season"));headings([...list.querySelectorAll(".find-group")].filter(group=>group.dataset.kind!=="related"))}
    for(const group of pane.querySelectorAll(".find-work-group")){
      const list=group.querySelector("ul");
      limit("titles:"+group.dataset.kind,[[...list.querySelectorAll(".queue-item")]],box=>list.after(box),"titles");
    }
    // A show, an album or a playlist that was opened is listed whole; a search of the libraries starts short.
    const q=input.value.trim(),searched=q&&!/[\w-]+:(?=\S)/.test(q)&&!library.querySelector(".season-head");
    limit("library",[searched?[...library.querySelectorAll(".queue-item")]:[]],box=>library.after(box),"library results");
    for(const list of library.querySelectorAll("ul.find-list")){
      const rows=[...list.children],none=Boolean(searched)&&rows.length>0&&rows.every(row=>row.classList.contains("find-later"));
      list.classList.toggle("find-later",none);
      if(list.previousElementSibling?.tagName==="H3")list.previousElementSibling.classList.toggle("find-later",none);
    }
    const over=globalThis.scFindState?.("magnet")==="done";
    for(const [panel,list,box,line] of [[$("findMusicPanel"),music,titles[0],$("findMusicNone")],[$("findBooksPanel"),books,titles[1],$("findBooksNone")]]){
      const found=[...list.children,...box.children].some(shown);
      // One short line when the sources were asked and had nothing; not while they are still being asked.
      line.hidden=found||!over||!box.querySelector(".find-work-group[data-blank='true']");
      panel.hidden=!found&&line.hidden;
    }
  }
  window.scFindSections=sections;
  window.scFindShort=()=>["magnet","music","book"].some(name=>units.get(name)?.hidden?.length);
  // The chosen rows' bar follows the last list, so it stays in reach below every one of them.
  window.scFindBarHome=()=>$("findBooksPanel");
  // On a phone the less used filters wait behind More; one that is on stays in sight.
  const chips=$("findChips"),more=$("findMoreKinds");
  if(chips&&more){
    const open=on=>{chips.toggleAttribute("data-all",on);more.setAttribute("aria-expanded",String(on));more.textContent=on?"Fewer filters":"More filters"};
    more.addEventListener("click",()=>open(more.getAttribute("aria-expanded")!=="true"));
    // Switching one off must not hide the button that was just pressed.
    chips.addEventListener("click",event=>{if(event.target.closest?.(EXTRA))open(true)});
  }
  // What the words were taken for, and how to change it, sits behind the information button.
  const pop=$("findInfoPop"),kind=pane.querySelector(".find-kind"),hint=$("smartFindHint");
  if(pop&&kind&&hint)pop.insertBefore(kind,hint);
  // One short line when results can be found but not downloaded; the long reason is behind Why?
  const note=$("findDownloadNote"),why=$("findDownloadWhy"),text=$("findDownloadText"),reasons={magnet:$("magnetAvailability"),youtube:$("youtubeAvailability")};
  function downloadNote(){
    const can=linkCapabilities,missing=[];
    if(can.magnet_search&&!can.magnet)missing.push("magnet");
    if((can.youtube_search??can.youtube)&&!can.youtube&&!can.youtube_playback)missing.push("youtube");
    const preparing=missing.includes("magnet")&&globalThis.linkIsPreparing?.("magnet")===true;
    const names=missing.map(name=>name==="magnet"?"Magnets":"YouTube videos").join(" and ");
    const next=preparing?"Getting magnet downloads ready…":names?names+" can be found but not downloaded here yet.":"";
    if(text.textContent!==next)text.textContent=next;
    note.hidden=!next;why.hidden=preparing;why.dataset.reason=missing[0]||"";
  }
  if(note&&why&&text&&reasons.magnet&&reasons.youtube){
    why.addEventListener("click",event=>{
      event.stopPropagation();  // a click outside the pop-over closes it
      if(pop?.hidden)$("findInfo")?.click();
      const reason=reasons[why.dataset.reason];
      if(reason){reason.tabIndex=-1;reason.focus()}
    });
    const watch=new MutationObserver(downloadNote);
    for(const reason of Object.values(reasons))watch.observe(reason,{attributes:true,attributeFilter:["hidden"],childList:true,characterData:true,subtree:true});
    downloadNote();
  }
  sections();
})();
"""
