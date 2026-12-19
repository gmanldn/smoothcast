"""Web music-folder import with an order review step (#3063). GTK-free.

The browser's directory picker (``webkitdirectory``) yields File objects with
relative names only. The page posts those names to ``POST /api/update
{action: "music_order", names: [...]}``, shows the proposed order (move up/down,
remove) and only then feeds the reviewed files, in that order, to the normal
upload flow. Nothing is read from or reveals the host filesystem; this route is
pure computation over the caller's own names, so any paired session may use it.

Stable element ids (documented for browser checks): ``musicFolderPick`` (button),
``musicFolderInput`` (hidden directory input), ``musicOrderReview`` (section),
``musicOrderList`` (ol), ``musicOrderStatus``, ``musicOrderAdd``, ``musicOrderCancel``.
"""
from __future__ import annotations


def music_order_response(handler) -> None:
    # Imported on first use: the ordering logic pulls in the streamer stack, and
    # this module's SCRIPT is part of the served page, so a module-level import
    # would put that whole stack on the daemon's start-up path (#5033).
    import music_folder_order

    names = handler._body_cache.get("names")
    if not isinstance(names, list):
        handler._error(400, "Send the folder's file names as a list")
        return
    handler._send(200, {"ok": True, **music_folder_order.review(names)})


SCRIPT = r"""
(()=>{
const input=document.getElementById("videoFile");
if(!input||document.getElementById("musicFolderPick"))return;
const MAX_REVIEW=200;
const wrap=document.createElement("div");wrap.id="musicFolderImport";
const el=(tag,props,...kids)=>{const node=document.createElement(tag);for(const [k,v] of Object.entries(props||{})){if(k==="text")node.textContent=v;else if(k==="hidden"||k==="multiple")node[k]=v;else node.setAttribute(k,v)}node.append(...kids);return node};
const pick=el("button",{id:"musicFolderPick",type:"button",class:"secondary",title:"Choose a folder of songs, then review the order before anything is sent",text:"Import ordered music folder…"});
const dir=el("input",{id:"musicFolderInput",type:"file",hidden:true,multiple:true,"aria-label":"Music folder"});
const box=el("section",{id:"musicOrderReview",hidden:true,"aria-labelledby":"musicOrderHeading"},
  el("h4",{id:"musicOrderHeading",tabindex:"-1",text:"Review music order"}),
  el("p",{id:"musicOrderStatus",class:"field-hint",role:"status","aria-live":"polite"}),
  el("ol",{id:"musicOrderList","aria-label":"Proposed track order"}),
  el("button",{id:"musicOrderAdd",type:"button",text:"Add tracks"})," ",
  el("button",{id:"musicOrderCancel",type:"button",class:"secondary",text:"Cancel"}));
wrap.append(pick,dir,box);
const help=document.querySelector("#queueHelp .help-body");
if(help)help.append(wrap);else input.after(wrap);
dir.setAttribute("webkitdirectory","");
const list=box.querySelector("#musicOrderList"),status=box.querySelector("#musicOrderStatus"),add=box.querySelector("#musicOrderAdd"),cancel=box.querySelector("#musicOrderCancel");
let rows=[];
const close=()=>{rows=[];box.hidden=true;list.replaceChildren();dir.value=""};
function draw(){
  list.replaceChildren(...rows.slice(0,MAX_REVIEW).map((row,i)=>{
    const li=document.createElement("li"),text=document.createElement("span");
    text.textContent=(row.folder?row.folder+" / ":"")+row.label;
    const mk=(label,name,fn,off)=>{const b=document.createElement("button");b.type="button";b.className="secondary tiny";b.textContent=label;b.setAttribute("aria-label",name+" "+row.label);b.disabled=off;b.addEventListener("click",fn);return b};
    li.append(text," ",mk("Up","Move up",()=>{[rows[i-1],rows[i]]=[rows[i],rows[i-1]];draw()},i===0),
      mk("Down","Move down",()=>{[rows[i+1],rows[i]]=[rows[i],rows[i+1]];draw()},i>=rows.length-1),
      mk("Remove","Remove",()=>{rows.splice(i,1);draw()},false));
    return li}));
  if(rows.length>MAX_REVIEW){const li=document.createElement("li");li.textContent="… and "+(rows.length-MAX_REVIEW).toLocaleString()+" more tracks (kept in the order shown by name)";list.append(li)}
  add.disabled=!rows.length;add.textContent="Add "+rows.length.toLocaleString()+(rows.length===1?" track":" tracks");
}
pick.addEventListener("click",()=>{if(typeof chooseQueueUpload==="function"&&!chooseQueueUpload())return;dir.click()});
dir.addEventListener("change",async()=>{
  const files=Array.from(dir.files);if(!files.length)return;
  box.hidden=false;status.textContent="Working out the track order…";add.disabled=true;list.replaceChildren();
  try{
    const d=await post("/api/update",{action:"music_order",names:files.map(f=>f.webkitRelativePath||f.name)});
    rows=d.tracks.map(t=>({file:files[t.index],label:t.label,folder:t.folder}));
    status.textContent=rows.length?"Proposed order for "+rows.length.toLocaleString()+" tracks. Review before adding them to Up Next."
      +(d.skipped?" Skipped "+d.skipped.toLocaleString()+" non-audio or duplicate files.":"")+(d.truncated?" Only the first 5,000 files were considered.":""):"No supported audio files found in that folder.";
    draw();box.querySelector("#musicOrderHeading").focus({preventScroll:true});
  }catch(error){status.textContent=error.message||"Could not review that folder.";rows=[];draw()}
});
add.addEventListener("click",()=>{
  if(!rows.length)return;
  const transfer=new DataTransfer();rows.forEach(r=>transfer.items.add(r.file));
  input.files=transfer.files;$("uploadQueue").checked=true;close();
  input.dispatchEvent(new Event("change"));
});
cancel.addEventListener("click",close);
})();
"""
