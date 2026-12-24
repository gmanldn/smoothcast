"""Site survey cards for the Room pane (#710). Self-hosted markup, no external assets.

Renders ``/api/survey`` into ``#roomSurvey`` (the slot the Room pane provides; when it is
absent the panel adds the slot to the people/room section). Text goes in via
``textContent`` only. Polls every 15 s while visible and not hidden, honours Retry-After
on 429 and backs off on failure. State is never carried by colour alone.
"""
from __future__ import annotations


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<style>
#roomSurvey{margin:16px 0 0}
#roomSurvey .sv-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap}
#roomSurvey h3{margin:0;font-size:1rem;font-weight:720}
#roomSurvey .sv-age{font-size:.76rem;color:var(--muted)}
#roomSurvey .sv-note{margin:8px 0 0;padding:10px 12px;border:var(--hair);border-radius:var(--r-md);background:var(--input);font-size:.84rem;color:var(--muted)}
#roomSurvey .sv-group{margin:14px 0 0}
#roomSurvey .sv-group h4{margin:0 0 6px;font-size:.72rem;font-weight:750;letter-spacing:.07em;text-transform:uppercase;color:var(--dim)}
#roomSurvey .sv-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px;margin:0;padding:0;list-style:none}
#roomSurvey .sv-card{display:grid;grid-template-columns:12px minmax(0,1fr);gap:2px 10px;padding:10px 12px;border:var(--hair);border-radius:var(--r-md);background:var(--input);min-width:0}
#roomSurvey .sv-dot{width:10px;height:10px;margin-top:5px;border-radius:50%;background:var(--ok)}
#roomSurvey .sv-dot.away{background:transparent;border:2px dashed var(--dim)}
#roomSurvey .sv-name{font-weight:650;overflow-wrap:anywhere}
#roomSurvey .sv-meta,#roomSurvey .sv-what{grid-column:2;font-size:.78rem;color:var(--muted);overflow-wrap:anywhere}
#roomSurvey .sv-badge{font-size:.68rem;font-weight:650;border:var(--hair);border-radius:var(--sc-radius-pill);padding:1px 8px;margin-left:6px;white-space:nowrap}
#roomSurvey .sv-empty{margin:0;font-size:.84rem;color:var(--muted)}
</style>
<script>
(function(){
  const dash=document.getElementById("dashboard");
  if(!dash)return;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  let slot=document.getElementById("roomSurvey");
  if(!slot){
    const host=document.getElementById("roomPanel")||document.getElementById("peoplePanel");
    if(!host)return;
    slot=el("section");slot.id="roomSurvey";host.append(slot);
  }
  slot.setAttribute("aria-labelledby","roomSurveyHeading");
  const head=el("div","sv-head"),title=el("h3","","Around this room"),age=el("span","sv-age","");
  title.id="roomSurveyHeading";head.append(title,age);
  const intro=el("p","field-hint","What this room has found on your network: SmoothCast computers, TVs and speakers it discovers, and (for the host) other devices.");
  const notes=el("div"),body=el("div"),scanBox=el("div","sv-note");scanBox.hidden=true;body.setAttribute("aria-live","polite");
  const scanText=el("span"),scanBtn=el("button","secondary","");scanBtn.type="button";scanBox.append(scanText," ",scanBtn);
  slot.replaceChildren(head,intro,scanBox,notes,body);
  let timer=null,request=null,failures=0,retryAt=0,last=null,host=false;
  const visible=()=>!document.hidden&&!dash.hidden&&slot.offsetParent!==null;
  const ago=s=>s<10?"just now":s<90?s+" s ago":Math.round(s/60)+" min ago";
  const noun=g=>g.label.charAt(0).toLowerCase()+g.label.slice(1);
  function card(e){
    const li=el("li","sv-card"),dot=el("span","sv-dot"+(e.status==="away"?" away":""));
    dot.setAttribute("aria-hidden","true");
    const name=el("span","sv-name",e.name);
    name.append(el("span","sv-badge",e.presence==="mesh"?"On the mesh":"Seen on LAN"));
    li.append(dot,name);
    if(e.what)li.append(el("span","sv-what",e.what));
    const meta=[e.status==="away"?"Not seen lately":"Online",ago(e.age_s)];
    if(e.ip)meta.unshift(e.ip);
    li.append(el("span","sv-meta",meta.join(" · ")));
    return li;
  }
  function render(doc){
    last=doc;host=doc.role==="host";
    scanBox.hidden=!(host&&doc.scan&&doc.scan.supported);
    if(!scanBox.hidden){
      scanText.textContent=doc.scan.enabled?doc.scan.note:"Local network scanning is off. Only devices SmoothCast already discovers are listed.";
      scanBtn.textContent=doc.scan.enabled?"Turn scanning off":"Turn scanning on";
      scanBtn.dataset.next=doc.scan.enabled?"off":"on";
    }
    notes.replaceChildren(...(doc.notices||[]).map(t=>el("p","sv-note",t)));
    if(doc.state==="unavailable"){
      body.replaceChildren(el("p","sv-note","Discovery is not available on this computer, so this view cannot tell you what is on your network. This is not the same as nothing being there."));
      age.textContent="";return;
    }
    const parts=[];
    for(const g of doc.groups){
      if(!g.entries.length&&!(g.id==="smoothcast"||g.id==="cast"||g.id==="dlna"))continue;
      const sec=el("section","sv-group"),h=el("h4","",g.label);
      sec.append(h);
      if(g.entries.length){const ul=el("ul","sv-cards");for(const e of g.entries)ul.append(card(e));sec.append(ul)}
      else sec.append(el("p","sv-empty","None reported in the last look. "+doc.empty_note));
      parts.push(sec);
    }
    body.replaceChildren(...parts);
    age.textContent=(host?"Host view · ":"")+"Updated "+new Date().toLocaleTimeString();
  }
  scanBtn.addEventListener("click",async()=>{
    scanBtn.disabled=true;
    try{
      await post("/api/survey",{scan:scanBtn.dataset.next==="on"});retryAt=0;await poll()
    }catch(error){/* the next poll shows the real state */}
    finally{scanBtn.disabled=false}
  });
  async function poll(){
    if(request||!visible()||Date.now()<retryAt)return;
    const controller=request=new AbortController();
    try{
      const r=await fetch("/api/survey",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if(r.status===429){const s=Math.min(60,Math.max(1,Math.ceil(Number(r.headers.get("Retry-After"))||1)));retryAt=Date.now()+s*1000;return}
      if(!r.ok){failures=Math.min(failures+1,4);retryAt=Date.now()+Math.min(60000,5000*2**failures);
        if(!last)body.replaceChildren(el("p","sv-note","This view could not be loaded right now. Retrying."));return}
      failures=0;retryAt=0;render(await r.json());
    }catch(error){if(error&&error.name!=="AbortError"){failures=Math.min(failures+1,4);retryAt=Date.now()+Math.min(60000,5000*2**failures)}}
    finally{if(request===controller)request=null}
  }
  window.addEventListener("sc-rejoined",()=>{request?.abort();request=null;failures=0;retryAt=0;poll()});
  function sync(){clearInterval(timer);timer=setInterval(poll,15000);poll()}
  new MutationObserver(()=>poll()).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)poll()});
  sync();
})();
</script>
"""
