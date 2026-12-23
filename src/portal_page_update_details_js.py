"""On-demand header update tooltip (#5894).

Reads the header's existing snapshot; never polls or performs update actions.
The tooltip is outside normal layout, does not open on status changes and
contains text only. The button remains the single update action.
"""

CSS = r"""
.update-details{position:fixed;z-index:80;top:var(--bar-h);right:var(--sc-space-md);width:min(28rem,calc(100vw - 2 * var(--sc-space-md)));max-height:calc(100dvh - var(--bar-h) - var(--sc-space-md));overflow:auto;box-sizing:border-box;margin:0;padding:var(--sc-space-md);border:1px solid var(--accent);border-radius:var(--sc-radius-md);background:var(--card);color:var(--text);box-shadow:0 8px 30px var(--shadow);font-size:.85rem;line-height:1.45;overflow-wrap:anywhere}
.update-details[hidden]{display:none}
.update-details[data-tone=warn]{border-color:var(--warn)}
.update-details[data-tone=bad]{border-color:var(--danger)}
.update-details strong{display:block;margin:0 0 var(--sc-space-xs);font-weight:750;font-size:1rem}
.update-details-summary{margin:0 0 var(--sc-space-sm);color:var(--muted)}
.update-details dl{display:grid;grid-template-columns:minmax(0,6rem) minmax(0,1fr);gap:var(--sc-space-xs) var(--sc-space-sm);margin:0;padding-top:var(--sc-space-sm);border-top:1px solid var(--line)}
.update-details dt{color:var(--muted)}
.update-details dd{margin:0}
.update-details-seen{margin:var(--sc-space-sm) 0 0;color:var(--muted);font-size:.75rem}
@media(forced-colors:active){.update-details{border:2px solid CanvasText;box-shadow:none}}
"""

JS = r"""
(function(){
  const anchor=document.getElementById("updateStatus"),btn=document.getElementById("updateBtn");
  if(!anchor||!btn||typeof anchor.after!=="function")return;
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const panel=make("div","update-details");panel.id="updateDetails";panel.hidden=true;
  panel.setAttribute("role","tooltip");
  const title=make("strong"),summary=make("p","update-details-summary"),list=make("dl"),seen=make("p","update-details-seen");
  panel.append(title,summary,list,seen);anchor.after(panel);
  let current=null,painted="",at=0,hover=false,focused=false,dismissed=false,savedTitle="";
  function valid(v){
    return !!v&&typeof v==="object"&&typeof v.key==="string"&&typeof v.headline==="string"&&v.headline.length<=160&&
      Array.isArray(v.rows)&&v.rows.length>0&&v.rows.length<=6&&
      v.rows.every(r=>Array.isArray(r)&&r.length===2&&r.every(x=>typeof x==="string"&&x.length<=300));
  }
  function stamp(ms){const d=new Date(ms),p=n=>String(n).padStart(2,"0");return p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds())}
  function position(){
    const r=btn.getBoundingClientRect();
    panel.style.top=Math.max(0,r.bottom)+"px";
    panel.style.right="clamp(8px, "+Math.max(8,window.innerWidth-r.right)+"px, max(8px, calc(100vw - 28rem - 8px)))";
    panel.style.maxHeight=Math.max(0,window.innerHeight-r.bottom-8)+"px";
  }
  function close(){
    panel.hidden=true;
    if(!btn.title&&savedTitle)btn.title=savedTitle;
    savedTitle="";
  }
  function render(){
    if(!current){btn.removeAttribute("aria-describedby");close();return}
    const v=current,signature=JSON.stringify([v.key,v.tone,v.headline,v.summary,v.rows]);
    if(signature!==painted){
      painted=signature;panel.dataset.tone=typeof v.tone==="string"?v.tone:"";
      title.textContent=v.headline;
      summary.textContent=typeof v.summary==="string"&&v.summary.length<=300?v.summary:"";
      list.replaceChildren(...v.rows.flatMap(([label,value])=>[make("dt","",label),make("dd","",value)]));
    }
    const checked="Status read at "+stamp(at);
    if(seen.textContent!==checked)seen.textContent=checked;
    btn.setAttribute("aria-describedby",panel.id);
    if(dismissed||(!hover&&!focused)||btn.hidden){close();return}
    if(btn.title){savedTitle=btn.title;btn.title=""}
    position();panel.hidden=false;
  }
  function accept(snapshot){
    const d=snapshot&&snapshot.d;
    current=d&&d.ok===true&&valid(d.details)?d.details:null;
    at=snapshot&&Number.isFinite(snapshot.at)?snapshot.at:Date.now();
    render();
  }
  const enter=()=>{hover=true;dismissed=false;render()};
  const leave=event=>{
    const to=event.relatedTarget;
    if(to&&(btn.contains(to)||panel.contains(to)))return;
    hover=false;if(!focused)dismissed=false;render();
  };
  btn.addEventListener("pointerenter",enter);
  btn.addEventListener("pointerleave",leave);
  panel.addEventListener("pointerenter",enter);
  panel.addEventListener("pointerleave",leave);
  btn.addEventListener("focus",()=>{focused=true;dismissed=false;render()});
  btn.addEventListener("blur",()=>{focused=false;if(!hover)dismissed=false;render()});
  document.addEventListener("keydown",event=>{if(event.key==="Escape"&&!panel.hidden){dismissed=true;close()}});
  window.addEventListener("resize",()=>{if(!panel.hidden)position()});
  let latest=window.scUpdateSnapshot;
  Object.defineProperty(window,"scUpdateSnapshot",{configurable:true,
    get(){return latest},set(value){latest=value;try{accept(value)}catch(_){}}});
  if(latest)accept(latest);
})();
"""
