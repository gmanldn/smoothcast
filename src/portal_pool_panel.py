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
#mediaPanel .media-nodes{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
#mediaPanel .media-node{display:flex;align-items:center;gap:8px;padding:7px 12px;border:var(--hair);border-radius:var(--sc-radius-pill);background:var(--input);font-size:.84rem;min-width:0}
#mediaPanel .media-node strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:14rem}
#mediaPanel .media-node span{color:var(--muted);white-space:nowrap}
#mediaPanel .media-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--ok)}
#mediaPanel .media-node.away .media-dot{background:transparent;border:2px solid var(--dim)}
#mediaPanel .media-bar{display:grid;grid-template-columns:minmax(0,1fr);gap:10px;margin:14px 0 6px}
@media(min-width:760px){#mediaPanel .media-bar{grid-template-columns:auto minmax(0,1fr);align-items:center}}
#mediaPanel .media-tabs{display:flex;gap:2px;padding:4px;border:var(--hair);border-radius:var(--sc-radius-md);background:var(--input);overflow-x:auto;scrollbar-width:none}
#mediaPanel .media-tabs button{flex:1 0 auto;display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:0 14px;border:0;border-radius:var(--sc-radius-sm);background:transparent;color:var(--muted);font-weight:650;white-space:nowrap}
#mediaPanel .media-tabs button[aria-selected="true"]{background:var(--accent);color:var(--on-accent)}
#mediaPanel .media-tabs .n{font-size:.74rem;font-variant-numeric:tabular-nums;padding:1px 7px;border-radius:var(--sc-radius-pill);background:var(--tint)}
#mediaPanel .media-tabs button[aria-selected="true"] .n{background:color-mix(in srgb,var(--on-accent) 16%,transparent)}
@media(max-width:480px){#mediaPanel .media-tabs button{padding:0 8px;gap:5px;font-size:.88rem}}
#mediaPanel #mediaSearch{min-height:48px;margin:0}
#mediaPanel #mediaList{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:8px;margin:10px 0 0;padding:0;list-style:none}
#mediaPanel .media-item{display:grid;grid-template-columns:44px minmax(0,1fr);gap:4px 12px;align-items:start;padding:12px;border:var(--hair);border-radius:var(--r-md);background:var(--input);min-width:0}
#mediaPanel .media-glyph{grid-row:1/3;display:grid;place-items:center;width:44px;height:44px;border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
#mediaPanel .media-glyph svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#mediaPanel .media-item strong{font-size:.95rem;line-height:1.3;overflow-wrap:anywhere}
#mediaPanel .media-meta{grid-column:2;font-size:.78rem;color:var(--muted);line-height:1.45;overflow-wrap:anywhere}
#mediaPanel .media-foot{grid-column:1/-1;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-top:6px}
#mediaPanel .media-state{font-size:.76rem;font-weight:650;color:var(--muted)}
#mediaPanel .media-item button,#mediaPanel .media-ask button{min-height:44px;min-width:44px;padding:6px 14px;font-size:.84rem}
#mediaPanel .media-item.away{background:transparent;border-style:dashed;border-color:var(--border)}
#mediaPanel .media-item.away strong,#mediaPanel .media-item.away .media-meta{color:var(--dim)}
#mediaPanel .media-item.away .media-glyph{background:var(--tint);color:var(--dim)}
#mediaPanel .media-item.back{border-color:var(--accent)}
#mediaPanel .media-ask{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 16px;margin:10px 0 0;border:1px solid var(--accent);border-radius:var(--r-md);background:color-mix(in srgb,var(--accent) 10%,transparent)}
#mediaPanel .media-ask p{margin:0;color:var(--text)}
#mediaPanel .media-ask div{display:flex;gap:8px}
#mediaPanel #mediaMore{display:block;margin:14px auto 0}
#mediaPanel #mediaBrowseFolders{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
@media(prefers-reduced-motion:no-preference){#mediaPanel .media-item{animation:mediain .18s ease-out both}}
@keyframes mediain{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
</style>
<section id="mediaPanel" aria-labelledby="mediaHeading"><div class="room-heading"><h2 id="mediaHeading" tabindex="-1">Media</h2><span id="mediaTotal" class="muted"></span></div>
<p class="section-desc">One pool of everything this room knows about: shared libraries on every computer, files uploaded here before, and shares that never finished. <a id="mediaBrowseFolders" href="#libraries">Browse by folder</a></p>
<div id="mediaAsks" aria-live="polite"></div>
<div id="mediaNodes" class="media-nodes" role="list" aria-label="Computers sharing media"></div>
<div class="media-bar"><div class="media-tabs" role="tablist" aria-label="Media type">
<button type="button" role="tab" id="mediaTabVideo" data-kind="video" aria-selected="true" aria-controls="mediaList">Video <span class="n" id="mediaCountVideo">0</span></button>
<button type="button" role="tab" id="mediaTabMusic" data-kind="music" aria-selected="false" aria-controls="mediaList" tabindex="-1">Music <span class="n" id="mediaCountMusic">0</span></button>
<button type="button" role="tab" id="mediaTabPictures" data-kind="pictures" aria-selected="false" aria-controls="mediaList" tabindex="-1">Pictures <span class="n" id="mediaCountPictures">0</span></button>
<button type="button" role="tab" id="mediaTabOther" data-kind="other" aria-selected="false" aria-controls="mediaList" tabindex="-1">Other <span class="n" id="mediaCountOther">0</span></button>
</div><input id="mediaSearch" type="search" placeholder="Filter this list by title" aria-label="Filter media by title" autocomplete="off" maxlength="80" enterkeyhint="search"></div>
<p id="mediaStatus" class="field-hint" role="status" aria-live="polite">Open this pane to load the pool.</p>
<ul id="mediaList" role="tabpanel" aria-labelledby="mediaTabVideo" tabindex="-1"></ul>
<button id="mediaMore" class="secondary" type="button" hidden>Show more</button>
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
  function action(item){
    const b=el("button","tiny secondary");b.type="button";
    if(item.source==="shared"){
      if(item.state==="ready"){
        b.className="tiny";b.textContent="Add to Up Next";b.setAttribute("aria-label","Add "+item.title+" to Up Next");
        b.addEventListener("click",()=>act(b,{action:"play",id:item.id},()=>{b.textContent="Added"}));
      }else if(item.state==="receiving"){return null}
      else if(item.mine){
        b.textContent="Send it again";b.setAttribute("aria-label","Choose "+item.title+" on this device to send it again");
        b.addEventListener("click",()=>{location.hash="#uploadCard"});
      }else{
        b.textContent=item.asked_by?"Asked · ask again":"Ask "+item.from+" again";
        b.setAttribute("aria-label","Ask "+item.from+" to send "+item.title+" again");
        b.addEventListener("click",()=>act(b,{action:"ask",id:item.id}));
      }
      return b;
    }
    if(item.state==="ready"){
      b.className="tiny";b.textContent=item.wanted_by&&!item.local?"Back online · pull now":"Add to Up Next";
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
      b.textContent="Requested · cancel";b.setAttribute("aria-label","Cancel the request for "+item.title);
      b.addEventListener("click",()=>act(b,{action:"unwant",id:item.id}));
    }else{
      b.textContent="Request when back";b.setAttribute("aria-label","Request "+item.title+" when "+item.from+" is back");
      b.addEventListener("click",()=>act(b,{action:"want",id:item.id}));
    }
    return b;
  }
  function card(item){
    const playable=item.state==="ready";
    const row=el("li","media-item"+(playable?"":" away")+(playable&&item.wanted_by&&!item.local?" back":""));
    const meta=[item.credit,length(item.duration),size(item.size)].filter(Boolean).join(" · ");
    const from=item.source==="shared"?"From "+item.from+(item.from_here&&!playable?" · here now":""):item.from+(item.copies>1?" · "+item.copies+" copies":"");
    row.append(glyph(item.kind),el("strong","",item.title),el("span","media-meta",[meta,from].filter(Boolean).join("\n")));
    row.lastChild.style.whiteSpace="pre-line";
    const foot=el("div","media-foot");
    const note=item.wanted_by&&playable&&!item.local?"Back online · requested by "+item.wanted_by:
      item.wanted_by?"Requested by "+item.wanted_by+" · waiting for "+item.from:
      item.asked_by?item.note+" · asked for by "+item.asked_by:item.note;
    foot.append(el("span","media-state",(playable?"":"Unavailable · ")+note));
    const button=action(item);if(button)foot.append(button);
    row.append(foot);return row;
  }
  function renderAsks(asks){
    const box=$("mediaAsks"),signature=JSON.stringify(asks);
    if(box.dataset.sig===signature)return;
    box.dataset.sig=signature;
    box.replaceChildren(...asks.map(ask=>{
      const row=el("div","media-ask");
      row.append(el("p","",ask.by+" would like “"+ask.title+"” again. Choose the file on this device to send it."));
      const buttons=el("div"),send=el("button","tiny","Choose the file"),no=el("button","tiny secondary","Not now");
      send.type=no.type="button";
      send.addEventListener("click",()=>{location.hash="#uploadCard"});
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
    // An unchanged refresh must not rebuild rows: that would drop focus and replay the entrance.
    const signature=append?"":kind+"\n"+query+"\n"+JSON.stringify(page.items);
    if(append||list.dataset.sig!==signature){
      const fragment=document.createDocumentFragment();
      for(const item of page.items)fragment.append(card(item));
      if(append){list.append(fragment);list.dataset.sig=""}else{list.replaceChildren(fragment);list.dataset.sig=signature}
    }
    more.hidden=page.next===null||page.next===undefined;more.dataset.cursor=more.hidden?"":String(page.next);
    if(!list.children.length){
      const empty=el("li","empty",query?"Nothing in "+kind+" matches “"+query+"”.":EMPTY[kind]);
      empty.style.gridColumn="1/-1";list.replaceChildren(empty);
    }
    const away=list.querySelectorAll(".media-item.away").length;
    say(list.querySelector(".media-item")?list.querySelectorAll(".media-item").length.toLocaleString()+" shown"+(away?" · "+away+" unavailable right now":"")+(more.hidden?"":" · more below"):"");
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
  more.addEventListener("click",()=>{if(more.dataset.cursor)load(true,Number(more.dataset.cursor))});
  function sync(){
    clearInterval(timer);timer=null;
    if(!visible())return;
    load(false);
    // Availability changes as computers come and go; keep the first page honest.
    timer=setInterval(()=>{if(visible()&&!document.hidden&&more.hidden)load(false)},20000);
  }
  new MutationObserver(sync).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  sync();
})();
</script>
"""
