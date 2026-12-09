"""Browser Media pane for the room dashboard (#2093).

One pool of everything the room knows about, split into Video, Music, Pictures
and Other. Self-hosted markup and script, no external assets, text only through
``textContent``. Reads ``/api/pool`` while the pane is visible, keeps a page per
category so switching is instant, and never plays or downloads anything without
an explicit press. Unavailable rows are dimmed and always say why in words.
"""
from __future__ import annotations


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<style>
#mediaPanel #smartUploadBox{display:grid;gap:var(--sc-space-sm);padding:var(--sc-space-md,12px);margin:var(--sc-space-sm) 0;border:1px solid var(--accent);border-radius:var(--sc-radius-md);background:var(--input);min-width:0}
#mediaPanel #smartUploadBox h3,#mediaPanel #smartUploadBox p{margin:0;overflow-wrap:anywhere}
#mediaPanel #smartUploadBox .smart-upload-actions{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm)}
#mediaPanel #smartUploadBox button,#mediaPanel #smartUploadFiles{min-height:44px;min-width:44px;max-width:100%;box-sizing:border-box}
#mediaPanel #smartUploadFiles{flex:1 1 14rem;width:100%;margin:0}
#mediaPanel #smartUploadProgress{width:100%;height:8px;accent-color:var(--accent)}
#mediaPanel #smartUploadBox [hidden]{display:none!important}
#mediaPanel .media-nodes{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0}
#mediaPanel .media-nodes:empty{display:none}
#mediaPanel .media-node{display:flex;align-items:center;gap:8px;padding:7px 12px;border:var(--hair);border-radius:var(--sc-radius-pill);background:var(--input);font-size:.84rem;min-width:0}
#mediaPanel .media-node strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:14rem}
#mediaPanel .media-node span{color:var(--muted);white-space:nowrap}
#mediaPanel .media-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--ok)}
#mediaPanel .media-node.away .media-dot{background:transparent;border:2px solid var(--dim)}
#mediaPanel .media-bar{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0 var(--sc-space-xs)}
@media(min-width:760px){#mediaPanel .media-bar{grid-template-columns:auto minmax(0,1fr);align-items:center}}
#mediaPanel .media-tabs{display:flex;gap:2px;padding:4px;border:var(--hair);border-radius:var(--sc-radius-md);background:var(--input);overflow-x:auto;scrollbar-width:none}
#mediaPanel .media-tabs button{flex:1 0 auto;display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:0 14px;border:0;border-radius:var(--sc-radius-sm);background:transparent;color:var(--muted);font-weight:650;white-space:nowrap}
#mediaPanel .media-tabs button[aria-selected="true"]{background:var(--accent);color:var(--on-accent)}
#mediaPanel .media-tabs .n{font-size:.74rem;font-variant-numeric:tabular-nums;padding:1px 7px;border-radius:var(--sc-radius-pill);background:var(--tint)}
#mediaPanel .media-tabs button[aria-selected="true"] .n{background:transparent;box-shadow:inset 0 0 0 1px currentColor}
@media(max-width:480px){#mediaPanel .media-tabs button{padding:0 8px;gap:5px;font-size:.88rem}}
#mediaPanel #mediaSearch{min-height:48px;margin:0}
#mediaPanel .media-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));gap:var(--sc-space-sm);align-items:end;margin:var(--sc-space-sm) 0}
#mediaPanel .media-filters label{display:grid;gap:var(--sc-space-xs);min-width:0;font-size:.78rem;color:var(--muted)}
#mediaPanel .media-filters select{width:100%;min-height:44px;margin:0}
#mediaPanel .media-columns,#mediaPanel .media-item{display:grid;grid-template-columns:minmax(0,2.5fr) minmax(0,.7fr) minmax(0,.7fr) minmax(0,1.1fr) minmax(0,1.25fr) minmax(0,1.35fr);gap:8px;align-items:center}
#mediaPanel .media-columns{padding:8px;color:var(--muted);font-size:.76rem;font-weight:650;border-bottom:var(--hair)}
#mediaPanel #mediaList{margin:0;padding:0;list-style:none}
#mediaPanel .media-item{padding:6px 8px;border-bottom:var(--hair);min-width:0;background:var(--input);font-size:.84rem}
#mediaPanel .media-item:hover,#mediaPanel .media-item:focus-within{background:var(--tint)}
#mediaPanel .media-title{display:flex;align-items:center;gap:8px;min-width:0}
#mediaPanel .media-title>div{min-width:0}
#mediaPanel .media-glyph{flex:none;display:grid;place-items:center;width:28px;height:28px;border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
#mediaPanel .media-glyph svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#mediaPanel .media-item strong{display:block;font-size:.88rem;line-height:1.3;overflow-wrap:anywhere}
#mediaPanel .media-meta,#mediaPanel .media-cell,#mediaPanel .media-state{font-size:.78rem;color:var(--muted);overflow-wrap:anywhere}
#mediaPanel .media-cell{font-variant-numeric:tabular-nums}
#mediaPanel .media-action{min-width:0;text-align:right}
#mediaPanel .media-item button,#mediaPanel .media-ask button{min-height:44px;min-width:44px;padding:6px 8px;font-size:.78rem;max-width:100%;white-space:normal;overflow-wrap:anywhere}
#mediaPanel .media-item.away{background:transparent}
#mediaPanel .media-item.away .media-glyph{background:var(--tint);color:var(--dim)}
#mediaPanel .media-item.back{border-left:2px solid var(--accent)}
#mediaPanel .media-label{display:none}
@media(max-width:850px){
#mediaPanel .media-columns{display:none}
#mediaPanel .media-item{grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:4px 8px;padding:8px}
#mediaPanel .media-title,#mediaPanel .media-state{grid-column:1/-1}
#mediaPanel .media-label{display:inline}
#mediaPanel .media-action{text-align:left;grid-column:1/-1}
}
#mediaPanel .media-ask{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 16px;margin:10px 0 0;border:1px solid var(--accent);border-radius:var(--r-md);background:color-mix(in srgb,var(--accent) 10%,transparent)}
#mediaPanel .media-ask p{margin:0;color:var(--text)}
#mediaPanel .media-ask div{display:flex;gap:8px}
#mediaPanel #mediaMore{display:block;margin:14px auto 0}
#mediaPanel #mediaBrowseFolders{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
@media(prefers-reduced-motion:no-preference){#mediaPanel .media-item{animation:mediain .18s ease-out both}}
@keyframes mediain{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
</style>
<section id="mediaPanel" aria-labelledby="mediaHeading"><div class="room-heading"><h2 id="mediaHeading" tabindex="-1">Media</h2><span id="mediaTotal" class="muted" title="Known media across the room; availability depends on the computers holding it."></span></div>
<p class="section-desc">Shared libraries and upload history across your mesh. <a id="mediaBrowseFolders" href="#libraries" title="Open the shared library folder browser in Find.">Browse by folder</a></p>
<div id="smartUploadBox" role="region" aria-labelledby="smartUploadHeading"><h3 id="smartUploadHeading">Smart Upload</h3>
<p class="field-hint">Select or drop video and audio files. Verify and store on this SmoothCast computer without changing the queue or TV.</p>
<div class="smart-upload-actions"><input id="smartUploadFiles" type="file" multiple accept=".mp4,.m4v,.mkv,.mov,.avi,.webm,.ts,.mpeg,.mpg,.wmv,.mp3,.aac,.m4a,.flac,.ogg,.opus,.wav,.aiff,.aif" aria-label="Choose media files for Smart Upload" title="Choose files for verified storage without playback.">
<button type="button" id="smartUploadStart" disabled title="Identify, transfer and verify the selected media without queueing or casting.">Smart Upload</button>
<button type="button" id="smartUploadPause" class="secondary" hidden title="Pause this transfer; resume from the saved position on the SmoothCast computer.">Pause</button>
<button type="button" id="smartUploadForget" class="secondary" hidden title="Forget this selection; unfinished files on the SmoothCast computer may be kept temporarily.">Forget selection</button></div>
<progress id="smartUploadProgress" max="100" value="0" aria-label="Smart Upload received percentage"></progress>
<p id="smartUploadStatus" class="field-hint" role="status" aria-live="polite">Choose video or audio files to store without playing.</p></div>
<div id="mediaAsks" aria-live="polite"></div>
<div id="mediaNodes" class="media-nodes" role="list" aria-label="Computers sharing media"></div>
<div class="media-bar"><div class="media-tabs" role="tablist" aria-label="Media type">
<button type="button" role="tab" id="mediaTabVideo" title="Show films and videos matching the current catalogue search." data-kind="video" aria-selected="true" aria-controls="mediaList">Video <span class="n" id="mediaCountVideo">0</span></button>
<button type="button" role="tab" id="mediaTabMusic" title="Show music matching the current catalogue search." data-kind="music" aria-selected="false" aria-controls="mediaList" tabindex="-1">Music <span class="n" id="mediaCountMusic">0</span></button>
<button type="button" role="tab" id="mediaTabPictures" title="Show known picture uploads matching the current search." data-kind="pictures" aria-selected="false" aria-controls="mediaList" tabindex="-1">Pictures <span class="n" id="mediaCountPictures">0</span></button>
<button type="button" role="tab" id="mediaTabOther" title="Show other known media matching the current search." data-kind="other" aria-selected="false" aria-controls="mediaList" tabindex="-1">Other <span class="n" id="mediaCountOther">0</span></button>
</div><input id="mediaSearch" type="search" placeholder="Search media by title" aria-label="Filter media by title" title="Search the catalogue by title across media types; counts update to match." autocomplete="off" maxlength="80" enterkeyhint="search"></div>
<div class="media-filters">
<label>Sort loaded files<select id="mediaSort" title="Sort files already loaded in this list. Show more to include additional files."><option value="title">Title A–Z</option><option value="title-desc">Title Z–A</option><option value="size-desc">Largest first</option><option value="size">Smallest first</option><option value="duration-desc">Longest first</option><option value="duration">Shortest first</option><option value="from">Source A–Z</option></select></label>
<label>Availability<select id="mediaAvailability" title="Filter loaded files by current availability or transfer state."><option value="all">All states</option><option value="ready">Available now</option><option value="unavailable">Unavailable</option><option value="receiving">Receiving</option></select></label>
<label>Source<select id="mediaSource" title="Filter loaded files by uploads or shared library sources."><option value="all">All sources</option><option value="shared">Uploads</option><option value="library">Shared libraries</option></select></label>
</div>
<p id="mediaStatus" class="field-hint" role="status" aria-live="polite">Open this pane to load the pool.</p>
<div class="media-columns" aria-hidden="true"><span>Title</span><span>Size</span><span>Duration</span><span>Source</span><span>Availability</span><span>Action</span></div>
<ul id="mediaList" role="tabpanel" aria-labelledby="mediaTabVideo" tabindex="-1"></ul>
<button id="mediaMore" class="secondary" type="button" hidden title="Load the next page without clearing the current list or filters.">Show more</button>
<template id="mediaGlyphVideo"><svg viewBox="0 0 24 24" focusable="false"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="m10 9 5 3-5 3z"/></svg></template><template id="mediaGlyphMusic"><svg viewBox="0 0 24 24" focusable="false"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg></template><template id="mediaGlyphPictures"><svg viewBox="0 0 24 24" focusable="false"><rect x="3" y="5" width="18" height="14" rx="3"/><circle cx="9" cy="10" r="1.6"/><path d="m4 17 5-4 4 3 3-2 4 3"/></svg></template><template id="mediaGlyphOther"><svg viewBox="0 0 24 24" focusable="false"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/></svg></template>
<details class="help"><summary>What do the dimmed items mean?</summary><div class="help-body"><p>A dimmed item is known to the room but cannot play right now. Either the computer that holds it is away, the upload never finished, or the file is no longer stored on this computer.</p><p><strong>Ask again</strong> sends a request to the person who shared it; they see it in their browser the next time they are in the room, and nothing is taken from their device without them choosing the file. <strong>Request when back</strong> marks a library item so it stands out, ready to pull, when its computer returns. SmoothCast never downloads in the background.</p><p>Shared libraries hold video and music today, so Pictures and Other fill only when something of that kind has been shared.</p></div></details>
</section>
<script>
(function(){
  const panel=document.getElementById("mediaPanel"),dash=document.getElementById("dashboard");
  if(!panel||!dash)return;
  const $=id=>document.getElementById(id);
  const list=$("mediaList"),status=$("mediaStatus"),more=$("mediaMore"),search=$("mediaSearch");
  const tabs=[...panel.querySelectorAll(".media-tabs button")];
  const KINDS=["video","music","pictures","other"];
  const EMPTY={video:"No video in the pool yet. Share a library folder or upload a film.",
    music:"No music in the pool yet. Share a library folder or upload a track.",
    pictures:"No pictures in the pool. Shared libraries hold video and music today.",
    other:"Nothing else in the pool."};
  const pages=new Map();let kind="video",picked=false,query="",request=null,generation=0,timer=null,typing=null;
  const sort=$("mediaSort"),availability=$("mediaAvailability"),source=$("mediaSource");
  let loaded=[],loadedKey="";
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const visible=()=>!dash.hidden&&dash.getAttribute("data-room-blade")==="mediaPanel";
  const size=n=>!Number.isFinite(n)||n<=0?"":n>=1073741824?(n/1073741824).toFixed(1)+" GB":n>=1048576?(n/1048576).toFixed(0)+" MB":Math.max(1,Math.round(n/1024))+" KB";
  const length=s=>{if(!Number.isFinite(s)||s<=0)return "";s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+" h "+m+" min":m?m+" min":s+" s"};
  const say=text=>{if(status.textContent!==text)status.textContent=text};
  function glyph(name){
    const box=el("span","media-glyph");box.setAttribute("aria-hidden","true");
    const source=$("mediaGlyph"+name.charAt(0).toUpperCase()+name.slice(1))||$("mediaGlyphOther");
    box.append(source.content.cloneNode(true));return box;
  }
  async function act(button,body,done){
    if(button.disabled)return;
    button.disabled=true;const session=csrf;
    try{
      const d=await post("/api/pool",body);
      if(csrf!==session)return;
      say(d.message||"Done.");done&&done(d);load(false);
    }catch(error){if(csrf===session){say(error.message||"That did not work. Try again.");button.disabled=false}}
  }
  function chooseResendFile(){
    // The compact Queue hides its idle picker; use the same guarded action as Add To Queue.
    location.hash="#uploadCard";
    if(chooseQueueUpload())$("videoFile").click();
  }
  function action(item){
    const b=el("button","tiny secondary");b.type="button";
    if(item.source==="shared"){
      if(item.state==="ready"){
        b.className="tiny";b.textContent="Add to Up Next";b.title="Add this available upload to the waiting queue without replacing current playback.";b.setAttribute("aria-label","Add "+item.title+" to Up Next");
        b.addEventListener("click",()=>act(b,{action:"play",id:item.id},()=>{b.textContent="Added"}));
      }else if(item.state==="receiving"){return null}
      else if(item.mine){
        b.textContent="Send it again";b.title="Open file selection to resend this missing upload; nothing is read until you choose a file.";b.setAttribute("aria-label","Choose "+item.title+" on this device to send it again");
        b.addEventListener("click",chooseResendFile);
      }else{
        b.textContent=item.asked_by?"Asked · ask again":"Ask "+item.from+" again";b.title="Ask the original sharer to choose and resend the missing file.";
        b.setAttribute("aria-label","Ask "+item.from+" to send "+item.title+" again");
        b.addEventListener("click",()=>act(b,{action:"ask",id:item.id}));
      }
      return b;
    }
    if(item.state==="ready"){
      b.className="tiny";b.textContent=item.wanted_by&&!item.local?"Back online · pull now":"Add to Up Next";b.title="Request this library file for Up Next; a remote copy may need to transfer first.";
      b.setAttribute("aria-label","Add "+item.title+" to Up Next");
      b.addEventListener("click",async()=>{
        if(b.disabled)return;
        b.disabled=true;say("Submitting request…");const session=csrf;
        try{
          const d=await post("/api/action",{action:"queue_add_key",key:item.id,queue_revision:queueRevision,
            queue_command_id:"mp"+Date.now().toString(36)+"-"+(++queueCommandSeq).toString(36)});
          if(csrf!==session)return;
          // A copy from another computer may still be transferring; this is not queue confirmation.
          say(d.message||"Request accepted; check Up Next for confirmation.");
          b.textContent=d.message==="Added to the queue."?"Added":"Requested";
          if(item.wanted_by)post("/api/pool",{action:"unwant",id:item.id}).catch(()=>{});
        }catch(error){if(csrf===session){say(error.message||"That did not work. Try again.");b.disabled=false}}
      });
      return b;
    }
    if(item.wanted_by){
      b.textContent="Requested · cancel";b.title="Remove your pending request without removing the media from its library.";b.setAttribute("aria-label","Cancel the request for "+item.title);
      b.addEventListener("click",()=>act(b,{action:"unwant",id:item.id}));
    }else{
      b.textContent="Request when back";b.title="Mark this file for attention when its source returns; does not start a background download.";b.setAttribute("aria-label","Request "+item.title+" when "+item.from+" is back");
      b.addEventListener("click",()=>act(b,{action:"want",id:item.id}));
    }
    return b;
  }
  function cell(label,value,cls="media-cell"){
    const node=el("span",cls);
    node.setAttribute("aria-label",label+": "+value);node.title=label+": "+value;
    node.append(el("span","media-label",label+": "),document.createTextNode(value));
    return node;
  }
  function detailRow(item){
    const playable=item.state==="ready";
    const row=el("li","media-item"+(playable?"":" away")+(playable&&item.wanted_by&&!item.local?" back":""));
    const title=el("div","media-title"),words=el("div");
    words.append(el("strong","",item.title));
    if(item.credit)words.append(el("span","media-meta",item.credit));
    title.append(glyph(item.kind),words);
    const from=item.source==="shared"?"From "+item.from+(item.from_here&&!playable?" · here now":""):item.from+(item.copies>1?" · "+item.copies+" copies":"");
    row.append(title,cell("Size",size(item.size)||"Unknown"),cell("Duration",length(item.duration)||"Unknown"),cell("Source",from||"Unknown"));
    const foot=el("div","media-action");
    const note=item.wanted_by&&playable&&!item.local?"Back online · requested by "+item.wanted_by:
      item.wanted_by?"Requested by "+item.wanted_by+" · waiting for "+item.from:
      item.asked_by?item.note+" · asked for by "+item.asked_by:item.note;
    row.append(cell("Availability",(playable?"":item.state==="receiving"?"Receiving · ":"Unavailable · ")+note,"media-state"));
    const button=action(item);if(button)foot.append(button);
    row.append(foot);return row;
  }
  function visibleRows(){
    const state=availability.value,origin=source.value,order=sort.value;
    const [field,direction]=order.split("-");
    const descending=direction==="desc";
    const numeric=field==="size"||field==="duration";
    const byTitle=(a,b)=>String(a.title||"").localeCompare(String(b.title||""),undefined,{numeric:true,sensitivity:"base"});
    return loaded.filter(item=>(origin==="all"||item.source===origin)&&
      (state==="all"||(state==="unavailable"?item.state!=="ready":item.state===state))).sort((a,b)=>{
      const av=a[field],bv=b[field];
      if(numeric){
        const ak=Number.isFinite(av)&&av>0,bk=Number.isFinite(bv)&&bv>0;
        if(ak!==bk)return ak?-1:1;
        if(ak&&av!==bv)return descending?bv-av:av-bv;
      }else{
        const comparison=field==="title"?byTitle(a,b):String(av||"").localeCompare(String(bv||""),undefined,{sensitivity:"base"});
        if(comparison)return descending?-comparison:comparison;
      }
      return byTitle(a,b)||String(a.id).localeCompare(String(b.id));
    });
  }
  function renderRows(){
    const rows=visibleRows(),filtered=availability.value!=="all"||source.value!=="all";
    const signature=JSON.stringify([loadedKey,rows]);
    if(list.dataset.sig!==signature){
      const fragment=document.createDocumentFragment();
      for(const item of rows)fragment.append(detailRow(item));
      if(!rows.length)fragment.append(el("li","empty",filtered?"No loaded files match these filters.":query?"Nothing in "+kind+" matches “"+query+"”.":EMPTY[kind]));
      list.replaceChildren(fragment);list.dataset.sig=signature;
    }
    const away=rows.filter(item=>item.state!=="ready").length;
    say(rows.length.toLocaleString()+" shown of "+loaded.length.toLocaleString()+" loaded"+(away?" · "+away+" unavailable right now":"")+(more.hidden?"":" · Show more to include additional files"));
  }
  function renderAsks(asks){
    const box=$("mediaAsks"),signature=JSON.stringify(asks);
    if(box.dataset.sig===signature)return;
    box.dataset.sig=signature;
    box.replaceChildren(...asks.map(ask=>{
      const row=el("div","media-ask");
      row.append(el("p","",ask.by+" would like “"+ask.title+"” again. Choose the file on this device to send it."));
      const buttons=el("div"),send=el("button","tiny","Choose the file"),no=el("button","tiny secondary","Not now");
      send.type=no.type="button";send.title="Open file selection to respond to this request.";no.title="Dismiss this request without sending a file.";
      send.addEventListener("click",chooseResendFile);
      no.addEventListener("click",()=>act(no,{action:"dismiss",id:ask.id}));
      buttons.append(send,no);row.append(buttons);return row;
    }));
  }
  function renderNodes(nodes){
    const box=$("mediaNodes"),signature=JSON.stringify(nodes);
    if(box.dataset.sig===signature)return;
    box.dataset.sig=signature;
    box.replaceChildren(...nodes.map(node=>{
      const chip=el("div","media-node"+(node.online?"":" away"));chip.setAttribute("role","listitem");
      chip.title=node.folders&&node.folders.length?"Shared folders: "+node.folders.join(", "):"No shared folders";
      const dot=el("span","media-dot");dot.setAttribute("aria-hidden","true");
      chip.append(dot,el("strong","",node.name),el("span","",node.files.toLocaleString()+(node.files===1?" file":" files")+(node.online?"":" · away")));
      return chip;
    }));
  }
  function render(page,append){
    for(const [key,id] of [["video","mediaCountVideo"],["music","mediaCountMusic"],["pictures","mediaCountPictures"],["other","mediaCountOther"]]){
      const text=(page.counts[key]||0).toLocaleString();if($(id).textContent!==text)$(id).textContent=text;
    }
    const total=Object.values(page.counts).reduce((a,b)=>a+b,0);
    // Until the user picks a tab, open on the first kind that has something (#3550):
    // a music-only house must not greet them with "No video in the pool yet".
    if(!append&&!picked&&!query&&!(page.counts[kind]>0)){
      const first=KINDS.find(k=>page.counts[k]>0);
      if(first&&first!==kind){choose(first,false,true);return}
    }
    $("mediaTotal").textContent=total.toLocaleString()+(total===1?" file known":" files known");
    renderNodes(page.nodes||[]);renderAsks(page.asks||[]);
    const key=kind+"\n"+query;
    loaded=append&&loadedKey===key?[...loaded,...page.items]:page.items.slice();
    loadedKey=key;
    more.hidden=page.next===null||page.next===undefined;more.dataset.cursor=more.hidden?"":String(page.next);
    renderRows();
  }
  async function load(append,cursor){
    if(typeof csrf==="undefined"||!csrf)return;
    if(request)request.abort();
    const mine=++generation,controller=request=new AbortController(),session=csrf,wanted=kind,text=query;
    const cached=pages.get(wanted+"\n"+text);
    if(!append&&cached)render(cached,false);else if(!append)say("Loading…");
    try{
      const r=await fetch("/api/pool?kind="+encodeURIComponent(wanted)+"&q="+encodeURIComponent(text)+"&cursor="+(cursor||0),
        {credentials:"same-origin",cache:"no-store",signal:controller.signal});
      const d=await r.json();
      if(mine!==generation||csrf!==session)return;
      if(!r.ok)throw Error(d.error||"The media pool is unavailable right now.");
      if(!append)pages.set(wanted+"\n"+text,d);
      render(d,append);
    }catch(error){
      if(controller.signal.aborted||mine!==generation)return;
      say(error.message||"The media pool is unavailable right now.");
    }finally{if(request===controller)request=null}
  }
  function choose(next,focus,auto){
    if(!auto)picked=true;
    kind=next;
    for(const tab of tabs){
      const on=tab.dataset.kind===kind;
      tab.setAttribute("aria-selected",on?"true":"false");tab.tabIndex=on?0:-1;
      if(on){list.setAttribute("aria-labelledby",tab.id);if(focus)tab.focus()}
    }
    load(false);
  }
  tabs.forEach((tab,index)=>{
    tab.addEventListener("click",()=>choose(tab.dataset.kind,false));
    tab.addEventListener("keydown",event=>{
      const step=event.key==="ArrowRight"?1:event.key==="ArrowLeft"?-1:0;
      if(!step)return;
      event.preventDefault();choose(tabs[(index+step+tabs.length)%tabs.length].dataset.kind,true);
    });
  });
  search.addEventListener("input",()=>{
    clearTimeout(typing);
    typing=setTimeout(()=>{query=search.value.trim().slice(0,80);load(false)},180);
  });
  for(const control of [sort,availability,source])control.addEventListener("change",renderRows);
  more.addEventListener("click",()=>{if(more.dataset.cursor)load(true,Number(more.dataset.cursor))});
  function sync(){
    clearInterval(timer);timer=null;
    if(!visible())return;
    load(false);
    // Availability changes as computers come and go; keep the first page honest.
    timer=setInterval(()=>{if(visible()&&!document.hidden&&more.hidden&&loaded.length<=120)load(false)},20000);
  }
  window.addEventListener("sc-smart-upload-stored",()=>{pages.clear();if(visible())load(false)});
  new MutationObserver(sync).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  sync();
})();
</script>
"""
