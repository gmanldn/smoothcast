"""Update details panel for the room page (#5487): script and styles.

The header update button stays the one control. This panel only explains it:
installed version, new version, why the update is waiting and what happens
next, built by ``portal_update_details`` on the host. It reads the status the
update control already fetched (``window.scUpdateSnapshot``); it never polls,
never posts and never decides anything.
"""

CSS = r"""
.update-details{margin:0 0 var(--sc-space-sm);padding:var(--sc-space-sm) var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card);color:var(--text);font-size:.82rem;line-height:1.45}
.update-details[hidden]{display:none}
.update-details[data-tone=warn],.update-details[data-tone=bad]{border-color:var(--warn)}
.update-details-head{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-sm);margin:0 0 var(--sc-space-xs)}
.update-details-head strong{font-size:.9rem;font-weight:650}
.update-details-hide{flex:0 0 auto;min-width:44px;min-height:44px;margin:0;padding:0 var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:transparent;color:var(--muted);font:inherit;cursor:pointer}
.update-details-hide:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.update-details dl{display:grid;grid-template-columns:max-content 1fr;gap:var(--sc-space-xs) var(--sc-space-md);margin:0}
.update-details dt{color:var(--muted)}
.update-details dd{margin:0;overflow-wrap:anywhere}
.update-details-seen{margin:var(--sc-space-xs) 0 0;color:var(--muted);font-size:.74rem}
@media(max-width:560px){.update-details dl{grid-template-columns:1fr;gap:0}.update-details dd{margin:0 0 var(--sc-space-xs)}}
@media(forced-colors:active){.update-details{border:2px solid CanvasText}}
"""

JS = r"""
// #5487: explain the header update control. Fed by the status that control already
// fetched; this block never polls, never posts and never starts or delays an update.
(function(){
  const anchor=document.getElementById("updateStatus");if(!anchor||typeof anchor.after!=="function")return;
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const panel=make("section","update-details");panel.id="updateDetails";panel.hidden=true;
  panel.setAttribute("aria-label","Update details");
  const head=make("div","update-details-head"),title=make("strong"),hide=make("button","update-details-hide","Hide");
  hide.type="button";hide.setAttribute("aria-label","Hide update details until they change");
  const list=make("dl"),seen=make("p","update-details-seen");
  head.append(title,hide);panel.append(head,list,seen);anchor.after(panel);
  let current=null,hiddenKey=null,painted="",at=0;
  // Only well-formed host copy is rendered, as text. Anything else shows nothing.
  function valid(v){
    return !!v&&typeof v==="object"&&typeof v.key==="string"&&typeof v.headline==="string"&&v.headline.length<=160&&
      Array.isArray(v.rows)&&v.rows.length>0&&v.rows.length<=6&&
      v.rows.every(r=>Array.isArray(r)&&r.length===2&&r.every(x=>typeof x==="string"&&x.length<=300));
  }
  function stamp(ms){const d=new Date(ms),p=n=>String(n).padStart(2,"0");return p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds())}
  function render(){
    const v=current;
    if(!v||v.key===hiddenKey){if(!panel.hidden)panel.hidden=true;return}
    if(hiddenKey!==null&&v.key!==hiddenKey)hiddenKey=null; // a new candidate or state is shown again
    const signature=JSON.stringify([v.key,v.tone,v.headline,v.rows]);
    if(signature!==painted){
      painted=signature;
      panel.dataset.tone=typeof v.tone==="string"?v.tone:"";
      title.textContent=v.headline;
      list.replaceChildren(...v.rows.flatMap(([label,value])=>[make("dt","",label),make("dd","",value)]));
    }
    const checked="Status read at "+stamp(at);
    if(seen.textContent!==checked)seen.textContent=checked;
    if(panel.hidden)panel.hidden=false;
  }
  function accept(snapshot){
    const d=snapshot&&snapshot.d;
    current=d&&d.ok===true&&valid(d.details)?d.details:null;
    at=snapshot&&Number.isFinite(snapshot.at)?snapshot.at:Date.now();
    render();
  }
  hide.addEventListener("click",()=>{if(current)hiddenKey=current.key;render()});
  // The update control assigns window.scUpdateSnapshot after every successful read.
  let latest=window.scUpdateSnapshot;
  Object.defineProperty(window,"scUpdateSnapshot",{configurable:true,
    get(){return latest},set(value){latest=value;try{accept(value)}catch(_){}}});
  if(latest)accept(latest);
})();
"""
