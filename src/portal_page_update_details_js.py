"""Update details strip for the room page (#5487): script and styles.

The header update button stays the one control. This strip only explains it.
Collapsed (the default) it is one line: what is happening and what happens
next. "Details" opens the full rows built by ``portal_update_details`` on the
host: installed version, new version, why the update is waiting and what
happens next. Problems that need a person (tone ``bad``) open by themselves.
It reads the status the update control already fetched
(``window.scUpdateSnapshot``); it never polls, never posts and never decides
anything.

The page's generic ``button:not(.secondary):not(.vote)`` rule paints every
button's text in the on-accent colour. On this strip's transparent buttons that
made "Hide" all but invisible, so their colours are set under ``#updateDetails``
to outrank it.
"""

CSS = r"""
.update-details{margin:0 0 var(--sc-space-sm);padding:var(--sc-space-xs) var(--sc-space-sm) var(--sc-space-xs) var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card);color:var(--text);font-size:.82rem;line-height:1.4}
.update-details[hidden]{display:none}
.update-details-body[hidden]{display:none}
.update-details[data-tone=warn]{border-color:color-mix(in srgb,var(--warn) 55%,var(--line))}
.update-details[data-tone=bad]{border-color:var(--danger)}
.update-details-head{display:flex;align-items:center;gap:var(--sc-space-sm);min-width:0}
.update-details-head strong{flex:0 0 auto;display:inline-flex;align-items:center;gap:var(--sc-space-sm);font-size:.86rem;font-weight:650}
.update-details-head strong::before{content:"";flex:0 0 auto;width:.55rem;height:.55rem;border-radius:50%;background:var(--muted)}
.update-details[data-tone=warn] .update-details-head strong::before{background:var(--warn)}
.update-details[data-tone=bad] .update-details-head strong::before{background:var(--danger)}
.update-details[data-tone=busy] .update-details-head strong::before{background:var(--accent);animation:scUpdateDetailsPulse 1.2s ease-in-out infinite alternate}
@keyframes scUpdateDetailsPulse{from{opacity:.35}to{opacity:1}}
.update-details-summary{flex:1 1 0;min-width:0;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.update-details[data-open] .update-details-summary{visibility:hidden}
.update-details-more,.update-details-hide{flex:0 0 auto;min-width:44px;min-height:44px;margin:0;padding:0 var(--sc-space-sm);border:1px solid transparent;border-radius:var(--sc-radius-sm);font:inherit;font-size:.78rem;font-weight:600;cursor:pointer}
#updateDetails .update-details-more,#updateDetails .update-details-hide{background:transparent;color:var(--text)}
#updateDetails .update-details-more{text-decoration:underline;text-underline-offset:.2em}
#updateDetails .update-details-hide{color:var(--muted)}
#updateDetails .update-details-more:hover,#updateDetails .update-details-hide:hover{border-color:var(--line);color:var(--text)}
.update-details-more:focus-visible,.update-details-hide:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.update-details-body{padding:var(--sc-space-xs) 0 var(--sc-space-sm);border-top:1px solid var(--line)}
.update-details dl{display:grid;grid-template-columns:max-content 1fr;gap:var(--sc-space-xs) var(--sc-space-md);margin:var(--sc-space-xs) 0 0}
.update-details dt{color:var(--muted)}
.update-details dd{margin:0;overflow-wrap:anywhere}
.update-details-seen{margin:var(--sc-space-xs) 0 0;color:var(--muted);font-size:.74rem}
@media(max-width:720px){.update-details-head{flex-wrap:wrap;row-gap:0}.update-details-head strong{flex:1 1 0;min-width:0}.update-details-summary{order:5;flex:1 1 100%;white-space:normal;padding:0 0 var(--sc-space-xs)}.update-details[data-open] .update-details-summary{display:none}}
@media(max-width:560px){.update-details dl{grid-template-columns:1fr;gap:0}.update-details dd{margin:0 0 var(--sc-space-xs)}}
@media(prefers-reduced-motion:reduce){.update-details[data-tone=busy] .update-details-head strong::before{animation:none}}
@media(forced-colors:active){.update-details{border:2px solid CanvasText}.update-details-head strong::before{background:CanvasText}}
"""

JS = r"""
// #5487: explain the header update control. Fed by the status that control already
// fetched; this block never polls, never posts and never starts or delays an update.
(function(){
  const anchor=document.getElementById("updateStatus");if(!anchor||typeof anchor.after!=="function")return;
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const panel=make("section","update-details");panel.id="updateDetails";panel.hidden=true;
  panel.setAttribute("aria-label","Update details");
  const head=make("div","update-details-head"),title=make("strong"),summary=make("span","update-details-summary"),
    more=make("button","update-details-more","Details"),hide=make("button","update-details-hide","Hide");
  more.type="button";more.setAttribute("aria-controls","updateDetailsBody");more.setAttribute("aria-expanded","false");
  hide.type="button";hide.setAttribute("aria-label","Hide update details until they change");
  const body=make("div","update-details-body"),list=make("dl"),seen=make("p","update-details-seen");
  body.id="updateDetailsBody";body.hidden=true;
  head.append(title,summary,more,hide);body.append(list,seen);panel.append(head,body);anchor.after(panel);
  // chosen: the viewer's own Details/Less choice. Until they choose, only a
  // problem that needs a person opens by itself; routine waiting stays one line.
  let current=null,hiddenKey=null,painted="",at=0,chosen=null;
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
    const signature=JSON.stringify([v.key,v.tone,v.headline,v.summary,v.rows]);
    if(signature!==painted){
      painted=signature;
      panel.dataset.tone=typeof v.tone==="string"?v.tone:"";
      title.textContent=v.headline;
      summary.textContent=typeof v.summary==="string"&&v.summary.length<=300?v.summary:"";
      list.replaceChildren(...v.rows.flatMap(([label,value])=>[make("dt","",label),make("dd","",value)]));
    }
    const open=chosen===null?v.tone==="bad":chosen;
    if(body.hidden===open){
      body.hidden=!open;more.textContent=open?"Less":"Details";more.setAttribute("aria-expanded",open?"true":"false");
      if(open)panel.dataset.open="1";else delete panel.dataset.open;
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
  more.addEventListener("click",()=>{chosen=body.hidden;render()});
  hide.addEventListener("click",()=>{if(current)hiddenKey=current.key;render()});
  // The update control assigns window.scUpdateSnapshot after every successful read.
  let latest=window.scUpdateSnapshot;
  Object.defineProperty(window,"scUpdateSnapshot",{configurable:true,
    get(){return latest},set(value){latest=value;try{accept(value)}catch(_){}}});
  if(latest)accept(latest);
})();
"""
