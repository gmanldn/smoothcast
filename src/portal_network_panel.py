"""Live network map, machine list and link conditions for the Mesh pane (#2093).

Self-hosted markup and script, no external assets, text via ``textContent``.
The map is drawn in the page (so it follows the room theme) from facts the room
already has: mesh node profiles when the mesh runs, SmoothCast computers found
by discovery whether or not they joined, the selected receiver, receivers seen
playing, browser screens and the people in this room. ``/api/network`` adds this
computer's measured link. Everything on the map also appears as text in the
machine list, and state is never carried by colour alone.
"""
from __future__ import annotations


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<style>
#netPanel{display:grid;gap:12px;margin:14px 0 0}
#netPanel .net-card{padding:14px 16px;border:var(--hair);border-radius:var(--r-md);background:var(--input);min-width:0}
#netPanel h3{margin:0 0 4px;font-size:1rem;font-weight:720;color:var(--text)}
#netPanel .net-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap}
#netPanel .net-live{display:inline-flex;align-items:center;gap:7px;font-size:.76rem;font-weight:650;color:var(--muted)}
#netPanel .net-live i{width:8px;height:8px;border-radius:50%;background:var(--ok)}
#netMap{display:block;width:100%;height:auto;margin-top:8px;border-radius:var(--r-md);background:radial-gradient(ellipse at 50% 45%,color-mix(in srgb,var(--boot-glow-from) 30%,transparent),transparent 70%),var(--bg)}
#netMapScroll{overflow:auto;max-height:min(60vh,32rem)}
#netMap{max-width:800px;margin:4px auto}
#netPanel #meshLanSurvey{margin:4px 0;padding-top:4px}
#netPanel .mesh-survey-groups{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:4px 10px}
#netPanel .mesh-survey-list{display:grid;gap:3px;padding:0;margin:0;list-style:none}
#netPanel .mesh-survey-node{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 6px;align-items:center;overflow-wrap:anywhere;font-size:.8rem}
#netPanel .mesh-survey-name{grid-column:1;font-weight:650}
#netPanel .mesh-survey-meta{grid-column:1/-1;color:var(--muted);font-size:.72rem}
#netPanel .mesh-survey-badge{font-size:.7rem}
#netPanel .mesh-survey-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:var(--sc-space-xs)}
#netPanel #meshLanSurvey :is(h3,h4,p){margin:4px 0}
#netPanel .mesh-survey-summary,#netPanel .mesh-survey-note{font-size:.76rem}#netMapScroll:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media(max-width:640px){#netMap{min-width:620px}#netMap text{font-size:14px}#netMap .sub{font-size:12px}}
#netMap text{font-family:var(--font);fill:var(--text);font-size:12px}
#netMap .sub{fill:var(--muted);font-size:10.5px}
#netMap .link{stroke:var(--accent);stroke-width:1.6;opacity:.75;fill:none}
#netMap .link.cast{stroke-width:2.4;opacity:1;stroke-dasharray:7 7}
#netMap .link.quiet{stroke:var(--dim);stroke-dasharray:3 6;opacity:.6}
#netMap .orbit{stroke:var(--line);stroke-width:1;fill:none}
#netMap .orbit.potential{stroke-dasharray:5 7}
#netMap .node{fill:var(--card);stroke:var(--accent);stroke-width:2}
#netMap .node[aria-pressed="true"]{stroke:var(--on-accent);stroke-width:4}
#netMap .node.self{fill:var(--accent)}
#netMap .node.outside{stroke:var(--dim);stroke-dasharray:4 4}
#netMap .halo{fill:var(--accent);opacity:.14}
#netMap .recv{fill:var(--card);stroke:var(--ok);stroke-width:1.8}
#netMap .recv.idle{stroke:var(--dim)}
#netMap .people{fill:var(--vote-on);stroke:var(--card);stroke-width:1.5}
#netMap .on-node{fill:var(--on-accent);font-weight:800;font-size:11px}
@media(prefers-reduced-motion:no-preference){
  #netMap .link.cast{animation:netflow 1.1s linear infinite}
  #netMap .halo{animation:netpulse 2.6s ease-in-out infinite;transform-box:fill-box;transform-origin:center}
}
@keyframes netflow{to{stroke-dashoffset:-14}}
@keyframes netpulse{50%{transform:scale(1.18);opacity:.05}}
#netLegend{display:flex;flex-wrap:wrap;gap:6px 16px;margin:8px 0 0;font-size:.76rem;color:var(--muted)}
#netLegend span{display:inline-flex;align-items:center;gap:6px}
#netLegend i{width:12px;height:12px;border-radius:50%;border:2px solid var(--accent)}
#netLegend .k-self{background:var(--accent)}#netLegend .k-out{border-style:dashed;border-color:var(--dim)}
#netLegend .k-recv{border-color:var(--ok);border-radius:4px}#netLegend .k-people{background:var(--vote-on);border-color:var(--vote-on)}
#netPanel .net-two{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media(min-width:900px){#netPanel .net-two{grid-template-columns:minmax(0,1.25fr) minmax(0,1fr)}}
#netMachines{display:grid;gap:0;margin:6px 0 0;padding:0;list-style:none}
#netMachines li{display:grid;grid-template-columns:12px minmax(0,1fr) auto;gap:2px 10px;align-items:center;padding:10px 0;border-top:var(--hair);min-height:44px}
#netMachines li:first-child{border-top:0}
#netMachines .nm-d{width:10px;height:10px;border-radius:50%;background:var(--ok)}
#netMachines .nm-d.out{background:transparent;border:2px dashed var(--dim)}#netMachines .nm-d.idle{background:var(--dim)}
#netMachines .nm-n{font-weight:650;overflow-wrap:anywhere}
#netMachines .nm-b{font-size:.68rem;font-weight:650;border:var(--hair);border-radius:var(--sc-radius-pill);padding:1px 8px;margin-left:6px;color:var(--muted);white-space:nowrap}
#netMachines .nm-s{grid-column:3;grid-row:1;font-size:.78rem;color:var(--muted);text-align:right}
#netMachines .nm-x{grid-column:2/4;font-size:.8rem;color:var(--muted);overflow-wrap:anywhere}
#netMachines a{color:var(--accent);font-weight:650}
#netPanel .net-inspector{display:grid;gap:10px;margin-top:12px;padding-top:12px;border-top:var(--hair)}
#netPanel .net-inspector-controls{display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
#netPanel .net-inspector-controls>div{display:grid;gap:4px;min-width:0}
#netPanel .net-inspector-controls label{font-size:.76rem;font-weight:650}
#netPanel .net-inspector-controls input,#netPanel .net-inspector-controls select{box-sizing:border-box;width:100%;min-height:44px}
#netPanel .net-inspector-detail{padding:10px 12px;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--card);min-width:0}
#netPanel .net-inspector-detail h4{margin:0;font-size:.92rem;overflow-wrap:anywhere}
#netPanel .net-inspector-detail p{margin:4px 0 8px;color:var(--muted);font-size:.8rem;overflow-wrap:anywhere}
#netPanel #netNodeFacts{display:grid;grid-template-columns:minmax(0,1fr);gap:6px;margin:8px 0 0}
#netPanel #netNodeFacts div{padding:7px 9px;border:var(--hair);border-radius:var(--sc-radius-sm);min-width:0}
#netPanel #netNodeFacts dt{font-size:.66rem;font-weight:750;letter-spacing:.06em;text-transform:uppercase;color:var(--dim)}
#netPanel #netNodeFacts dd{margin:3px 0 0;font-size:.82rem;overflow-wrap:anywhere}
#netPanel .net-inspector-events{margin-top:10px;padding-top:9px;border-top:var(--hair)}
#netPanel .net-inspector-events h5{margin:0 0 5px;font-size:.82rem}
#netPanel .net-event-list{display:grid;gap:4px;margin:6px 0 0;padding:0;list-style:none}
#netPanel .net-event-list li{display:grid;grid-template-columns:auto minmax(0,1fr);gap:3px 8px;padding:5px 0;border-top:var(--hair);font-size:.78rem;overflow-wrap:anywhere}
#netPanel .net-event-list time{color:var(--dim);font-variant-numeric:tabular-nums}
#netPanel .net-event-source{color:var(--muted)}
@media(min-width:640px){#netPanel .net-inspector-controls{grid-template-columns:repeat(2,minmax(0,1fr))}#netPanel #netNodeFacts{grid-template-columns:repeat(2,minmax(0,1fr))}}
#netFacts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:8px 0 0}
#netFacts div{padding:10px 12px;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--card);min-width:0}
#netFacts dt{font-size:.68rem;font-weight:750;letter-spacing:.07em;text-transform:uppercase;color:var(--dim)}
#netFacts dd{margin:3px 0 0;font-size:1.02rem;font-weight:700;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
#netFacts dd small{display:block;font-size:.74rem;font-weight:500;color:var(--muted)}
#netVerdict{margin:10px 0 0;color:var(--text);font-weight:600}
#netSignalBar{height:6px;margin-top:6px;border-radius:var(--sc-radius-pill);background:var(--line);overflow:hidden}
#netSignalBar i{display:block;height:100%;width:0;border-radius:var(--sc-radius-pill);background:var(--accent)}
#meshPanel #meshDiagram{display:none}
/* The machine list above carries every discovered computer and its room link. */
#meshPanel section[aria-labelledby="peerHeading"]{display:none}
</style>
<div id="netPanel">
<section class="net-card" aria-labelledby="netMapHeading"><div class="net-head"><h3 id="netMapHeading">Live map</h3><span class="net-live" id="netLive" role="status"><i aria-hidden="true"></i><span id="netLiveText">Waiting for the room…</span></span></div>
<div id="netMapScroll" tabindex="0" role="region" aria-label="Scrollable live network map"><svg id="netMap" viewBox="0 0 720 400" role="group" aria-labelledby="netMapSummary"><title id="netMapSummary">Map of this room's network</title></svg></div>
<div id="netLegend" aria-hidden="true"><span><i class="k-self"></i>This computer</span><span><i></i>In the mesh</span><span><i class="k-out"></i>Found, not joined</span><span><i class="k-recv"></i>TV, speaker or screen</span><span><i class="k-people"></i>People here</span></div></section>
<div class="net-two">
<section class="net-card" aria-labelledby="netMachinesHeading"><div class="net-head"><h3 id="netMachinesHeading">Machines on your network</h3><span id="netMachineCount" class="net-live"></span></div>
<p class="field-hint">SmoothCast computers found on your network appear here even before they join the mesh. Joined computers show a target count; select one below to inspect its reported targets.</p>
<ul id="netMachines" aria-label="Machines on your network"><li><span class="nm-d idle" aria-hidden="true"></span><span class="nm-n">Looking…</span></li></ul>
<section class="net-inspector" aria-labelledby="netInspectorHeading"><div><h4 id="netInspectorHeading">Inspect a mesh computer</h4>
<div class="net-inspector-controls"><div><label for="netNodeSearch">Search mesh computers</label><input id="netNodeSearch" type="search" maxlength="120" autocomplete="off" placeholder="Name, role, platform or capability" aria-describedby="netNodeSearchHint"></div>
<div><label for="netNodeSelect">Select a mesh computer</label><select id="netNodeSelect" aria-controls="netNodeDetail" disabled><option value="">Waiting for mesh details…</option></select></div>
<div><label for="netNodeState">Filter by mesh state</label><select id="netNodeState" aria-describedby="netNodeSearchHint"><option value="">All states</option><option value="joined">Joined</option><option value="leaving">Leaving</option></select></div>
<div><label for="netNodeRole">Filter by role</label><select id="netNodeRole" aria-describedby="netNodeSearchHint"><option value="">All roles</option></select></div>
<div><label for="netNodePlatform">Filter by platform</label><select id="netNodePlatform" aria-describedby="netNodeSearchHint"><option value="">All platforms</option></select></div>
<div><label for="netNodeCapability">Filter by capability</label><select id="netNodeCapability" aria-describedby="netNodeSearchHint"><option value="">All capabilities</option></select></div></div>
<p id="netNodeSearchHint" class="field-hint">Search and filters use reported profile facts shared with this room. Selecting a computer only opens its reported details.</p><p id="netNodeCount" class="field-hint" role="status" aria-live="polite"></p></div>
<section id="netNodeDetail" class="net-inspector-detail" role="region" aria-labelledby="netNodeName"><h4 id="netNodeName">No mesh details yet</h4><p id="netNodeSummary">Waiting for a mesh profile.</p><dl id="netNodeFacts"></dl>
<section class="net-inspector-events" aria-labelledby="netNodeEventsHeading"><h5 id="netNodeEventsHeading">Recent network events</h5><p class="field-hint">Observed from the existing mesh and room feeds. Names and file titles are omitted; a transfer leaving the feed does not establish its outcome.</p><p id="netNodeEventStatus" role="status" aria-live="polite">Waiting for reportable events.</p><ol id="netNodeEvents" class="net-event-list" role="log" aria-live="polite" aria-relevant="additions" aria-label="Recent network events"></ol></section></section></section></section>
<section class="net-card" aria-labelledby="netLinkHeading"><div class="net-head"><h3 id="netLinkHeading">Network right now</h3><span id="netLinkAge" class="net-live"></span></div>
<dl id="netFacts">
<div><dt>Connection</dt><dd id="netKind">—</dd></div>
<div><dt>Address</dt><dd id="netAddress">—</dd></div>
<div><dt>Receiving</dt><dd id="netDown">—</dd></div>
<div><dt>Sending</dt><dd id="netUp">—</dd></div>
<div><dt>Wi-Fi signal</dt><dd id="netSignal">—</dd><div id="netSignalBar" hidden><i></i></div></div>
<div><dt>Devices heard lately</dt><dd id="netNeighbours">—</dd></div>
<div><dt>Background transfers</dt><dd id="netBackgroundActive">—</dd></div>
<div><dt>Background payload sent</dt><dd id="netBackgroundBytes">—</dd></div>
<div><dt>Last pacing ceiling</dt><dd id="netBackgroundRate">—</dd></div>
<div><dt>Total pacing wait</dt><dd id="netBackgroundWait">—</dd></div>
</dl>
<p class="field-hint">Local background acquisition only · <span id="netBackgroundState">Unavailable</span>. Totals since the worker started; ceiling is not measured throughput.</p>
<p id="netVerdict" role="status" aria-live="polite">Measuring this computer's link…</p>
<p class="field-hint">Read from this computer's own counters every few seconds while this pane is open. Nothing is pinged or scanned, and a dash means the system did not report that reading.</p></section>
</div></div>
<script>
(function(){
  const map=document.getElementById("netMap"),dash=document.getElementById("dashboard");
  if(!map||!dash||!map.namespaceURI)return;
  const NS=map.namespaceURI,$=id=>document.getElementById(id);
  const put=(id,text)=>{const n=$(id);if(n&&n.textContent!==String(text))n.textContent=String(text)};
  let room=null,roomSession=null,profiles=null,profileSession=null,profileAt=null,selectedNodeId="",inspectorDrawn="",net=null,netAt=null,netSession=null,timer=null,request=null,drawn="";
  // Three missed 10-second profile refreshes make the current sample last known.
  const MAX_TIMELINE=24,PROFILE_LAST_KNOWN_MS=30000,timeline=[],timelineKeys=new Set(),meshPresence=new Map();
  let timelineSession=null,transferStates=null,acquisitionStates=null,linkStates=null,eventCounter=0;
  const visible=()=>!dash.hidden&&dash.getAttribute("data-room-blade")==="meshPanel";
  const svg=(tag,attrs,text)=>{const n=document.createElementNS(NS,tag);for(const k in attrs)n.setAttribute(k,attrs[k]);if(text!==undefined)n.textContent=text;return n};
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const short=(text,max)=>{text=String(text||"");return text.length>max?text.slice(0,max-1)+"…":text};
  const rate=bps=>!Number.isFinite(bps)?"—":bps>=1e9?(bps/1e9).toFixed(2)+" Gb/s":bps>=1e6?(bps/1e6).toFixed(1)+" Mb/s":bps>=1e3?Math.round(bps/1e3)+" kb/s":Math.round(bps)+" b/s";
  const plural=(n,word)=>n+" "+word+(n===1?"":"s");
  function clearTelemetry(){
    timeline.splice(0);timelineKeys.clear();meshPresence.clear();transferStates=null;acquisitionStates=null;linkStates=null;eventCounter=0;
    const list=$("netNodeEvents");if(list)list.replaceChildren();
    put("netNodeEventStatus","No network events reported yet.");
  }
  function ensureTimelineSession(session){
    if(timelineSession===session)return;
    timelineSession=session;clearTelemetry();
  }
  function syncPortalSession(session){
    ensureTimelineSession(session);
    let changed=false;
    if(roomSession!==null&&roomSession!==session){window.scMapSurvey(null);room=null;drawn="";changed=true}
    roomSession=session;
    if(profileSession!==session){
      if(profileSession!==null)changed=true;
      profileSession=session;profiles=null;profileAt=null;selectedNodeId="";inspectorDrawn="";
      const search=$("netNodeSearch");if(search)search.value="";
      for(const id of ["netNodeState","netNodeRole","netNodePlatform","netNodeCapability"]){const filter=$(id);if(filter)filter.value=""}
    }
    return changed;
  }
  function addTimeline(key,source,text){
    if(typeof key!=="string"||timelineKeys.has(key))return;
    const item={key,source,text,at:Date.now()},list=$("netNodeEvents");
    if(timeline.length>=MAX_TIMELINE){const removed=timeline.shift();timelineKeys.delete(removed.key);if(list&&list.firstElementChild)list.removeChild(list.firstElementChild)}
    timeline.push(item);timelineKeys.add(key);
    if(list){
      const row=el("li"),time=el("time","",new Date(item.at).toLocaleTimeString());
      time.dateTime=new Date(item.at).toISOString();
      row.append(time,el("span","net-event-source",source+" · "+text));list.append(row);
    }
    put("netNodeEventStatus",plural(timeline.length,"recent network event"));
  }
  const STAGE_LABELS=Object.freeze({receiving:"Receiving",buffering:"Buffering",verifying:"Verifying",submitting:"Handing off",awaiting_acceptance:"Awaiting host",receipt_pending:"Receipt pending",pending:"Pending",blocked:"Waiting for a worker",resolving:"Resolving",downloading:"Downloading",queueing:"Queueing"});
  function stageLabel(stage){return Object.prototype.hasOwnProperty.call(STAGE_LABELS,stage)?STAGE_LABELS[stage]:"Status reported"}
  function observeRoomTransfers(state){
    if(!state||!Array.isArray(state.room_transfers))return;
    const current=new Map();
    for(const row of state.room_transfers.slice(0,24)){
      if(!row||typeof row.id!=="string"||!row.id)continue;
      const stage=typeof row.stage==="string"?row.stage:"reported";current.set(row.id,stage);
      if(transferStates){
        const before=transferStates.get(row.id);
        if(before===undefined)addTimeline("room-transfer:"+(++eventCounter),"Room transfer",stage==="reported"?"A transfer was reported":"A transfer became active");
        else if(before!==stage)addTimeline("room-transfer:"+(++eventCounter),"Room transfer","Status changed · "+stageLabel(stage));
      }
    }
    if(transferStates)for(const id of transferStates.keys())if(!current.has(id))addTimeline("room-transfer:"+(++eventCounter),"Room transfer","No longer reported; outcome unknown");
    transferStates=current;
  }
  function observeAcquisitions(state){
    const feed=state&&state.mesh_link_activity;
    if(!feed||feed.available!==true||!Array.isArray(feed.nodes))return;
    const current=new Map(acquisitionStates||[]),liveNodes=new Set();
    for(const row of feed.nodes.slice(0,32)){
      if(!row||typeof row.node!=="string"||row.freshness!=="live")continue;
      const node=row.node;liveNodes.add(node);
      for(const key of [...current.keys()])if(key.startsWith(node+"\u0000"))current.delete(key);
      for(const job of Array.isArray(row.jobs)?row.jobs.slice(0,24):[]){
        if(!job||typeof job.id!=="string"||typeof job.stage!=="string")continue;
        const key=node+"\u0000"+job.id,prior=acquisitionStates&&acquisitionStates.get(key);
        current.set(key,job.stage);
        if(acquisitionStates&&prior===undefined)addTimeline("mesh-job:"+(++eventCounter),"Mesh acquisition","A mesh job was reported");
        else if(acquisitionStates&&prior!==undefined&&prior!==job.stage)addTimeline("mesh-job:"+(++eventCounter),"Mesh acquisition","Job status changed · "+stageLabel(job.stage));
      }
    }
    if(acquisitionStates)for(const key of acquisitionStates.keys()){
      const node=key.split("\u0000",1)[0];
      if(liveNodes.has(node)&&!current.has(key))addTimeline("mesh-job:"+(++eventCounter),"Mesh acquisition","Job no longer reported; outcome unknown");
    }
    acquisitionStates=current;
  }
  function observeLinkHealth(nodes){
    const local=(Array.isArray(nodes)?nodes:[]).find(node=>node&&node.role==="This device"&&typeof node.node_id==="string");
    if(!local||!Array.isArray(local.links))return;
    const current=new Map();
    for(const link of local.links){
      if(!link||typeof link.peer!=="string"||typeof link.peer_kind!=="string"||typeof link.healthy!=="boolean")continue;
      const key=link.peer_kind+"\u0000"+link.peer;current.set(key,link.healthy);
      if(linkStates&&linkStates.has(key)&&linkStates.get(key)!==link.healthy){
        addTimeline("local-link:"+(++eventCounter),"This computer's link",link.healthy?"Measured link recovered":"Measured link degraded");
      }
    }
    linkStates=current;
  }
  function observeMeshEvents(msg,cursor){
    if(!msg||typeof msg!=="object")return;
    if(msg.type==="snapshot"){
      meshPresence.clear();
      for(const node of Array.isArray(msg.nodes)?msg.nodes.slice(0,256):[])if(node&&typeof node.node_id==="string")meshPresence.set(node.node_id,true);
      return;
    }
    if(msg.type!=="delta")return;
    const changes=Array.isArray(msg.changes)?msg.changes.slice(0,64):[],eventCursor=String(cursor||Date.now()).slice(0,80);
    changes.forEach((change,index)=>{
      if(!change||typeof change.node_id!=="string")return;
      const wasPresent=meshPresence.get(change.node_id),key="mesh-feed:"+eventCursor+":"+index;
      if(change.kind==="removed"){
        if(wasPresent===true)addTimeline(key,"Mesh feed","A mesh computer left");
        rememberMeshPresence(change.node_id,false);
      }else if(change.node&&typeof change.node==="object"){
        if(change.kind==="added")addTimeline(key,"Mesh feed",wasPresent===false?"A mesh computer rejoined":"A mesh computer joined");
        else if(change.kind==="updated"&&wasPresent===true&&visibleChange(change.sections))addTimeline(key,"Mesh feed","A mesh computer's reported status changed");
        rememberMeshPresence(change.node_id,true);
      }
    });
  }
  // Link ages and shared sources never reach this page; only they changing is not news.
  function visibleChange(sections){return !Array.isArray(sections)||sections.some(name=>name!=="edges"&&name!=="sources")}
  function rememberMeshPresence(id,present){
    meshPresence.set(id,present);
    while(meshPresence.size>256)meshPresence.delete(meshPresence.keys().next().value);
  }
  function fillFilter(id,values,allText){
    const select=$(id);if(!select)return "";
    const selected=select.value||"",items=[...new Set(values.filter(value=>typeof value==="string"&&value.trim()).map(value=>value.trim()))]
      .sort((a,b)=>a.localeCompare(b,undefined,{sensitivity:"base"}));
    const signature=JSON.stringify(items);
    if(select.dataset.signature!==signature){
      const options=[el("option","",allText),...items.map(value=>el("option","",value))];
      options[0].value="";for(let index=1;index<options.length;index++)options[index].value=items[index-1];
      select.replaceChildren(...options);select.dataset.signature=signature;
    }
    select.value=items.includes(selected)?selected:"";
    return select.value;
  }
  function elapsedAge(at){
    const elapsed=Date.now()-at;if(!Number.isFinite(at)||!Number.isFinite(elapsed)||elapsed<0)return "Unknown · local clock changed";
    const seconds=Math.floor(elapsed/1000),received="Received by this browser "+(seconds<60?seconds+" s ago":Math.floor(seconds/60)+" min ago");return elapsed>=PROFILE_LAST_KNOWN_MS?"Last known · "+received:received;
  }
  function roomTransferSummary(state){
    if(!state||!Array.isArray(state.room_transfers))return "Not reported";
    const counts=new Map();
    for(const transfer of state.room_transfers.slice(0,24)){
      if(!transfer||typeof transfer.stage!=="string")continue;
      counts.set(stageLabel(transfer.stage),(counts.get(stageLabel(transfer.stage))||0)+1);
    }
    const total=[...counts.values()].reduce((sum,count)=>sum+count,0);
    return total?plural(total,"room transfer")+" · "+[...counts].map(([stage,count])=>stage+" "+count).join(", "):"No active room transfers reported";
  }
  function acquisitionSummary(nodeId,state){
    const feed=state&&state.mesh_link_activity;
    if(!feed||feed.available!==true||!Array.isArray(feed.nodes))return "Unavailable";
    const row=feed.nodes.slice(0,32).find(item=>item&&item.node===nodeId);
    if(!row)return "Not reported";
    const jobs=Array.isArray(row.jobs)?row.jobs.slice(0,24):[];
    if(row.freshness!=="live")return (row.freshness==="stale"?"Last known":"Not current")+" · "+plural(jobs.length,"job");
    if(!jobs.length)return "No active jobs reported";
    const counts=new Map();for(const job of jobs)if(job&&typeof job.stage==="string"){
      const stage=stageLabel(job.stage);counts.set(stage,(counts.get(stage)||0)+1);
    }
    return plural(jobs.length,"active job")+(counts.size?" · "+[...counts].map(([stage,count])=>stage+" "+count).join(", "):"");
  }
  // "Lounge TV (cast, ready)" -> name, kind, state. Profiles give receivers as one phrase.
  function target(text){const m=/^(.*) \(([^,()]*), ([^()]*)\)$/.exec(String(text));return m?{name:m[1],kind:m[2],state:m[3]}:{name:String(text),kind:"",state:""}}
  function model(){
    const state=room||{},nodes=Array.isArray(profiles)?profiles:[];
    const mine=nodes.find(n=>n.role==="This device")||null;
    const roomName=state.room&&typeof state.room.name==="string"&&state.room.name.trim()?state.room.name:"This computer";
    const people=state.room&&Array.isArray(state.room.participants)?state.room.participants.filter(p=>p.online).length:0;
    const receivers=new Map();
    const note=(name,fields)=>{if(!name)return;receivers.set(name,{name,kind:"",state:"",playing:"",selected:false,...(receivers.get(name)||{}),...fields})};
    for(const t of (mine?mine.targets:[])||[]){const r=target(t);note(r.name,{kind:r.kind,state:r.state})}
    for(const a of Array.isArray(state.network_activity)?state.network_activity:[])note(a.receiver,{kind:a.protocol||"",playing:a.title||"Playing",state:a.state||"playing"});
    for(const s of Array.isArray(state.screens)?state.screens:[])note(s.name||"Browser screen",{kind:"browser screen",state:s.state||"connected"});
    if(state.receiver)note(state.receiver,{selected:true,playing:state.active?(state.title||"Playing"):(receivers.get(state.receiver)||{}).playing||""});
    const others=nodes.filter(n=>n!==mine).map(n=>({id:n.node_id,name:n.name||"SmoothCast computer",joined:true,role:n.role,headline:n.headline||"",platform:n.platform||"",
      capabilities:n.capabilities||[],targets:(n.targets||[]).map(target),clients:(n.clients||[]).length,
      link:(mine&&mine.links||[]).find(l=>l.peer_kind==="node"&&(l.peer===n.node_id||l.peer===n.name))||null}));
    const seen=new Set(others.map(n=>n.name.toLowerCase()));
    const found=net&&Array.isArray(net.peers)?net.peers:Array.isArray(state.peers)?state.peers:[];
    for(const peer of found){
      if(peer.joined===true||seen.has(String(peer.name||"").toLowerCase()))continue;
      others.push({id:peer.id,name:peer.name||"SmoothCast computer",joined:false,version:peer.version||"",compatible:peer.compatible!==false,
        capabilities:peer.capabilities||[],url:peer.url||"",targets:[],clients:0,link:null});
    }
    return {roomName,mine,people,receivers:[...receivers.values()],others,casting:!!state.active,meshRunning:!!(net&&net.mesh_running)||nodes.length>0};
  }
  // Survey sightings have no inferred edges. Keep the measured topology intact.
  let surveyRows=[],surveyLayer=null,mapWidth=720,mapHeight=400;
  function paintSurvey(){
    surveyLayer?.remove();
    surveyLayer=null;
    const columns=Math.floor(mapWidth/180);
    const extra=surveyRows.length?26+Math.ceil(surveyRows.length/columns)*36:0;
    map.setAttribute("viewBox",`0 0 ${mapWidth} ${mapHeight+extra}`);
    map.style.height=mapWidth>720?(mapHeight+extra)+"px":"";
    if(!extra)return;
    surveyLayer=svg("g",{class:"lan-sightings",role:"group","aria-label":"LAN survey"});
    surveyLayer.append(svg("text",{x:10,y:mapHeight+16},"LAN survey · "+surveyRows.length+" sightings"));
    surveyRows.forEach(({name,kind,away},index)=>{
      const x=10+index%columns*180,y=mapHeight+36+Math.floor(index/columns)*36;
      const item=svg("svg",{x,y:y-15,width:174,height:34,overflow:"hidden","aria-label":name+" · "+kind});
      item.append(svg("title",{},name+" · "+kind),
        svg("circle",{cx:4,cy:13,r:3,class:away?"node outside":"recv"}),
        svg("text",{x:14,y:15},short(name,17)),
        svg("text",{x:14,y:28,class:"sub"},kind));
      surveyLayer.append(item);
    });
    map.append(surveyLayer);
  }
  window.scMapSurvey=doc=>{
    const next=[];
    for(const group of doc?.groups||[]){
      if(doc.role!=="host"&&!["smoothcast","cast","dlna"].includes(group.id))continue;
      for(const entry of group.entries||[]){
        if(next.length>=96)break;
        const away=entry.status==="away"||doc.state==="unavailable";
        const kind=(entry.presence==="mesh"?"Mesh":"LAN")+(away?" · last seen":" · seen");
        next.push({name:String(entry.name||group.label),kind,away});
      }
    }
    if(JSON.stringify(next)===JSON.stringify(surveyRows))return;
    surveyRows=next;
    paintSurvey();
  };
  function drawMap(m){
    const joined=m.others.filter(n=>n.joined).slice(0,32),potential=m.others.filter(n=>!n.joined).slice(0,16);
    const nodes=[...joined,...potential],dense=nodes.length>8,W=dense?2400:720,H=dense?620:400,cx=W/2,cy=H/2,parts=[];
    const label=(x,y,text,cls,anchor)=>svg("text",{x,y,"text-anchor":anchor||"middle",...(cls?{class:cls}:{})},text);
    const around=(count,index,radius,ox,oy,from,sweep)=>{const a=from+(count===1?sweep/2:sweep*index/(count-1));return [ox+radius*Math.cos(a),oy+radius*Math.sin(a)]};
    const angleFor=id=>{let hash=2166136261;for(const char of String(id)){hash^=char.charCodeAt(0);hash=Math.imul(hash,16777619)}return (hash>>>0)/4294967296*Math.PI*2};
    map.setAttribute("viewBox",`0 0 ${W} ${H}`);
    map.style.maxWidth=dense?"none":"";
    map.style.width=dense?W+"px":"";map.style.height=dense?H+"px":"";
    const recv=m.receivers.slice(0,6);
    if(joined.length)parts.push(svg("ellipse",{cx,cy,rx:dense?470:250,ry:dense?180:150,class:"orbit joined"}));
    if(potential.length)parts.push(svg("ellipse",{cx,cy,rx:dense?930:280,ry:dense?250:170,class:"orbit potential"}));
    // Receivers fan out below this computer; other computers sit on the outer ring above and beside it.
    recv.forEach((r,i)=>{
      const [x,y]=around(recv.length,i,118,cx,cy,Math.PI*.18,Math.PI*.64);
      const live=!!r.playing;
      parts.push(svg("line",{x1:cx,y1:cy,x2:x,y2:y,class:"link"+(r.selected&&m.casting?" cast":live||r.selected?"":" quiet")}));
      const box=svg("rect",{x:x-15,y:y-11,width:30,height:22,rx:5,class:"recv"+(live||r.selected?"":" idle")});
      box.append(svg("title",{},r.name+(r.playing?" — "+r.playing:r.state?" — "+r.state:"")));
      parts.push(box,label(x,y+27,short(r.name,20)),label(x,y+40,short(r.playing?"Playing":r.selected?"Selected":r.state||r.kind||"Seen",22),"sub"));
    });
    nodes.forEach((n,i)=>{
      const a=dense?angleFor(n.id||n.name):Math.PI+(nodes.length===1?Math.PI/2:Math.PI*i/(nodes.length-1));
      const rx=dense?(n.joined?470:930):(n.joined?250:280),ry=dense?(n.joined?180:250):(n.joined?150:170);
      const x=cx+rx*Math.cos(a),y=cy+ry*Math.sin(a);
      // Membership or discovery alone does not prove a direct edge. Draw only
      // the local node's measured peer observation; candidates remain unlinked.
      if(n.joined&&n.link){
        parts.push(svg("line",{x1:cx,y1:cy,x2:x,y2:y,class:"link"+(n.link.healthy?"":" quiet")}));
        if(n.link.text)parts.push(label((cx+x)/2,(cy+y)/2-6,short(n.link.text,18),"sub"));
      }
      const selected=n.joined&&n.id===selectedNodeId;
      const dot=svg("circle",{cx:x,cy:y,r:17,class:"node"+(n.joined?"":" outside"),
        ...(n.joined&&n.id?{"data-node-id":n.id,tabindex:"0",role:"button","aria-pressed":String(selected),
          "aria-label":n.name+" · "+(n.role||"Mesh computer")+" · select details"}:
          !n.joined&&n.id?{"data-candidate-id":n.id,"aria-label":n.name+" · found, not joined"}:{})});
      dot.append(svg("title",{},n.name+(n.joined?" — in the mesh":" — found, not joined")));
      if(n.joined&&n.id){
        dot.addEventListener("click",()=>selectMapNode(n.id));
        dot.addEventListener("keydown",event=>{
          if(event.key==="Enter"||event.key===" "){event.preventDefault();selectMapNode(n.id)}
        });
      }
      parts.push(dot);
      if(!dense||selected){
        const side=x<cx-40?"end":x>cx+40?"start":"middle",lx=side==="end"?x-24:side==="start"?x+24:x,ly=side==="middle"?y-26:y-2;
        parts.push(label(lx,ly,short(n.name,22),"",side),label(lx,ly+13,n.joined?short(plural(n.targets.length,"target")+" · "+plural(n.clients,"client"),26):"Not joined","sub",side));
      }
      (dense&& !selected?[]:n.targets.slice(0,4)).forEach((t,j)=>{
        const ta=a+(j-1.5)*.42,tx=x+38*Math.cos(ta),ty=y+38*Math.sin(ta);
        const small=svg("rect",{x:tx-6,y:ty-5,width:12,height:10,rx:2,class:"recv"+(t.state==="ready"||t.state==="busy"?"":" idle")});
        small.append(svg("title",{},t.name+" — "+(t.state||"seen")));parts.push(small);
      });
    });
    parts.push(svg("circle",{cx,cy,r:44,class:"halo"}),svg("circle",{cx,cy,r:27,class:"node self"}));
    parts[parts.length-1].append(svg("title",{},m.roomName+" — this computer"));
    parts.push(label(cx,cy+4,"YOU","on-node"),label(cx,cy-40,short(m.roomName,26)));
    if(m.people){
      parts.push(svg("circle",{cx:cx+30,cy:cy-22,r:11,class:"people"}),label(cx+30,cy-18,String(m.people),"on-node"));
      parts[parts.length-2].append(svg("title",{},plural(m.people,"person")+" in this room"));
    }
    const omitted=m.others.length-nodes.length;
    const title=svg("title",{id:"netMapSummary"},"Map: "+m.roomName+" with "+plural(m.others.filter(n=>n.joined).length,"mesh computer")+", "+
      plural(m.others.filter(n=>!n.joined).length,"computer")+" found but not joined, "+plural(m.receivers.length,"receiver")+" and "+plural(m.people,"person")+" here."+
      (omitted?" Showing "+nodes.length+" nodes; the remaining "+plural(omitted,"computer")+" are in the list below.":""));
    map.replaceChildren(title,...parts);
    mapWidth=W;mapHeight=H;
    if(surveyRows.length)paintSurvey();
    // On a phone the map is wider than the card: start centred on this computer.
    const scroller=$("netMapScroll");if(scroller&&!scroller.dataset.centred&&scroller.scrollWidth>scroller.clientWidth){scroller.dataset.centred="1";scroller.scrollLeft=(scroller.scrollWidth-scroller.clientWidth)/2}
  }
  function machineRow(dotClass,name,badge,stateText,detail,link){
    const row=el("li"),dot=el("span","nm-d"+(dotClass?" "+dotClass:""));dot.setAttribute("aria-hidden","true");
    const title=el("span","nm-n",name);if(badge)title.append(el("span","nm-b",badge));
    stateText=String(stateText||"");
    row.append(dot,title,el("span","nm-s",stateText.charAt(0).toUpperCase()+stateText.slice(1)));
    if(detail||link){
      const extra=el("span","nm-x",detail||"");
      if(link){const a=el("a","",link.text);a.href=link.href;a.rel="noreferrer";if(detail)extra.append(" · ");extra.append(a)}
      row.append(extra);
    }
    return row;
  }
  function drawMachines(m){
    const rows=[],link=net&&net.link;
    rows.push(machineRow("",m.roomName,"This computer",m.casting?"Casting":"Online",
      [m.mine&&m.mine.headline,link&&link.interface?(link.kind==="wifi"?"Wi-Fi":link.kind==="wired"?"Wired":"Network")+" "+link.interface:"",link&&link.address].filter(Boolean).join(" · ")));
    // Keep per-target detail in the inspector; summarize one row per computer.
    for(const n of m.others){
      if(n.joined)rows.push(machineRow("",n.name,n.role==="Primary"?"Mesh · coordinating":"In the mesh",n.link&&n.link.text?n.link.text:"Online",
        [n.headline,n.platform,(n.capabilities||[]).slice(0,4).join(", "),Array.isArray(n.targets)&&n.targets.length?plural(n.targets.length,"reported target"):""].filter(Boolean).join(" · ")));
      else rows.push(machineRow("out",n.name,"Found · not joined",n.compatible?"Can join":"Needs an update",
        [n.version?"v"+n.version:"",n.compatible?"Compatible with this room":"Its version cannot join this mesh yet",(n.capabilities||[]).slice(0,4).join(", ")].filter(Boolean).join(" · "),
        /^http:\/\/[0-9.]+:\d+\/$/.test(n.url||"")?{text:"Open its room",href:n.url}:null));
    }
    for(const r of m.receivers)rows.push(machineRow(r.playing||r.selected?"":"idle",r.name,r.kind||"Receiver",r.playing?"Playing":r.selected?"Selected":r.state||"Seen",
      r.playing?short(r.playing,80):r.selected?"This room's selected TV or speaker":""));
    $("netMachines").replaceChildren(...rows);
    const away=m.others.filter(n=>!n.joined).length;
    put("netMachineCount",plural(rows.length,"machine")+(away?" · "+away+" not joined":""));
  }
  function drawNodeInspector(){
    const search=$("netNodeSearch"),select=$("netNodeSelect"),name=$("netNodeName"),summary=$("netNodeSummary"),facts=$("netNodeFacts");
    if(!search||!select||!name||!summary||!facts)return;
    const all=(Array.isArray(profiles)?profiles:[]).filter(n=>n&&typeof n.node_id==="string");
    const query=String(search.value||"").trim().toLocaleLowerCase();
    const stateFilter=$("netNodeState")?.value||"";
    const roleFilter=fillFilter("netNodeRole",all.map(n=>n.role),"All roles");
    const platformFilter=fillFilter("netNodePlatform",all.map(n=>n.platform),"All platforms");
    const capabilityFilter=fillFilter("netNodeCapability",all.flatMap(n=>Array.isArray(n.capabilities)?n.capabilities:[]),"All capabilities");
    const nodes=all.filter(n=>[
      n.name,n.role,n.platform,n.version,n.headline,n.uptime,
      ...(Array.isArray(n.capabilities)?n.capabilities:[]),
      ...(Array.isArray(n.targets)?n.targets:[]),
    ].filter(value=>typeof value==="string").join(" ").toLocaleLowerCase().includes(query))
      .filter(n=>!stateFilter||(stateFilter==="leaving"?n.role==="Leaving":n.role!=="Leaving"))
      .filter(n=>!roleFilter||n.role===roleFilter)
      .filter(n=>!platformFilter||n.platform===platformFilter)
      .filter(n=>!capabilityFilter||(Array.isArray(n.capabilities)&&n.capabilities.includes(capabilityFilter)));
    nodes.sort((a,b)=>String(a.name||"").localeCompare(String(b.name||""),undefined,{sensitivity:"base"})||a.node_id.localeCompare(b.node_id));
    const optionSignature=JSON.stringify(nodes.map(n=>[n.node_id,n.name,n.role,n.platform,n.version,n.headline,n.uptime,n.capabilities,n.targets]));
    if(select.dataset.signature!==optionSignature){
      select.replaceChildren(...nodes.map(n=>{
        const option=el("option","",String(n.name||"SmoothCast computer"));
        option.value=n.node_id;
        return option;
      }));
      select.dataset.signature=optionSignature;
    }
    const chosen=nodes.find(n=>n.node_id===selectedNodeId)||nodes.find(n=>n.role==="This device")||nodes[0]||null;
    const selection=chosen?chosen.node_id:"",profileAge=elapsedAge(profileAt);
    const renderKey=JSON.stringify([profileSession,profileAt,profileAge,query,stateFilter,roleFilter,platformFilter,capabilityFilter,selection,chosen,
      roomTransferSummary(room),chosen&&acquisitionSummary(chosen.node_id,room)]);
    if(renderKey===inspectorDrawn)return;
    inspectorDrawn=renderKey;
    select.disabled=!chosen;
    if(!chosen){
      selectedNodeId="";select.value="";
      const placeholder=el("option","",all.length?"No computers match":"Waiting for mesh details…");
      placeholder.value="";select.replaceChildren(placeholder);select.dataset.signature=optionSignature;
      name.textContent=all.length?"No computers match":"No mesh details yet";
      summary.textContent=all.length?"Adjust the search or filters to see a mesh computer.":"Mesh profiles are not available yet.";
      facts.replaceChildren();
      put("netNodeCount",all.length?"No computers match the current search and filters":"No mesh computers reported");
      return;
    }
    selectedNodeId=selection;select.value=selection;
    name.textContent=String(chosen.name||"SmoothCast computer");
    put("netNodeCount",plural(nodes.length,"mesh computer")+" match current filters · "+plural(all.length,"mesh computer")+" in feed · selected: "+name.textContent);
    const membership=chosen.role==="Leaving"?"Leaving mesh":"Joined mesh";
    summary.textContent=[membership,chosen.headline].filter(value=>typeof value==="string"&&value).join(" · ")||"Node status not reported";
    const values=(key)=>Array.isArray(chosen[key])?chosen[key].filter(value=>typeof value==="string"&&value):[];
    const links=Array.isArray(chosen.links)?chosen.links.filter(link=>link&&typeof link==="object"):[];
    const privateDetail="Private to each computer";
    const items=[
      ["Mesh membership",membership],
      ["Profile age",profileAge],
      ["Platform",chosen.platform||"Not reported"],
      ["Version / build",chosen.version||"Not reported"],
      ["Reported uptime",chosen.uptime||"Not reported"],
      ["Capabilities",values("capabilities").join(", ")||"Not reported"],
      ["Network addresses",values("addresses").join(", ")||privateDetail],
      ["Mesh and room ports",chosen.ports||"Not reported"],
      ["Discovery source / discovery age","Not reported by the mesh profile"],
      ["Receivers",values("targets").join(", ")||"None reported"],
      ["Room clients",values("clients").join(", ")||"None reported"],
      ["Shared media sources",values("sources").join(", ")||privateDetail],
      ["Measured links / latency",links.map(link=>[link.peer_kind,link.text].filter(value=>typeof value==="string"&&value).join(": ")).filter(Boolean).join(", ")||privateDetail],
      ["Current mesh jobs",acquisitionSummary(chosen.node_id,room)],
      ["Room transfers (not attributed to a mesh node)",roomTransferSummary(room)],
      ["Active data route","Unknown · no complete hop evidence"],
    ];
    facts.replaceChildren(...items.map(([label,value])=>{
      const row=el("div"),term=el("dt","",label),description=el("dd","",String(value));
      row.append(term,description);
      return row;
    }));
  }
  function selectMapNode(id){
    if(!Array.isArray(profiles)||!profiles.some(profile=>profile&&profile.node_id===id))return;
    selectedNodeId=id;
    draw();
  }
  function drawBackground(){
    const b=net&&net.background_transfer;
    const count=b&&b.active_transfers,bytes=b&&b.bytes_sent,ceiling=b&&b.rate_bytes_s,wait=b&&b.pacing_wait_s;
    put("netBackgroundActive",Number.isFinite(count)&&count>=0?String(count):"—");
    put("netBackgroundBytes",Number.isFinite(bytes)&&bytes>=0?(bytes/1048576).toFixed(2)+" MiB":"—");
    put("netBackgroundRate",Number.isFinite(ceiling)&&ceiling>0?rate(ceiling*8):"—");
    put("netBackgroundWait",Number.isFinite(wait)&&wait>=0?wait.toFixed(2)+" s":"—");
    put("netBackgroundState",!b?"Unavailable":failures>0||Date.now()-netAt>15000?"Last known":"Current sample");
  }
  function drawLink(){
    drawBackground();
    const link=net&&net.link;
    if(!link){
      for(const id of ["netKind","netAddress","netDown","netUp","netSignal","netNeighbours"])put(id,"—");
      $("netSignalBar").hidden=true;
      put("netLinkAge","");put("netVerdict","Measuring this computer's link…");return
    }
    put("netKind",!link.available?"—":(link.kind==="wifi"?"Wi-Fi":link.kind==="wired"?"Wired":"Network")+(link.speed_mbps?" · "+(link.speed_mbps>=1000?(link.speed_mbps/1000)+" Gb/s":link.speed_mbps+" Mb/s"):""));
    put("netAddress",link.address+(link.network?"\n"+link.network:""));$("netAddress").style.whiteSpace="pre-line";
    put("netDown",rate(link.rx_bps));put("netUp",rate(link.tx_bps));
    const wifi=link.wifi,bar=$("netSignalBar");
    put("netSignal",wifi&&wifi.quality_percent!==null&&wifi.quality_percent!==undefined?wifi.quality_percent+"%"+(wifi.level_dbm?" · "+wifi.level_dbm+" dBm":""):link.kind==="wired"?"Not Wi-Fi":"—");
    bar.hidden=!(wifi&&Number.isFinite(wifi.quality_percent));
    if(!bar.hidden)bar.firstElementChild.style.width=wifi.quality_percent+"%";
    put("netNeighbours",Number.isFinite(link.neighbours)?String(link.neighbours):"—");
    const stale=failures>0||Date.now()-netAt>15000;
    put("netVerdict",(stale?"Last known · ":"")+(link.summary||""));
    put("netLinkAge",(stale?"Last measured ":"Updated ")+new Date(netAt).toLocaleTimeString());
  }
  function draw(){
    if(!visible())return;
    const session=typeof csrf==="undefined"?"":csrf;
    syncPortalSession(session);
    if(netSession!==null&&(typeof csrf==="undefined"||netSession!==csrf)){net=null;netAt=null;netSession=null}
    observeRoomTransfers(room);observeAcquisitions(room);observeLinkHealth(profiles);
    const m=model();
    if(!selectedNodeId&&m.mine)selectedNodeId=m.mine.node_id;
    const signature=JSON.stringify([m.roomName,m.people,m.receivers,m.others,m.casting,selectedNodeId,m.mine&&m.mine.headline,
      net&&net.link&&[net.link.interface,net.link.address,net.link.kind]]);
    if(signature!==drawn){drawn=signature;drawMap(m);drawMachines(m)}
    drawNodeInspector();
    put("netLiveText",m.meshRunning?"Live · mesh running":"Live · mesh service off, showing this room and discovery");
    drawLink();
  }
  // A failing host is retried with backoff (5 s doubling to 60 s), not every tick (#3478).
  let failures=0,retryAt=0;
  async function poll(){
    if(request||!visible()||typeof csrf==="undefined"||!csrf||Date.now()<retryAt)return;
    const controller=request=new AbortController(),session=csrf;
    let expired=false;
    const current=()=>request===controller&&csrf===session&&visible();
    const failed=()=>{if(current()){failures=Math.min(failures+1,4);retryAt=Date.now()+Math.min(60000,5000*2**failures);draw()}};
    const deadline=setTimeout(()=>{expired=true;controller.abort()},8000);
    try{
      const r=await fetch("/api/network",{credentials:"same-origin",cache:"no-store",signal:controller.signal});
      if(!current()||controller.signal.aborted)return;
      if(!r.ok){failed();return}
      const sample=await r.json();
      if(!current()||controller.signal.aborted)return;
      if(!sample||typeof sample!=="object"||Array.isArray(sample)){failed();return}
      failures=0;retryAt=0;net=sample;netAt=Date.now();netSession=session;draw();
    }catch(error){if(expired||(error&&error.name!=="AbortError"))failed()/* retain last known facts */}
    finally{clearTimeout(deadline);if(request===controller)request=null}
  }
  window.scRenderNetwork=function(state){if(state&&typeof state==="object"){syncPortalSession(typeof csrf==="undefined"?"":csrf);room=state;draw()}};
  window.scRenderMeshProfiles=function(nodes){
    const session=typeof csrf==="undefined"?"":csrf;
    syncPortalSession(session);profiles=Array.isArray(nodes)?nodes:null;profileAt=Date.now();draw()
  };
  window.scRenderMeshEvents=function(message,cursor){
    const session=typeof csrf==="undefined"?"":csrf;
    const changed=syncPortalSession(session);if(changed)draw();observeMeshEvents(message,cursor);
  };
  const nodeSearch=$("netNodeSearch"),nodeSelect=$("netNodeSelect");
  if(nodeSearch)nodeSearch.addEventListener("input",draw);
  if(nodeSelect)nodeSelect.addEventListener("change",()=>{selectedNodeId=nodeSelect.value;draw()});
  for(const id of ["netNodeState","netNodeRole","netNodePlatform","netNodeCapability"]){const filter=$(id);if(filter)filter.addEventListener("change",draw)}
  function sync(){
    clearInterval(timer);timer=null;
    if(!visible()){if(request)request.abort();return}
    draw();poll();
    timer=setInterval(()=>{if(!document.hidden)poll()},5000);
  }
  new MutationObserver(sync).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  sync();
})();
</script>
"""
