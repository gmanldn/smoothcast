"""Browser Network card for the room dashboard (ticket #403).

Self-hosted markup and script, no external assets, text via ``textContent`` only.
Reads ``/api/mesh`` and ``/api/mesh/events`` (guest tier), keeps rows updated in
place (focus and scroll are never disturbed), states always carry text and not
only colour, arrivals and departures are announced politely at most every 3 s,
and a dropped stream shows a visible reconnecting state and recovers with a fresh
snapshot. Only remote diagnostics are hidden when the host runs no mesh.
"""
from __future__ import annotations


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<style>
#meshPanel .mesh-sum{font-weight:650;margin:.2rem 0 .6rem}
#meshPanel .mesh-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
#meshPanel .mesh-head h2{margin-bottom:6px}
#meshPanel .mesh-feed{border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:5px 9px;font-size:.75rem;color:var(--muted)}
#meshPanel .mesh-heartbeat{font-size:.82rem;color:var(--text);margin:.1rem 0 .6rem;overflow-wrap:anywhere}
#meshPanel .mesh-metrics{display:flex;flex-wrap:wrap;gap:4px 14px;margin:5px 0 9px}
#meshPanel .mesh-metric{display:flex;align-items:baseline;gap:5px;min-width:0}
#meshPanel .mesh-metric strong{font-size:1.05rem;font-variant-numeric:tabular-nums;line-height:1.15}
#meshPanel .mesh-metric span{font-size:.72rem;color:var(--muted)}
#meshPanel .mesh-room{background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:9px;margin:8px 0}
#meshPanel .mesh-room strong,#meshPanel .mesh-room p{overflow-wrap:anywhere;margin:.3rem 0}
#meshPanel .mesh-stream{display:grid;gap:4px;padding:9px 0;border-top:1px solid var(--line)}
#meshPanel .mesh-stream strong{font-size:.88rem}#meshPanel .mesh-stream span{font-size:.76rem}#meshPanel .mesh-stream progress{height:6px;width:100%}
#meshPanel .mesh-columns .why{color:var(--muted)}
#meshPanel .mesh-columns{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}
#meshPanel .mesh-columns>div{min-width:0}
#meshPanel .mesh-columns .t{white-space:normal;overflow-wrap:anywhere}
#meshPanel .mesh-links{display:flex;flex-wrap:wrap;gap:10px;margin:8px 0}
#meshPanel .mesh-links a{display:inline-flex;align-items:center;min-height:44px;color:var(--accent);text-underline-offset:3px;font-weight:650}
#meshPanel .mesh-note{font-size:.8rem;color:var(--muted);margin:8px 0}
@media(min-width:820px){#meshPanel .mesh-columns{grid-template-columns:repeat(2,minmax(0,1fr))}}

#meshLanSurvey .mesh-survey-head{align-items:center;flex-wrap:wrap}
#meshLanSurvey .mesh-survey-filter{display:flex;align-items:center;gap:var(--sc-space-xs);flex:1 1 15rem;min-width:0;max-width:26rem}
#meshLanSurvey #meshSurveyFilter{flex:1;min-width:0;width:100%;min-height:44px;box-sizing:border-box;margin:0}
#meshLanSurvey #meshSurveyClear{flex:none;min-width:44px;min-height:44px;margin:0}
#meshPanel #meshLanSurvey{margin:8px 0 4px;padding-top:10px;border-top:1px solid var(--line)}
#meshPanel .mesh-survey-head{display:flex;align-items:baseline;justify-content:space-between;gap:var(--sc-space-sm);flex-wrap:wrap}
#meshPanel .mesh-survey-head h3{margin:0;font-size:.9rem;color:var(--text)}
#meshPanel .mesh-survey-state{font-size:.72rem;color:var(--muted)}
#meshPanel .mesh-survey-summary{margin:4px 0 7px;font-size:.76rem;color:var(--muted)}
#meshPanel .mesh-survey-groups{display:grid;grid-template-columns:minmax(0,1fr);gap:4px 14px}
#meshPanel .mesh-survey-group{min-width:0;margin:2px 0}
#meshPanel .mesh-survey-group h4{margin:3px 0;font-size:.67rem;letter-spacing:.04em;color:var(--muted);text-transform:uppercase}
#meshPanel .mesh-survey-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:var(--sc-space-xs);margin:0;padding:0;list-style:none}
#meshPanel .mesh-survey-node{display:grid;grid-template-columns:8px minmax(0,1fr) auto;gap:2px 6px;align-items:center;padding:4px 6px;border:1px solid var(--line);border-radius:var(--sc-radius-sm);min-width:0;background:var(--input)}
#meshPanel .mesh-survey-dot{width:7px;height:7px;border-radius:50%;background:var(--accent)}
#meshPanel .mesh-survey-dot.away{background:transparent;border:1px dashed var(--muted)}
#meshPanel .mesh-survey-name{font-size:.74rem;font-weight:650;overflow-wrap:anywhere}
#meshPanel .mesh-survey-badge{font-size:.62rem;color:var(--muted);white-space:nowrap}
#meshPanel .mesh-survey-meta{grid-column:2 / -1;font-size:.68rem;color:var(--muted);overflow-wrap:anywhere}
#meshPanel .mesh-survey-note{margin:5px 0;font-size:.72rem;color:var(--muted)}
@media(min-width:820px){#meshPanel .mesh-survey-groups{grid-template-columns:repeat(2,minmax(0,1fr))}}

#meshPanel ul{margin:0 0 10px;padding:0;list-style:none}
#meshPanel li.row{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:4px 10px;align-items:center;border-top:1px solid var(--line);padding:9px 0;min-height:44px}
#meshPanel li.row:first-child{border-top:0}
#meshPanel .dot{width:12px;height:12px;border-radius:50%;background:var(--dim);display:inline-block}
#meshPanel .dot.ready,#meshPanel .dot.self,#meshPanel .dot.alive{background:var(--accent)}
#meshPanel .dot.busy{background:var(--focus)}#meshPanel .dot.stale{background:var(--muted)}#meshPanel .dot.unreachable{background:var(--danger)}
#meshPanel .t{font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#meshPanel .s{font-size:.8rem;color:var(--muted);grid-column:2}
#meshPanel .st{font-size:.8rem;grid-column:3;grid-row:1;text-align:right}
#meshPanel .why{font-size:.78rem;color:var(--danger);grid-column:2 / 4}
#meshPanel .badge{font-size:.68rem;border:1px solid var(--border);border-radius:var(--sc-radius-pill);padding:1px 7px;margin-left:6px;vertical-align:middle}
#meshPanel h3{font-size:.9rem;margin:12px 0 2px;color:var(--muted)}
#meshPanel .conn{font-size:.8rem;color:var(--danger);min-height:1.2em}
@media(prefers-reduced-motion:no-preference){#meshPanel li.row{animation:meshin .2s ease-out}}
@keyframes meshin{from{opacity:0}to{opacity:1}}
</style>
<section id="meshLanSurvey" aria-labelledby="meshLanSurveyHeading">
<div class="mesh-survey-head"><h3 id="meshLanSurveyHeading">LAN site survey</h3>
<div class="mesh-survey-filter"><input id="meshSurveyFilter" type="search" maxlength="96" autocomplete="off" aria-label="Filter LAN sightings by device or group" aria-controls="meshLanSurveyGroups netMap" placeholder="Find a device or group">
<button id="meshSurveyClear" type="button" class="secondary" aria-label="Clear LAN device filter" disabled>Clear</button></div>
<span id="meshLanSurveyState" class="mesh-survey-state" role="status">Checking discovery…</span></div>
<p id="meshLanSurveySummary" class="mesh-survey-summary">Devices found by this computer's existing discovery. Groups show sightings, not device-to-device links; silent or isolated devices can be missed.</p>
<div id="meshLanSurveyNotices"></div><div id="meshLanSurveyGroups" class="mesh-survey-groups" aria-label="Discovered LAN devices"></div>
</section>
<section id="meshDetails" hidden aria-labelledby="meshDetailsHeading"><div class="mesh-head"><h2 id="meshDetailsHeading">Mesh · network diagnostics</h2><span id="meshFeedState" class="mesh-feed" role="status">Connecting…</span></div>
<p id="meshSum" class="mesh-sum" role="status">Looking for devices…</p><p id="meshHeartbeat" class="mesh-heartbeat" role="status" aria-live="polite">Waiting for the coordinating node…</p><p id="meshConn" class="conn" role="status" aria-live="polite"></p>
<p id="meshHint" class="muted"></p>
<div class="mesh-metrics" aria-label="Latest reported mesh totals">
<div class="mesh-metric"><strong id="meshDeviceCount">—</strong><span>Online nodes</span></div>
<div class="mesh-metric"><strong id="meshClientCount">—</strong><span>Connected clients</span></div>
<div class="mesh-metric"><strong id="meshReadyCount">—</strong><span>Reported ready</span></div>
<div class="mesh-metric"><strong id="meshBusyCount">—</strong><span>Reported in use</span></div>
<div class="mesh-metric"><strong id="meshUnavailableCount">—</strong><span>Stale / unreachable</span></div>
</div>
<section id="meshDiagramBox" aria-labelledby="meshDiagramHeading"><h3 id="meshDiagramHeading">Network map</h3><p class="mesh-note">Room participants appear under this host. Client names on other computers stay private.</p><p id="meshDiagramStatus" class="mesh-note" role="status" aria-live="polite">Waiting for device details…</p><img id="meshDiagram" hidden alt="Map of SmoothCast computers, their receivers, clients, and named people in this room" style="width:100%;max-width:640px;height:auto;background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-sm)"><ul id="meshProfiles" aria-label="Detail for each device"></ul></section>
<section id="meshReceiverInventory" aria-labelledby="meshTargetsHeading"><h3 id="meshTargetsHeading">Casting targets across the mesh</h3><p class="field-hint">Receiver observations, not a cast command. A ready report does not reserve a receiver.</p><ul id="meshTargets" aria-label="Playback targets"></ul><p id="meshNoTargets" class="muted" hidden>No receivers reported yet. Check whether your TV or speaker is awake.</p></section>
<div class="mesh-room" aria-labelledby="meshRoomHeading"><h3 id="meshRoomHeading">This host · room control</h3>
<strong id="meshRoomTitle">Waiting for room state…</strong><p id="meshRoomReceiver" class="muted">Receiver status unavailable</p>
<p id="meshRoomQueue" class="muted">Waiting for queue status</p><p id="meshRoomStreams" class="muted">Waiting for network activity</p>
<p id="meshAcquisitions" class="muted">Waiting for acquisition activity</p><ul id="meshAcquisitionRows" aria-label="Room host media acquisition activity"></ul>
<h4>Other hosts · acquisition activity</h4>
<p id="meshRemoteAcquisitionSummary" class="muted">Waiting for peer acquisition observations</p>
<ul id="meshRemoteAcquisitionRows" aria-label="Reported acquisition activity on other SmoothCast hosts"></ul>
<p class="field-hint">Peer reports are read-only. A stale report does not establish that a download is still running.</p>
<ul id="meshStreamList" aria-label="Reported live receiver streams"></ul>
<div class="mesh-links"><a href="#playback">Playback controls</a><a href="#queuePanel">Up Next</a><a href="#linkAcquisition">Link acquisitions</a><a href="#uploadCard">Transfer files</a><a href="#networkActivity">Receiver activity</a></div>
</div>
<div><h3>Nodes · version and capability</h3><ul id="meshNodes" aria-label="Mesh nodes"></ul></div>
<p id="meshVersionNote" class="mesh-note"></p><p id="meshFreshness" class="mesh-note">Waiting for first mesh snapshot.</p>
<p class="mesh-note">Counts reflect current mesh advertisements, not a network scan. CPU, disk, per-hop bandwidth and playback confirmation on other nodes are not reported here.</p>

<details class="help"><summary>What do the network devices and target states mean?</summary><div class="help-body">
<p><strong>Devices</strong> are SmoothCast computers cooperating on your local network. <strong>Targets</strong> are the TVs, speakers and browser screens they can reach. <strong>This device</strong> identifies this host; <strong>Primary</strong> is the node coordinating the mesh, not the receiver currently playing.</p>
<p><strong>Reported ready</strong> means an observer reported the receiver reachable, <strong>Reported in use</strong> means an observer reported it occupied (including when another observer reports ready), <strong>Not seen lately</strong> means discovery is out of date, and <strong>Can't be reached</strong> means no node can currently contact it.</p>
<p>This panel is a read-only view of local network activity. It does not cast, claim receivers or upload files; use Now Playing, Find or Add files for room actions. Reconnecting indicates that updates have temporarily stopped, not that your current cast has ended.</p>
</div></details>
<div id="meshLive" class="sr-only" aria-live="polite" style="position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden"></div></section>
<script>
(function(){
  const panel=document.getElementById("meshDetails");if(!panel)return;
  const navLink=document.getElementById("meshNavLink");
  function showNetworkNavigation(visible){
    if(navLink)navLink.hidden=false;
    const queueLink=document.getElementById("queueMeshLink");
    if(queueLink){queueLink.hidden=!visible;queueLink.href="#meshReceiverInventory";}
  }
  const $=id=>document.getElementById(id);
  const dash=document.getElementById("dashboard");
  let meshRandom=()=>Math.random();
  let nodes=new Map(),local="",primary="",es=null,backoff=3000,retry=null,lastSay=0,prev=null,started=false,hiddenTimer=null;
  let beatTimer=null,beatRequest=null,meshSession=null;
  let bootRequest=null,bootEpoch=0;
  let profileRequest=null,profileSession=null,profileSignature=null,profileVisible=false,diagramGeneration=0;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n};
  const TEXT={self:"This device",alive:"Online",ready:"Reported ready",busy:"Reported in use",stale:"Not seen lately",unreachable:"Can't be reached"};
  const RANK={ready:0,busy:1,stale:2,unreachable:3};
  const plural=(n,w)=>n+" "+w+(n===1?"":"s");
  const put=(id,value)=>{const target=$(id);if(target&&target.textContent!==String(value))target.textContent=String(value)};
  const semver=value=>{const m=typeof value==="string"&&value.match(/^(\d+)\.(\d+)\.(\d+)$/);return m?m.slice(1).map(Number):null};
  function versionCompare(a,b){const aa=semver(a),bb=semver(b);if(!aa||!bb)return null;for(let i=0;i<3;i++){if(aa[i]!==bb[i])return aa[i]-bb[i]}return 0}
  let lastMeshAt=0;
  function markMesh(state){put("meshFeedState",state)}
  function updateFreshness(){if(lastMeshAt)put("meshFreshness","Last mesh change / snapshot received at "+new Date(lastMeshAt).toLocaleTimeString()+". Quiet meshes may have no changes.")}
function meshRoomPlaybackSummary(state){
  const text=(value,limit)=>typeof value==="string"?value.trim().slice(0,limit):"";
  const selected="Selected: "+(text(state.receiver,120)||"No receiver selected")+" · "+(text(state.state_label||state.state,80)||"State unavailable");
  if(state.active)return [text(state.title,256)||"Media title unavailable",selected];
  const x=state.external,p=state.external_app_presence;
  if((x||p)&&Number.isFinite(state.snapshot_age_ms)&&state.snapshot_age_ms>=15000)
    return ["External observation out of date",selected];
  if(state.state==="EXTERNAL"&&x&&typeof x==="object"&&!Array.isArray(x)){
    const status=x.buffering===true?"Buffering":x.paused===true?"Paused":x.paused===false?"Playing":"Playback reported";
    return [text(x.title,256)||"Media title unavailable",[text(x.receiver,120)||"External receiver",text(x.app,80),"External playback",status].filter(Boolean).join(" · ")];
  }
  if(!state.starting&&!state.preparing&&p?.provenance==="receiver_app"&&p.playback_confirmed===false&&text(p.app,80))
    return [text(p.app,80)+" is open",[text(p.receiver,120)||"External receiver","Playback not confirmed"].join(" · ")];
  return ["Nothing playing",selected];
}
function meshExternalRow(state){
  const text=(value,limit)=>typeof value==="string"?value.trim().slice(0,limit):"";
  const x=state&&state.external,p=state&&state.external_app_presence;
  const stale=Number.isFinite(state?.snapshot_age_ms)&&state.snapshot_age_ms>=15000;
  const media=state?.state==="EXTERNAL"&&x&&typeof x==="object"&&!Array.isArray(x);
  const open=!media&&!state?.starting&&!state?.preparing&&p?.provenance==="receiver_app"&&p.playback_confirmed===false&&text(p.app,80);
  if(!media&&!open)return null;
  const src=media?x:p;
  const label=text(src.receiver,120)||"External device";
  const app=text(src.app,80);
  const status=stale?"Out of date":!media?"App open":x.buffering===true?"Buffering":x.paused===true?"Paused":x.paused===false?"Playing":"Playback reported";
  const title=media&&!stale?text(x.title,256):"";
  const pos=media&&!stale&&x.duration_provenance==="receiver"&&Number.isFinite(x.position)&&x.position>=0?timing(x.position):"";
  const lines=[label,"External, observed",app,status,title,pos].filter(Boolean);
  const hover=media?"Reported by the receiver's own session"+(stale?"; observation out of date":""):"App presence only; playback not confirmed";
  return {label,app,status,title,pos,hover,sig:JSON.stringify(lines)+hover};
}
function meshExternalDetail(ext){
  return [ext.app,ext.status,ext.title,ext.pos?"Position "+ext.pos:""].filter(Boolean).join(" · ");
}
function meshDeviceRows(state){
  const text=(value,limit)=>typeof value==="string"?value.trim().slice(0,limit):"";
  const names={playing:"Playing",paused:"Paused",buffering:"Buffering",app_open:"App open"};
  const lag=Number.isFinite(state?.snapshot_age_ms)&&state.snapshot_age_ms>=0?state.snapshot_age_ms:0;
  const stale=lag>=15000;
  return (Array.isArray(state?.external_devices)?state.external_devices:[]).slice(0,16)
    .filter(d=>d&&Number.isSafeInteger(d.id)&&names[d.status]).map(d=>{
      const open=d.status==="app_open";
      const title=stale||open?"":text(d.title,256)||"Title not reported";
      const read=Number.isFinite(d.observed_age_ms)&&d.observed_age_ms>=0&&d.observed_age_ms+lag>=15000;
      const status=stale?"Out of date":read?"Last seen "+names[d.status].toLowerCase():names[d.status];
      const detail=[text(d.app,80),status,title].filter(Boolean).join(" · ");
      const age=Number.isFinite(d.observed_age_ms)&&d.observed_age_ms>=0?Math.round((d.observed_age_ms+lag)/1000):null;
      const hover=(open?"App presence only; playback not confirmed":"Reported by the receiver's own session")+(age===null?"":" · seen "+age+" s ago");
      return {key:String(d.id),label:text(d.receiver,120)||"External device",detail,hover};
    });
}
  window.scRenderMeshRoom=function(state){
    if(!state||typeof state!=="object")return;
    // The room snapshot carries a host-owned display label independently of the mesh.
    const roomName=typeof state.room?.name==="string"&&state.room.name.trim()?state.room.name:"Your room";
    put("homeHeading",roomName);
    put("meshRoomHeading",roomName+" · room control");
    put("localLiveHeading",roomName+" · live activity");
    const [playbackTitle,playbackDetail]=meshRoomPlaybackSummary(state);
    put("meshRoomTitle",playbackTitle);
    put("meshRoomReceiver",playbackDetail);
    const extList=$("meshExternalRows");
    if(extList&&typeof extList.replaceChildren==="function"){
      // The host gets one row per receiver; otherwise the one room-visible external status.
      let rows=meshDeviceRows(state);
      const ext=rows.length?null:meshExternalRow(state);
      if(ext)rows=[{key:"room",label:ext.label,detail:meshExternalDetail(ext),hover:ext.hover}];
      const box=$("meshExternalBox");if(box)box.hidden=!rows.length;
      const have=new Map([...(extList.children||[])].map(li=>[li.dataset.key,li]));
      const sig=JSON.stringify(rows.map(r=>[r.key,r.label,r.detail]));
      if(extList.dataset.sig!==sig){
        extList.dataset.sig=sig;
        extList.replaceChildren(...rows.map(r=>{
          const old=have.get(r.key);
          if(old&&old.dataset.sig===r.label+"|"+r.detail)return old;
          const row=el("li","mesh-stream");row.dataset.key=r.key;row.dataset.sig=r.label+"|"+r.detail;
          const head=el("div");head.append(el("strong","",r.label),el("span","badge","External · observed"));
          row.append(head,el("span","muted",r.detail));
          return row;
        }));
      }
      [...(extList.children||[])].forEach((li,i)=>{if(rows[i])li.title=rows[i].hover});
    }
    const queued=Array.isArray(state.queue)?state.queue.length:null;
    put("meshRoomQueue",queued===null?"Queue status unavailable":plural(queued,"waiting item")+(state.busy?" · Playback command pending":""));
    const streams=Array.isArray(state.network_activity)?state.network_activity.length:null;
    put("meshRoomStreams",streams===null?"Receiver activity unavailable":plural(streams,"reported active receiver stream"));
    const acquisitions=Array.isArray(state.link_jobs)?state.link_jobs:[];
    const active=acquisitions.filter(job=>!["ready","failed","cancelled","delivery_uncertain"].includes(job.stage));
    put("meshAcquisitions",active.length?plural(active.length,"active room-host acquisition"):"No active room-host acquisitions");
    const acquisitionRows=$("meshAcquisitionRows");
    if(acquisitionRows&&typeof acquisitionRows.replaceChildren==="function"){
      const fingerprint=JSON.stringify(active.map(j=>[j.id,j.title,j.stage,j.received,j.total]));
      if(acquisitionRows.dataset.sig!==fingerprint){
        acquisitionRows.dataset.sig=fingerprint;
        acquisitionRows.replaceChildren(...active.map(job=>{
          const row=el("li","mesh-stream");
          row.append(el("strong","",job.title||"Media acquisition"),el("span","muted","Room host · "+(job.stage==="pending"||job.stage==="blocked"?"Waiting for worker":job.stage)));
          if(Number.isSafeInteger(job.received)&&Number.isSafeInteger(job.total)&&job.total>0&&job.received>=0&&job.received<=job.total){
            const meter=el("progress");meter.max=job.total;meter.value=job.received;meter.setAttribute("aria-label","Reported acquisition progress");row.append(meter);
          }
          return row;
        }));
      }
    }
    const remote=state.mesh_link_activity;
    const peers=remote&&Array.isArray(remote.nodes)?remote.nodes:[];
    const livePeers=peers.filter(peer=>peer.freshness==="live");
    const liveCount=livePeers.reduce((n,peer)=>n+(Array.isArray(peer.jobs)?peer.jobs.length:0),0);
    const missing=peers.length-livePeers.length;
    put("meshRemoteAcquisitionSummary",!remote||!remote.available?"Peer acquisition observation unavailable":
      !peers.length?"No compatible peer acquisition reports yet":
      plural(liveCount,"reported active peer acquisition")+" · "+plural(livePeers.length,"live host")+
      (missing?" · "+plural(missing,"unconfirmed host"):"")+
      (remote.omitted_jobs?" · "+plural(remote.omitted_jobs,"additional job")+" omitted":""));
    const remoteRows=$("meshRemoteAcquisitionRows");
    if(remoteRows&&typeof remoteRows.replaceChildren==="function"){
      const signature=JSON.stringify(peers);
      if(remoteRows.dataset.sig!==signature){
        remoteRows.dataset.sig=signature;
        const rows=[];
        for(const peer of peers){
          const jobs=Array.isArray(peer.jobs)?peer.jobs:[];
          const freshness=peer.freshness==="live"?"Live report":peer.freshness==="stale"?"Stale · last reported":peer.freshness==="waiting"?"Awaiting first report":"Report unavailable";
          const host=peer.name||"SmoothCast host";
          if(!jobs.length){
            const row=el("li","mesh-stream");
            row.append(el("strong","",host),el("span","muted",freshness+(peer.freshness==="live"?" · No active acquisitions reported":"")));
            rows.push(row);
          }
          for(const job of jobs){
            const row=el("li","mesh-stream");
            const label=job.kind==="youtube"?"YouTube video":"BitTorrent media";
            const stage={pending:"Waiting for worker",resolving:"Resolving metadata",downloading:"Downloading",verifying:"Verifying media",queueing:"Submitting to queue"}[job.stage]||"Unknown";
            row.append(el("strong","",host+" · "+label),el("span","muted",freshness+" · "+stage+(job.remote===true?" · running for another room":"")));
            if(Number.isSafeInteger(job.received)&&Number.isSafeInteger(job.total)&&job.total>0&&job.received>=0&&job.received<=job.total){
              const meter=el("progress");meter.max=job.total;meter.value=job.received;meter.setAttribute("aria-label",peer.freshness==="live"?"Reported acquisition progress":"Last reported acquisition progress");row.append(meter);
              const size=n=>(n/1048576).toFixed(1)+" MiB";
              const rate=peer.freshness==="live"&&Number.isSafeInteger(job.rate)&&job.rate>0? " · "+size(job.rate)+"/s":"";
              row.append(el("span","muted",size(job.received)+" / "+size(job.total)+rate));
            }
            rows.push(row);
          }
        }
        remoteRows.replaceChildren(...rows);
      }
    }
    const streamList=$("meshStreamList");
    if(streamList&&typeof streamList.replaceChildren==="function"){
      const observed=Array.isArray(state.network_activity)?state.network_activity.slice(0,64):[];
      const signature=JSON.stringify(observed.map(item=>[item.receiver,item.title,item.protocol,item.state,item.position,item.duration,item.is_local]));
      if(streamList.dataset.sig!==signature){
        streamList.dataset.sig=signature;
        live=[];
        const rows=observed.map((item,index)=>{
          const row=document.createElement("li");row.className="mesh-stream";
          const title=document.createElement("strong");title.textContent=item.title||"Media title unavailable";
          const detail=document.createElement("span");detail.className="muted";
          detail.textContent=[item.receiver||"Unknown receiver",item.protocol,item.state||"State unavailable",item.is_local?"This host":""].filter(Boolean).join(" · ");
          row.append(title,detail);
          if(Number.isFinite(item.duration)&&item.duration>0&&Number.isFinite(item.position)&&item.position>=0){
            const progress=document.createElement("progress");progress.max=item.duration;progress.value=Math.min(item.position,item.duration);
            progress.setAttribute("aria-label","Reported playback position");
            const time=document.createElement("span");time.className="muted";time.textContent=timing(item.position)+" / "+timing(item.duration);
            row.append(progress,time);
            if(item.state==="PLAYING"){
              const clock={progress,time,duration:item.duration,position:item.position,index,base:Math.min(item.position,item.duration),at:Date.now(),remaining:0};
              live.push(clock);syncStreamClock(clock,item,clock.at);
            }
          }else if(Number.isFinite(item.duration)&&item.duration>0){
            const total=document.createElement("span");total.className="muted";total.textContent="Total runtime "+timing(item.duration);
            row.append(total);
          }
          return row;
        });
        streamList.replaceChildren(...rows);
      }else{
        // A fresh observation can report the same position (e.g. a stalled stream).
        // Refresh its clock without replacing rows or disturbing focus.
        const now=Date.now();
        for(const clock of live)syncStreamClock(clock,observed[clock.index],now);
      }
    }
  };
  let live=[];
  const STREAM_ESTIMATE_MS=30000; // two normal receiver observation intervals
  function paintStreamClock(clock,now){
    const elapsed=Math.max(0,now-clock.at);
    const value=Math.min(clock.duration,clock.base+Math.min(elapsed,clock.remaining)/1000);
    const text=timing(value)+" / "+timing(clock.duration)+(elapsed>=clock.remaining?" · Awaiting fresh report":"");
    if(clock.progress.value!==value)clock.progress.value=value;
    if(clock.time.textContent!==text)clock.time.textContent=text;
  }
  function syncStreamClock(clock,item,now){
    const age=item?.observed_age_ms;
    if(Number.isFinite(age)&&age>=0){
      clock.remaining=Math.max(0,STREAM_ESTIMATE_MS-age);
      // Already stale observations convey a reported position, not a current estimate.
      clock.base=Math.min(clock.duration,clock.position+(clock.remaining>0?age/1000:0));
      clock.at=now;
    } // absent evidence never renews the existing estimate
    paintStreamClock(clock,now);
  }
  const timing=value=>{if(!Number.isFinite(value)||value<0)return "";const s=Math.floor(value),h=Math.floor(s/3600),m=Math.floor(s%3600/60),r=String(s%60).padStart(2,"0");return h?h+":"+String(m).padStart(2,"0")+":"+r:m+":"+r};
  // Receivers are polled every 15 s; advance playing streams between polls so the position stays current.
  if(typeof setInterval==="function"){const timer=setInterval(()=>{const now=Date.now();for(const s of live)paintStreamClock(s,now)},1000);if(timer&&typeof timer.unref==="function")timer.unref()}
  function model(){
    const list=[...nodes.values()].sort((a,b)=>(a.node_id===local?-1:b.node_id===local?1:a.name.localeCompare(b.name)||a.node_id.localeCompare(b.node_id)));
    const versions=list.map(n=>n.version).filter(v=>semver(v));
    const newest=versions.reduce((best,v)=>!best||versionCompare(v,best)>0?v:best,"");
    const rows=list.map(n=>{
      const targets=Array.isArray(n.targets)?n.targets:[];
      const caps=Array.isArray(n.capabilities)?n.capabilities.filter(c=>typeof c==="string"):[], protocols=Array.isArray(n.protocols)?n.protocols:[];
      const count=Number.isSafeInteger(n.client_count)&&n.client_count>=0?n.client_count:0;
      const older=newest&&versionCompare(n.version,newest)<0;
      const summary=(n.version?"v"+n.version:"Version unavailable")+" · "+plural(count,"client")+" · "+targets.filter(t=>t.state==="ready").length+" / "+plural(targets.length,"target")+" ready";
      const detail=[older?"Older than v"+newest+" reported by another node.":"",protocols.length?"Protocols: "+protocols.join(", "):"",caps.length?"Capabilities: "+caps.join(", "):""].filter(Boolean).join(" · ");
      return {key:"n:"+n.node_id,title:n.name,sub:summary,badges:[n.node_id===local?"This device":null,n.node_id===primary?"Primary":null,n.status==="draining"?"Leaving":null].filter(Boolean),state:n.node_id===local?"self":"alive",why:detail};
    });
    const by=new Map();
    for(const n of list)for(const t of (n.targets||[])){const e=by.get(t.id)||{id:t.id,name:t.name,kind:t.kind,model:t.model,obs:[]};e.obs.push({node:n.name,state:t.state,age:t.age_ms||0,owner:t.owner});by.set(t.id,e)}
    const trows=[...by.values()].map(e=>{
      e.obs.sort((a,b)=>RANK[a.state]-RANK[b.state]||a.node.localeCompare(b.node));
      const busy=e.obs.filter(o=>o.state==="busy"),ready=e.obs.filter(o=>o.state==="ready");
      // Do not mask an occupied receiver with another observer's ready report.
      // Conservative display only; commands require separate authority.
      const best=busy.length?"busy":e.obs[0].state;
      let why="";
      if(best==="busy"){
        const owners=[...new Set(busy.map(o=>o.owner).filter(id=>nodes.has(id)))].map(id=>nodes.get(id).name);
        why=owners.length?"Reported in use via "+owners.join(", ")+".":"Reported in use; owner not reported.";
        if(ready.length)why+=" Conflicting ready and busy reports; check receiver before casting.";
      }
      else if(best==="stale")why="Not seen for "+Math.max(1,Math.round(Math.min(...e.obs.map(o=>o.age))/60000))+" min.";
      else if(best==="unreachable")why="No device can reach it right now.";
      const kind={cast:"Chromecast",dlna:"DLNA",screen:"Browser screen",smoothcast:"SmoothCast"}[e.kind]||"Receiver";
      const observations=e.obs.slice(0,6).map(o=>o.node+" ("+(TEXT[o.state]||"Unknown")+")");
      if(e.obs.length>6)observations.push("+"+(e.obs.length-6)+" more");
      return {key:"t:"+e.id,title:e.name,sub:kind+(e.model&&e.model!==kind?" · "+e.model:"")+" · "+observations.join(" · "),badges:[],state:best,why}});
    trows.sort((a,b)=>RANK[a.state]-RANK[b.state]||a.title.localeCompare(b.title)||a.key.localeCompare(b.key));
    return {rows,trows,newest,list};
  }
  function sync(listEl,rows){
    const have=new Map([...listEl.children].map(li=>[li.dataset.key,li]));
    const wanted=new Set(rows.map(r=>r.key));
    for(const [k,li] of have)if(!wanted.has(k))li.remove();
    let before=null;
    rows.forEach((r,i)=>{
      let li=have.get(r.key);
      if(!li){li=el("li","row");li.dataset.key=r.key;li.append(el("span","dot"),el("span","t"),el("span","st"),el("span","s"),el("span","why"))}
      const [dot,t,st,sub,why]=li.children;
      const sig=JSON.stringify(r);
      if(li.dataset.sig!==sig){
        li.dataset.sig=sig;dot.className="dot "+r.state;t.textContent=r.title;
        for(const b of r.badges)t.append(el("span","badge",b));
        st.textContent=TEXT[r.state]||r.state;sub.textContent=r.sub;why.textContent=r.why;why.hidden=!r.why;
      }
      const cur=listEl.children[i]||null;
      if(cur!==li)listEl.insertBefore(li,cur);
    });
  }
  function render(){
    const {rows,trows,newest,list}=model();
    const keyFocus=document.activeElement&&panel.contains(document.activeElement)?document.activeElement:null;
    sync($("meshNodes"),rows);sync($("meshTargets"),trows);
    const empty=$("meshNoTargets");if(empty)empty.hidden=trows.length!==0;
    const live=rows.length,ready=trows.filter(t=>t.state==="ready").length,busy=trows.filter(t=>t.state==="busy").length;
    const clients=list.reduce((sum,n)=>sum+(Number.isSafeInteger(n.client_count)&&n.client_count>=0?n.client_count:0),0);
    put("meshDeviceCount",live);put("meshClientCount",clients);put("meshReadyCount",ready);put("meshBusyCount",busy);put("meshUnavailableCount",trows.length-ready-busy);
    put("meshVersionNote",newest?"Newest advertised node version: v"+newest+". Version differences do not by themselves prove incompatibility.":"Node version information unavailable.");updateFreshness();
    $("meshSum").textContent=plural(live,"device")+" · "+ready+" of "+plural(trows.length,"target")+" ready";
    $("meshHint").textContent=live<=1&&!trows.length?"Searching for other SmoothCast devices…":"";
    if(keyFocus&&document.activeElement!==keyFocus)keyFocus.focus({preventScroll:true});
    announce(rows.concat(trows));
  }
  function announce(all){
    const cur=new Map(all.map(r=>[r.key,r.title]));
    if(prev){
      const joined=[...cur].filter(([k])=>!prev.has(k)).map(([,v])=>v),left=[...prev].filter(([k])=>!cur.has(k)).map(([,v])=>v);
      const now=Date.now();
      if((joined.length||left.length)&&now-lastSay>3000){
        const parts=[];if(joined.length)parts.push(joined.length<=2?joined.join(", ")+" joined":joined.length+" items joined");
        if(left.length)parts.push(left.length<=2?left.join(", ")+" left":left.length+" items left");
        $("meshLive").textContent=parts.join("; ");lastSay=now;
      }
    }
    prev=cur;
  }
  function apply(msg){
    if(msg.type==="snapshot"){nodes=new Map((msg.nodes||[]).map(n=>[n.node_id,n]));local=msg.local||local;primary=msg.primary||""}
    else if(msg.type==="delta"){for(const c of msg.changes||[]){if(c.kind==="removed")nodes.delete(c.node_id);else if(c.node)nodes.set(c.node_id,c.node)}if("primary" in msg)primary=msg.primary||""}
    lastMeshAt=Date.now();render();
  }
  function conn(text){$("meshConn").textContent=text}
  // Dedicated primary-node heartbeat: polled while the panel is visible,
  // never on the SSE feed so a quiet mesh stays quiet.
  function heartbeatText(b){
    if(!b||typeof b!=="object")return "Heartbeat unavailable";
    const p=b.primary;
    const who=p?(p.self===true?"This device":(p.name||"A node")):"None yet";
    const state={up:"Coordinating",no_primary:"Waiting for the first node",mesh_off:"Mesh off",unavailable:"Unavailable",stopped:"Stopped",starting:"Starting"}[b.state]||String(b.state||"Unknown");
    const parts=["Coordinator: "+who,state];
    if(Number.isSafeInteger(b.seq))parts.push("beat "+b.seq);
    const age=Number.isSafeInteger(b.age_ms)?Math.round(b.age_ms/1000):null;
    if(age!==null)parts.push(age<=1?"just now":age+" s ago");
    const acts=Array.isArray(b.activities)?b.activities.filter(a=>typeof a==="string"):[];
    if(acts.length)parts.push(acts[0]);
    return parts.join(" · ");
  }
  async function heartbeat(){
    if(beatRequest||!profilesVisible()||csrf!==meshSession)return;
    const session=csrf,request=new AbortController();
    beatRequest=request;
    const current=()=>beatRequest===request&&!request.signal.aborted&&
      csrf===session&&meshSession===session&&profilesVisible();
    try{
      const r=await fetch("/api/mesh/heartbeat",{credentials:"same-origin",cache:"no-store",signal:request.signal});
      if(!current())return;
      if(!r.ok){put("meshHeartbeat","Heartbeat unavailable");return}
      const d=await r.json();
      if(current())put("meshHeartbeat",heartbeatText(d&&d.heartbeat));
    }catch(_){if(current())put("meshHeartbeat","Heartbeat unavailable")}
    finally{if(beatRequest===request)beatRequest=null}
  }
  function startHeartbeat(){if(beatTimer===null&&typeof setInterval==="function"){heartbeat();beatTimer=setInterval(heartbeat,3000)}}
  function stopHeartbeat(){
    if(beatTimer!==null){clearInterval(beatTimer);beatTimer=null}
    if(beatRequest){beatRequest.abort();beatRequest=null}
  }
  function syncHeartbeat(){
    if(profilesVisible()&&csrf===meshSession)startHeartbeat();
    else stopHeartbeat();
  }
  function open(){
    close();
    const session=csrf,source=new EventSource("/api/mesh/events");
    es=source;
    let openedAt=0;
    const current=()=>es===source&&meshSession===session&&csrf===session&&dash&&!dash.hidden;
    markMesh("Connecting live feed");
    source.onopen=()=>{if(current()){openedAt=Date.now();markMesh("Synchronising live feed")}};
    source.addEventListener("mesh",e=>{if(!current())return;try{const message=JSON.parse(e.data);apply(message);if(typeof window.scRenderMeshEvents==="function")window.scRenderMeshEvents(message,e.lastEventId||"");conn("");markMesh("Live feed connected");if(!openedAt)openedAt=Date.now()}catch(_){markMesh("Invalid update · last known state");close();schedule()}});
    source.onerror=()=>{if(!current())return;if(openedAt&&Date.now()-openedAt>=30000)backoff=3000;markMesh("Mesh feed interrupted · last known state");conn("Refreshing network status…");close();schedule()};
  }
  function close(){if(es){const source=es;es=null;source.close()}}
  function cancelMeshRetry(){if(retry!==null){clearTimeout(retry);retry=null}}
  function schedule(){cancelMeshRetry();if(document.hidden)return;const jitter=Math.min(1,Math.max(0,Number(meshRandom())||0));retry=setTimeout(()=>{retry=null;boot()},Math.round(backoff*(1+0.4*jitter)));backoff=Math.min(30000,backoff*2)}
  function cancelMeshBoot(){
    bootEpoch++;
    if(bootRequest){bootRequest.abort();bootRequest=null}
  }
  async function boot(){
    if(bootRequest)return;
    if(document.hidden||!dash||dash.hidden||typeof csrf==="undefined"||!csrf)return;
    cancelMeshRetry();
    const session=csrf,request=new AbortController(),epoch=++bootEpoch;
    bootRequest=request;
    const deadline=setTimeout(()=>{if(bootRequest===request){request.abort();bootRequest=null;put("meshAvailability","Mesh snapshot timed out · retrying.");schedule()}},10000);
    const current=()=>epoch===bootEpoch&&!request.signal.aborted&&csrf===session&&!document.hidden&&!dash.hidden;
    try{
      const r=await fetch("/api/mesh",{credentials:"same-origin",cache:"no-store",signal:request.signal});
      if(!current())return;
      if(r.status===503||r.status===404){panel.hidden=true;showNetworkNavigation(false);put("meshAvailability","Mesh isn't running · local room activity remains live.");return schedule()}
      if(!r.ok){put("meshAvailability","Mesh status unavailable · retrying.");return schedule()}
      const d=await r.json();
      if(!current())return;
      nodes=new Map((d.mesh.nodes||[]).map(n=>[n.node_id,n]));local=d.mesh.local;primary=d.mesh.primary||"";
      meshSession=session;panel.hidden=false;showNetworkNavigation(true);put("meshAvailability","Mesh service available · see network diagnostics below.");started=true;lastMeshAt=Date.now();render();open();
      put("meshHeartbeat",heartbeatText(d.mesh&&d.mesh.heartbeat));syncHeartbeat();syncProfiles();
    }catch(_){if(current()){put("meshAvailability","Mesh status unavailable · retrying.");schedule()}}
    finally{clearTimeout(deadline);if(bootRequest===request)bootRequest=null}
  }
  function profilesVisible(){
    return !document.hidden&&started&&!panel.hidden&&dash&&!dash.hidden&&
      dash.getAttribute?.("data-room-blade")==="meshPanel"&&typeof csrf!=="undefined"&&!!csrf;
  }
  function cancelProfiles(reset=false){
    if(profileRequest){profileRequest.abort();profileRequest=null}
    if(reset){
      profileSession=null;profileSignature=null;profileVisible=false;diagramGeneration++;
      put("meshDiagramStatus","Waiting for device details…");
      const list=$("meshProfiles"),img=$("meshDiagram");
      if(list)list.replaceChildren();
      if(img){img.hidden=true;img.removeAttribute("src")}
    }
  }
  function syncProfiles(){
    if(typeof csrf==="undefined"||!csrf||!dash||dash.hidden){
      if(profileSession!==null||profileRequest)cancelProfiles(true);
      return;
    }
    if(profileSession!==null&&profileSession!==csrf)cancelProfiles(true);
    const visible=profilesVisible();
    if(!visible){profileVisible=false;cancelProfiles();return}
    if(!profileVisible){profileVisible=true;profiles()}
  }
  function refreshDiagram(img,signature,session){
    if(!img||signature===profileSignature)return;
    // decode() is bound to this image request; do not let a late decode
    // overwrite a subsequent room session or diagram generation.
    const generation=++diagramGeneration;
    const current=()=>generation===diagramGeneration&&profileSession===session&&csrf===session&&dash&&!dash.hidden;
    profileSignature=signature;
    put("meshDiagramStatus","Loading network diagram…");
    img.src="/api/mesh/diagram.svg?t="+Date.now()+"-"+generation;
    const ready=()=>{if(current()){img.hidden=false;put("meshDiagramStatus","")}};
    const failed=()=>{if(current()){
      img.hidden=true;profileSignature=null;
      put("meshDiagramStatus","Diagram unavailable · will retry. Device details remain below.");
    }};
    if(typeof img.decode==="function")img.decode().then(ready,failed);
    else {img.onload=ready;img.onerror=failed}
  }
  async function profiles(){
    const list=document.getElementById("meshProfiles"),img=document.getElementById("meshDiagram");
    if(!list||!profilesVisible()||profileRequest)return;
    if(profileSession!==null&&profileSession!==csrf)cancelProfiles(true);
    const session=csrf,request=new AbortController();
    profileSession=session;profileRequest=request;
    const current=()=>profileRequest===request&&!request.signal.aborted&&csrf===session&&profilesVisible();
    try{
      const r=await fetch("/api/mesh/profiles",{credentials:"same-origin",cache:"no-store",signal:request.signal});
      if(!r.ok||!current())return;
      const d=await r.json();
      if(!current())return;
      globalThis.scRenderMeshProfiles&&globalThis.scRenderMeshProfiles(d.nodes||[]);
      const keep=new Set();
      for(const n of d.nodes||[]){
        keep.add(n.node_id);
        let li=list.querySelector('[data-node="'+n.node_id+'"]');
        if(!li){li=document.createElement("li");li.dataset.node=n.node_id;list.append(li)}
        const capabilities=Array.isArray(n.capabilities)?n.capabilities:[];
        const targets=Array.isArray(n.targets)?n.targets:[];
        const clients=Array.isArray(n.clients)?n.clients:[];
        const sources=Array.isArray(n.sources)?n.sources:[];
        const links=Array.isArray(n.links)?n.links:[];
        const rows=[n.role+" · "+n.headline,n.platform?"Platform: "+n.platform:"",
          n.ports?"Ports: "+n.ports:"",
          capabilities.length?"Can: "+capabilities.join(", "):"",
          targets.length?"Receivers: "+targets.join(", "):"No receivers seen",
          clients.length?"Clients: "+clients.join(", "):"No clients",
          sources.length?"Shares: "+sources.join(", "):"",
          ...links.map(link=>(link.peer_kind==="node"?"Node ":"Receiver ")+
            String(link.peer||"").slice(0,8)+": "+String(link.text||"status unavailable"))].filter(Boolean);
        const text=n.name+"\n"+rows.join("\n");
        if(li.dataset.sig!==text){li.dataset.sig=text;li.replaceChildren();
          const t=document.createElement("strong");t.textContent=n.name;li.append(t);
          for(const row of rows){const p=document.createElement("div");p.className="s";p.textContent=row;li.append(p)}}
      }
      for(const li of [...list.children])if(!keep.has(li.dataset.node))li.remove();
      const signature=JSON.stringify(d.nodes||[]);
      refreshDiagram(img,signature,session);
    }catch(_){}
    finally{if(profileRequest===request)profileRequest=null}
  }
  setInterval(profiles,10000);
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden){cancelMeshBoot();cancelMeshRetry();stopHeartbeat();cancelProfiles();profileVisible=false;hiddenTimer=setTimeout(()=>{close()},30000)}
    else{clearTimeout(hiddenTimer);if(!es){cancelMeshRetry();boot()}else{syncHeartbeat();syncProfiles()}}
  });
  setInterval(()=>{if(dash&&(dash.hidden||(meshSession!==null&&meshSession!==csrf))){meshSession=null;panel.hidden=true;showNetworkNavigation(false);put("meshAvailability","Checking mesh availability…");cancelMeshBoot();stopHeartbeat();cancelMeshRetry();backoff=3000;close();started=false;prev=null;lastMeshAt=0;markMesh("Connecting…")}else if(!started&&!retry)boot();syncHeartbeat();syncProfiles()},1500);
})();
</script>
"""
