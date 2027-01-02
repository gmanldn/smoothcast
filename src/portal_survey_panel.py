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
#roomSurvey .sv-badge{font-size:.69rem;font-weight:650;border:var(--hair);border-radius:var(--sc-radius-pill);padding:1px 8px;margin-left:6px;white-space:nowrap}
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
  const meshSlot=document.getElementById("meshLanSurvey");
  const meshState=document.getElementById("meshLanSurveyState");
  const meshSummary=document.getElementById("meshLanSurveySummary");
  const meshNotices=document.getElementById("meshLanSurveyNotices");
  const meshGroups=document.getElementById("meshLanSurveyGroups");
  const filter=document.getElementById("meshSurveyFilter"),clear=document.getElementById("meshSurveyClear");
  const map=document.getElementById("netMap"),mapCard=map?.closest(".net-card");
  if(meshSlot&&mapCard&&meshSlot.parentElement!==mapCard)mapCard.append(meshSlot);
  slot.setAttribute("aria-labelledby","roomSurveyHeading");
  const head=el("div","sv-head"),title=el("h3","","Around this room"),age=el("span","sv-age","");
  title.id="roomSurveyHeading";head.append(title,age);
  const intro=el("p","field-hint","What this room has found on your network: SmoothCast computers, TVs and speakers it discovers, and (for the host) other devices.");
  const notes=el("div"),body=el("div"),scanBox=el("div","sv-note");scanBox.hidden=true;body.setAttribute("aria-live","polite");
  const scanText=el("span"),scanBtn=el("button","secondary","");scanBtn.type="button";scanBox.append(scanText," ",scanBtn);
  slot.replaceChildren(head,intro,scanBox,notes,body);
  let timer=null,opened=0,request=null,failures=0,retryAt=0,last=null,host=false,surveySession=null;
  const visible=()=>!document.hidden&&!dash.hidden&&[slot,meshSlot].some(target=>target&&target.offsetParent!==null);
  const ago=s=>s<10?"just now":s<90?s+" s ago":Math.round(s/60)+" min ago";
  const plural=(n,word)=>n+" "+word+(n===1?"":"s");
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
  function meshCard(e,unconfirmed){
    const li=el("li","mesh-survey-node"),dot=el("span","mesh-survey-dot"+(e.status==="away"?" away":""));
    dot.setAttribute("aria-hidden","true");
    const name=el("span","mesh-survey-name",e.name);
    li.append(dot,name,el("span","mesh-survey-badge",e.presence==="mesh"?"On the mesh":"Seen on LAN"));
    const meta=[e.what,e.ip,unconfirmed?"Last reported":e.status==="away"?"Not seen lately":"Online",ago(e.age_s)];
    li.append(el("span","mesh-survey-meta",meta.filter(Boolean).join(" · ")));
    return li;
  }
  function updateSurvey(){
    if(clear)clear.disabled=!filter?.value;
    if(last&&surveySession===(typeof csrf==="undefined"?"":csrf))renderMesh(last);
  }
  filter?.addEventListener("input",updateSurvey);
  clear?.addEventListener("click",()=>{
    filter.value="";
    updateSurvey();
    filter.focus();
  });
  function renderMesh(doc){
    if(!meshSlot||!meshGroups)return;
    const groups=Array.isArray(doc.groups)?doc.groups:[],entries=groups.flatMap(g=>Array.isArray(g.entries)?g.entries:[]);
    const total=Number.isSafeInteger(doc.count)?doc.count:entries.length;
    const query=(filter?.value||"").trim().toLowerCase();
    const terms=query.split(/\s+/);
    const matches=query?groups.map(group=>({...group,entries:(group.entries||[]).filter(entry=>{
      const fields=[group.label,entry.name,entry.presence==="mesh"?"mesh":"lan"];
      if(doc.role==="host")fields.push(entry.what,entry.ip);
      const text=fields.join(" ").toLowerCase();
      return terms.every(term=>text.includes(term));
    })})):groups;
    const count=matches.reduce((sum,group)=>sum+(group.entries?.length||0),0);
    window.scMapSurvey?.(query?{...doc,groups:matches,count}:doc);
    const scan=doc.role==="host"&&doc.scan&&typeof doc.scan==="object"?doc.scan:null;
    meshState&&(meshState.textContent=doc.state==="unavailable"?"Discovery unavailable":doc.state==="partial"?"Partial discovery":plural(total,"device")+" reported");
    if(query&&meshState&&total){
      const status=doc.state==="partial"||doc.state==="unavailable"?" · "+meshState.textContent:"";
      meshState.textContent=count+" of "+total+" devices"+status;
    }
    if(doc.state==="unavailable"&&!total){
      meshSummary&&(meshSummary.textContent="Discovery sources are unavailable on this computer. This view cannot tell you what is on the LAN. Groups show sightings, not links.");
      meshNotices?.replaceChildren(...(doc.notices||[]).map(t=>el("p","mesh-survey-note",t)));
      meshGroups.replaceChildren(el("p","mesh-survey-note","Nothing is shown because discovery is unavailable, not because the LAN is empty."));
      return;
    }
    const notes=[];
    if(doc.state==="partial"||doc.state==="unavailable")notes.push(...(doc.notices||[]));
    if(scan&&scan.supported&&!scan.enabled)notes.push("Optional host scan is off; existing discovery results are still shown.");
    else if(scan&&!scan.supported)notes.push("Optional host scanning is unavailable; existing discovery results are still shown.");
    meshNotices?.replaceChildren(...notes.map(t=>el("p","mesh-survey-note",t)));
    const summary=doc.state==="unavailable"
      ?plural(total,"device")+" remains from the last survey; current presence cannot be confirmed. Groups show sightings, not links."
      :[plural(total,"device")+" currently reported",scan&&scan.enabled?"including the host's optional LAN scan":"from existing discovery", "groups show sightings, not device-to-device links", "silent or isolated devices may be missed"].join(" · ");
    if(meshSummary)meshSummary.textContent=summary;
    const shown=[];
    for(const group of matches){
      const list=Array.isArray(group.entries)?group.entries:[];
      if(!list.length)continue;
      const section=el("section","mesh-survey-group"),heading=el("h4","",group.label+" · "+list.length),items=el("ul","mesh-survey-list");
      items.setAttribute("aria-label",group.label);
      for(const entry of list.slice(0,96))items.append(meshCard(entry,doc.state==="unavailable"));
      section.append(heading,items);shown.push(section);
    }
    if(query&&total&&!count)shown.push(el("p","mesh-survey-note","No matching devices. Clear the filter to see all sightings."));
    if(!shown.length)shown.push(el("p","mesh-survey-note",doc.empty_note||"No devices were reported by the available discovery sources. This does not prove the LAN is empty."));
    meshGroups.replaceChildren(...shown);
  }
  function render(doc){
    const session=typeof csrf==="undefined"?"":csrf;
    if(filter&&last&&(last.role!==doc.role||surveySession!==session))filter.value="";
    surveySession=session;
    last=doc;host=doc.role==="host";
    if(filter)filter.placeholder=host?"Find device, group or IP":"Find a device or group";
    updateSurvey();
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
    const controller=request=new AbortController(),session=typeof csrf==="undefined"?"":csrf;
    const current=()=>request===controller&&(typeof csrf==="undefined"?"":csrf)===session;
    try{
      const r=await fetch("/api/survey",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if(!current())return;
      if(r.status===429){const s=Math.min(60,Math.max(1,Math.ceil(Number(r.headers.get("Retry-After"))||1)));retryAt=Date.now()+s*1000;return}
      if(!r.ok){failures=Math.min(failures+1,4);retryAt=Date.now()+Math.min(60000,5000*2**failures);
        if(!last)body.replaceChildren(el("p","sv-note","This view could not be loaded right now. Retrying."));return}
      const doc=await r.json();
      if(current()){failures=0;retryAt=0;render(doc)}
    }catch(error){if(current()&&error&&error.name!=="AbortError"){failures=Math.min(failures+1,4);retryAt=Date.now()+Math.min(60000,5000*2**failures)}}
    finally{if(request===controller)request=null}
  }
  window.addEventListener("sc-rejoined",()=>{
    request?.abort();request=null;failures=0;retryAt=0;last=null;host=false;
    if(filter)filter.value="";
    if(clear)clear.disabled=true;
    window.scMapSurvey?.(null);
    body.replaceChildren();notes.replaceChildren();scanBox.hidden=true;age.textContent="";
    meshGroups?.replaceChildren();meshNotices?.replaceChildren();
    if(meshSummary)meshSummary.textContent="";
    if(meshState)meshState.textContent="Checking discovery…";
    poll();
  });
  function sync(){clearInterval(timer);timer=setInterval(poll,15000);poll()}
  // A pane that is only passed by asks for nothing new; the first list does not wait.
  new MutationObserver(()=>{clearTimeout(opened);if(last)opened=setTimeout(poll,400);else poll()}).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)poll()});
  sync();
})();
</script>
"""
