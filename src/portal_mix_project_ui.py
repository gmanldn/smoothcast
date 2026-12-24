"""Named project pane for the LAN room (#6851).

This UI edits project metadata only. Opening a project never touches the shared
queue, playback target or transport.
"""
from __future__ import annotations

import json

import settings_catalog

MIX_KEYS = tuple(key for key, item in settings_catalog.HOST_CONTROLS.items()
                 if item["group"] == "Audio")
SUBTITLE_KEYS = tuple(key for key, item in settings_catalog.HOST_CONTROLS.items()
                      if item["group"] == "Captions")

HTML = '''<section id="projectsPanel" aria-labelledby="projectsHeading">
<h2 id="projectsHeading" class="pane-title" tabindex="-1">Projects</h2>
<p class="section-desc">Save and reopen named sets of media references and mix choices for this room. Opening a project never starts playback.</p>
<div class="advanced-grid project-grid">
<section aria-labelledby="projectCreateHeading">
<h3 id="projectCreateHeading">Create a project</h3>
<form id="projectCreateForm"><label for="projectCreateName">Project name</label>
<div class="actions"><input id="projectCreateName" maxlength="80" autocomplete="off" required aria-describedby="projectCreateHint">
<button id="projectCreateButton" type="submit">Create project</button></div>
<p id="projectCreateHint" class="field-hint">Project names are saved on the SmoothCast computer and are separate from the room name.</p></form>
</section>
<section aria-labelledby="projectOpenHeading">
<h3 id="projectOpenHeading">Open or rename</h3>
<label for="projectSelect">Saved projects</label>
<div class="actions"><select id="projectSelect" aria-describedby="projectStatus" disabled><option value="">No saved projects</option></select>
<button id="projectOpenButton" type="button" class="secondary" disabled>Open project</button></div>
<form id="projectRenameForm"><label for="projectRenameName">Project name</label>
<div class="actions"><input id="projectRenameName" maxlength="80" autocomplete="off" disabled aria-describedby="projectStatus">
<button id="projectSaveButton" type="submit" class="secondary" disabled>Save name</button></div></form>
<p id="projectStatus" class="field-hint" role="status" aria-live="polite">Loading saved projects…</p>
<button id="projectRetryButton" type="button" class="secondary" hidden>Retry project list</button>
<button id="projectSaveChoicesButton" type="button" class="secondary" disabled>Save current audio and caption choices</button>
<p class="field-hint">Copies the saved Audio and Captions settings from the SmoothCast computer into this project. It does not change room settings or playback.</p>
</section>
</div>
<section id="projectDetails" aria-labelledby="projectDetailsHeading" hidden>
<h3 id="projectDetailsHeading">Saved project contents</h3>
<p id="projectContents" class="field-hint"></p>
<p id="projectMissing" class="field-hint" role="status" hidden></p>
<ul id="projectMediaList" class="project-media-list" aria-label="Saved project media references"></ul>
<button id="projectSaveMediaButton" type="button" class="secondary" disabled>Save selected Up Next items as project media</button>
<p class="field-hint">Select items in Up Next first. Opening a project shows whether its saved media is still available; it does not add items to Up Next or start playback.</p>
<button id="projectApplyChoicesButton" type="button" class="secondary" disabled>Apply saved audio and caption choices</button>
<p class="field-hint">Applies validated choices to this computer in one save. Audio and caption processing uses its normal apply timing; it does not restart or change current playback.</p>
</section>
<details class="help"><summary>How projects work</summary><div class="help-body"><p>Projects save named media references and mix, subtitle and presentation choices for this room. Save current choices copies the SmoothCast computer’s saved Audio and Captions settings into this project. Apply choices saves the project’s validated Audio and Captions settings on the SmoothCast computer; changes follow each setting’s stated apply timing. Current playback is not restarted or changed.</p><p>Only the person running SmoothCast can create or change projects. A saved message appears only after SmoothCast confirms the current revision. If a save fails, check the connection and retry. Open never starts playback, changes the selected TV or speaker, or adds items to Up Next.</p></div></details>
</section>'''

CSS = '''
#projectsPanel .project-grid{margin-block:var(--sc-space-md)}
#projectsPanel #projectDetails{margin-block:var(--sc-space-md);padding:var(--sc-space-md);border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--card)}
#projectsPanel #projectMissing{color:var(--danger)}
#projectsPanel .project-media-list{display:grid;gap:var(--sc-space-xs);margin:var(--sc-space-sm) 0;padding-inline-start:1.4rem}
#projectsPanel .actions{align-items:end}
#projectsPanel input,#projectsPanel select{min-width:min(16rem,100%)}
#projectHeaderControl{display:flex;align-items:center;gap:var(--sc-space-sm);min-width:0}
#projectHeaderControl[hidden]{display:none}
#projectHeaderSelect{width:clamp(7rem,12vw,12rem);min-width:0;height:36px;margin:0;padding:0 var(--sc-space-sm);font-size:.82rem}
#projectHeaderSelect[hidden]{display:none}
#projectHeaderEdit{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:0 var(--sc-space-sm);border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);font-size:.8rem;font-weight:700;text-decoration:none;white-space:nowrap}
#projectHeaderEdit:hover{border-color:var(--accent)}
#projectHeaderEdit .project-header-edit-compact{display:none}
#projectHeaderStatus{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(max-width:1024px){#projectHeaderSelect{display:none}#projectHeaderEdit{min-width:44px}#projectHeaderEdit .project-header-edit-full{display:none}#projectHeaderEdit .project-header-edit-compact{display:inline}}
@media(max-width:640px){#projectsPanel .actions{align-items:stretch}#projectsPanel .actions>*{min-width:0}}
'''

JS = r'''(()=>{
  const MIX_KEYS=__SC_MIX_KEYS__,SUBTITLE_KEYS=__SC_SUBTITLE_KEYS__;
  const $=id=>document.getElementById(id);
  const list=$("projectSelect"),open=$("projectOpenButton"),name=$("projectRenameName"),save=$("projectSaveButton"),saveChoices=$("projectSaveChoicesButton"),saveMedia=$("projectSaveMediaButton"),applyChoices=$("projectApplyChoicesButton");
  const header=$("projectHeaderControl"),headerList=$("projectHeaderSelect"),headerStatus=$("projectHeaderStatus");
  const headerLabel=header?.querySelector(".project-header-edit-full");
  const status=$("projectStatus"),details=$("projectDetails"),contents=$("projectContents"),missing=$("projectMissing"),mediaList=$("projectMediaList"),retry=$("projectRetryButton");
  if(!list||!status||!open||!name||!save||!saveChoices||!saveMedia||!applyChoices||!mediaList)return;
  let session="",generation=0,current=null,currentAvailability=null,savedName="",loading=false;
  const alive=(s,g)=>!!s&&csrf===s&&!stalePage&&generation===g;
  // A 429 is refused before the server reads the request, so one retry after
  // Retry-After is safe for writes too. Never resend into a later session.
  async function projectPost(body){
    const s=csrf,g=generation;
    try{return await post("/api/mix-projects",body)}
    catch(error){
      if(error.status!==429)throw error;
      await new Promise(resolve=>setTimeout(resolve,(error.retryAfter||1)*1000));
      if(!alive(s,g))throw error;
      return post("/api/mix-projects",body);
    }
  }
  function dirty(){save.disabled=!current||name.value.trim()===savedName;saveChoices.disabled=!current||!HOST_CLIENT;saveMedia.disabled=!current||!HOST_CLIENT;}
  function clear(message=""){
    generation++;session="";current=null;currentAvailability=null;savedName="";loading=false;
    list.replaceChildren(new Option("No saved projects",""));list.disabled=true;open.disabled=true;
    if(header){header.hidden=true;headerList.replaceChildren(new Option("No saved projects",""));headerList.disabled=true;headerList.hidden=true;headerStatus.textContent="";if(headerLabel)headerLabel.textContent="Projects"}
    name.value="";name.disabled=true;save.disabled=true;saveChoices.disabled=true;saveMedia.disabled=true;applyChoices.disabled=true;details.hidden=true;missing.hidden=true;mediaList.replaceChildren();
    retry.hidden=true;status.textContent=message;
  }
  function rows(projects,currentId){
    const fragment=document.createDocumentFragment();
    for(const p of projects){const option=new Option(p.name,p.id);if(p.id===currentId)option.selected=true;fragment.append(option)}
    if(!projects.length)fragment.append(new Option("No saved projects",""));
    list.replaceChildren(fragment);list.disabled=!projects.length;open.disabled=!projects.length;
    if(headerList){headerList.replaceChildren(new Option("Choose project",""),...projects.map(p=>new Option(p.name,p.id)));headerList.options[0].disabled=true;headerList.value=currentId||"";headerList.disabled=!projects.length;headerList.hidden=!projects.length}
    if(headerLabel)headerLabel.textContent=projects.length||!HOST_CLIENT?"Projects":"New project"
  }
  const stable=value=>Array.isArray(value)?value.map(stable):value&&typeof value==="object"?Object.fromEntries(Object.keys(value).sort().map(key=>[key,stable(value[key])])):value;
  const matchesSnapshot=(project,snapshot)=>["media","mix","subtitle","presentation"].every(key=>JSON.stringify(stable(project?.[key]??(key==="media"?[]:{})))===JSON.stringify(stable(snapshot[key])));
  function paint(project,availability){
    current=project;currentAvailability=availability||null;savedName=project.name;name.value=project.name;name.disabled=false;dirty();
    if(headerList)headerList.value=project.id;
    details.hidden=false;
    const media=Array.isArray(project.media)?project.media:[];
    const mixCount=project.mix&&typeof project.mix==="object"?Object.keys(project.mix).length:0;
    const subtitleCount=project.subtitle&&typeof project.subtitle==="object"?Object.keys(project.subtitle).length:0;
    const presentationCount=project.presentation&&typeof project.presentation==="object"?Object.keys(project.presentation).length:0;
    applyChoices.disabled=!HOST_CLIENT||mixCount+subtitleCount===0;
    contents.textContent=media.length+" saved media reference"+(media.length===1?"":"s")+"; "+mixCount+" saved audio choices; "+subtitleCount+" saved caption choices; "+presentationCount+" saved presentation choices. Revision "+project.revision+".";
    const absent=availability?.missing;
    const missingIds=new Set(Array.isArray(absent)?absent:[]),presentIds=new Set(Array.isArray(availability?.present)?availability.present:[]);
    const queueTitles=new Map(queueState.map(item=>[String(item.id),typeof item.title==="string"&&item.title?item.title:String(item.id)]));
    mediaList.replaceChildren(...media.map(id=>{const row=document.createElement("li");row.textContent=(queueTitles.get(id)||id)+(missingIds.has(id)?" · unavailable in this room":presentIds.has(id)?" · available in Up Next":" · availability not checked");return row}));
    if(Array.isArray(absent)&&absent.length){missing.hidden=false;missing.textContent=absent.length+" saved media reference"+(absent.length===1?" is":"s are")+" unavailable in this room. No replacement was selected."}
    else{missing.hidden=true;missing.textContent=""}
  }
  function settingSnapshot(keys){
    if(!hostSettingsLoaded||hostSettingsLoading||$("hostSettingsControls")?.hidden)throw Error("settings_not_ready");
    const values={};
    for(const key of keys){const input=$("hostSetting-"+key);if(!input||input.disabled)throw Error("settings_not_ready");
      if(input.type==="checkbox")values[key]=input.checked;
      else if(input.type==="number"){if(input.value==="")throw Error("settings_not_ready");values[key]=Number(input.value)}
      else values[key]=input.value;
    }
    return values;
  }
  function currentChoices(){return {mix:settingSnapshot(MIX_KEYS),subtitle:settingSnapshot(SUBTITLE_KEYS)}}
  async function refreshList(s=session){
    if(!s||csrf!==s||stalePage)return;
    const g=++generation;loading=true;status.textContent="Loading saved projects…";retry.hidden=true;
    try{
      const d=await projectPost({op:"list"});if(!alive(s,g))return;
      rows(d.projects||[],d.current||"");
      const active=(d.projects||[]).find(p=>p.id===d.current);
      if(active){loading=false;await openProject(active.id,s,g,false)}
      else{current=null;savedName="";name.value="";name.disabled=true;save.disabled=true;details.hidden=true;status.textContent=(d.projects||[]).length?"Choose a saved project to open.":"No projects saved yet. Create one for this room."}
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can view saved projects.":"Project list could not be loaded. Check the connection and retry.";retry.hidden=false}
    finally{if(alive(s,g))loading=false}
  }
  async function openProject(id,s=session,g,ask=true){
    if(!id||!s||csrf!==s||stalePage||loading)return;
    g??=++generation;
    if(ask&&current&&name.value.trim()!==savedName&&!confirm("Discard the unsaved project name before switching?")){list.value=current.id;if(headerList)headerList.value=current.id;return}
    loading=true;open.disabled=true;list.disabled=true;if(headerList)headerList.disabled=true;status.textContent="Opening project…";
    try{
      const d=await projectPost({op:"get",id});if(!alive(s,g))return;
      if(HOST_CLIENT){const changed=await projectPost({op:"switch",id,base_revision:d.project.revision});if(!alive(s,g))return;if(!changed.ok)throw Error("switch_failed")}
      paint(d.project,d.media);list.value=id;
      status.textContent=HOST_CLIENT?"Opened “"+d.project.name+"” · saved revision "+d.project.revision+". Playback was not changed.":"Opened “"+d.project.name+"” read-only. Only the room host can select a project for the room.";
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can open a project.":error.status===409?"This project changed while opening. Reload the project list before retrying.":"Project could not be opened. Your current project remains selected; retry.";list.value=current?.id||"";if(headerList)headerList.value=list.value;retry.hidden=false}
    finally{if(alive(s,g)){loading=false;open.disabled=!list.value;list.disabled=!list.options.length||!list.options[0].value;if(headerList)headerList.disabled=!list.options.length||!list.options[0].value}}
  }
  list.addEventListener("change",()=>{if(list.value)void openProject(list.value)});
  open.addEventListener("click",()=>void openProject(list.value));
  headerList?.addEventListener("change",()=>{if(headerList.value){list.value=headerList.value;void openProject(headerList.value)}});
  name.addEventListener("input",()=>{dirty();if(current&&name.value.trim()!==savedName)status.textContent="Unsaved project name. Save it before switching."});
  $("projectRenameForm").addEventListener("submit",async event=>{
    event.preventDefault();if(!current||save.disabled||loading)return;
    const s=session,g=++generation,previous=current;loading=true;list.disabled=true;save.disabled=true;status.textContent="Saving project name…";
    try{
      const d=await projectPost({op:"rename",id:current.id,base_revision:current.revision,name:name.value});if(!alive(s,g))return;
      if(!d.ok||!Number.isInteger(d.revision))throw Error("save_unconfirmed");
      const check=await projectPost({op:"get",id:current.id});if(!alive(s,g))return;
      if(!check.ok||check.project?.revision!==d.revision)throw Object.assign(Error("save_readback_mismatch"),{status:409});
      current=check.project;savedName=current.name;name.value=savedName;
      const option=list.selectedOptions[0];if(option)option.textContent=savedName;
      const headerOption=headerList?.selectedOptions[0];if(headerOption)headerOption.textContent=savedName;
      status.textContent="Saved “"+savedName+"” · revision "+d.revision+".";
    }catch(error){if(!alive(s,g))return;current=previous;status.textContent=error.status===403?"Only the room host can save projects.":error.status===409?"This project changed on another device. Reload the project list before retrying.":"Save not confirmed. Check the connection and retry; the previous saved revision is unchanged."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;dirty()}}
  });
  saveChoices.addEventListener("click",async()=>{
    if(!current||loading||!HOST_CLIENT)return;
    let choices;try{choices=currentChoices()}catch(error){status.textContent=error.message==="settings_not_ready"?"Host Audio and Captions settings are not ready yet. Retry in a moment.":"Current choices could not be read. Reload host settings and retry.";return}
    const s=session,g=++generation,previous=current,revision=current.revision;
    const snapshot={media:current.media||[],mix:choices.mix,subtitle:choices.subtitle,presentation:current.presentation||{}};
    loading=true;list.disabled=true;saveChoices.disabled=true;status.textContent="Saving current choices…";
    try{
      const d=await projectPost({op:"save",id:current.id,base_revision:revision,...snapshot});if(!alive(s,g))return;
      if(!d.ok||!Number.isInteger(d.revision))throw Error("save_unconfirmed");
      const check=await projectPost({op:"get",id:current.id});if(!alive(s,g))return;
      if(!check.ok||check.project?.revision!==d.revision||!matchesSnapshot(check.project,snapshot))throw Object.assign(Error("save_readback_mismatch"),{status:409});
      paint(check.project,currentAvailability);status.textContent="Saved current Audio and Captions choices · revision "+d.revision+". Playback was not changed.";
    }catch(error){
      if(!alive(s,g))return;
      if(!error.status){
        try{
          const check=await projectPost({op:"get",id:previous.id});if(!alive(s,g))return;
          if(check.ok&&check.project?.revision>revision&&matchesSnapshot(check.project,snapshot)){
            paint(check.project,currentAvailability);
            status.textContent="Saved current Audio and Captions choices · revision "+check.project.revision+". Delayed reply confirmed; playback was not changed.";
            return;
          }
        }catch(readError){if(!alive(s,g))return}
      }
      current=previous;status.textContent=error.status===403?"Only the room host can save project choices.":error.status===409?"This project changed on another device. Reload the project list before retrying.":"Save not confirmed. Check the connection and retry; the previous saved revision is unchanged."
    }
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;dirty()}}
  });
  applyChoices.addEventListener("click",async()=>{
    if(!current||loading||!HOST_CLIENT)return;
    const s=session,g=++generation,id=current.id,revision=current.revision;
    loading=true;list.disabled=true;save.disabled=true;saveChoices.disabled=true;applyChoices.disabled=true;
    status.textContent="Applying saved Audio and Captions choices…";
    try{
      const d=await projectPost({op:"apply",id,base_revision:revision});if(!alive(s,g))return;
      if(!d.ok||d.revision!==revision||!d.settings||typeof d.settings!=="object")throw Error("apply_unconfirmed");
      if(typeof renderHostSettings==="function")renderHostSettings(d.settings);
      status.textContent="Applied saved Audio and Captions choices · revision "+revision+". Current playback was not changed.";
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can apply project choices.":error.status===409?"This project changed on another device. Reload the project list before retrying.":"Apply not confirmed. Check the connection and retry; current playback was not changed."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;dirty();applyChoices.disabled=!HOST_CLIENT||!current||!(Object.keys(current.mix||{}).length+Object.keys(current.subtitle||{}).length)}}
  });
  saveMedia.addEventListener("click",async()=>{
    if(!current||loading||!HOST_CLIENT)return;
    const media=queueState.filter(item=>selectedQueueIds.has(String(item.id))).map(item=>String(item.id));
    if(!media.length){status.textContent="Select one or more items in Up Next, then save their references here.";return}
    const s=session,g=++generation,previous=current,revision=current.revision,observedQueue=queueRevision;
    loading=true;list.disabled=true;saveMedia.disabled=true;status.textContent="Saving selected media references…";
    try{
      const d=await projectPost({op:"save_media",id:current.id,base_revision:revision,queue_revision:observedQueue,media});if(!alive(s,g))return;
      if(!d.ok||!Number.isInteger(d.revision))throw Object.assign(Error("save_unconfirmed"),{status:d.status});
      const check=await projectPost({op:"get",id:current.id});if(!alive(s,g))return;
      if(!check.ok||check.project?.revision!==d.revision)throw Object.assign(Error("save_readback_mismatch"),{status:409});
      paint(check.project,check.media);status.textContent="Saved "+media.length+" selected media reference"+(media.length===1?"":"s")+" · revision "+d.revision+".";
    }catch(error){if(!alive(s,g))return;current=previous;status.textContent=error.status===403?"Only the room host can save project media.":error.status===409?"The project or Up Next changed before the save. Reload the project and reselect the current items before retrying.":error.status===503?"Up Next is not available right now. Check the connection and retry.":"Save not confirmed. Check the connection and retry; the previous saved revision is unchanged."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;dirty()}}
  });
  $("projectCreateForm").addEventListener("submit",async event=>{
    event.preventDefault();const field=$("projectCreateName"),projectName=field.value.trim();if(!session||!projectName||loading)return;
    const s=session,g=++generation;loading=true;list.disabled=true;status.textContent="Creating project…";
    try{
      if(!HOST_CLIENT)throw Object.assign(Error("host_only"),{status:403});
      const choices=currentChoices();
      const d=await projectPost({op:"create",name:projectName,media:[],mix:choices.mix,subtitle:choices.subtitle,presentation:{}});if(!alive(s,g))return;
      if(!d.ok||!d.project)throw Error("create_unconfirmed");
      field.value="";rows([...(Array.from(list.options).filter(option=>option.value).map(option=>({id:option.value,name:option.textContent}))),{id:d.project.id,name:d.project.name}],d.project.id);
      paint(d.project,{present:[],missing:[]});status.textContent="Saved “"+d.project.name+"” · revision "+d.project.revision+".";
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can create projects.":error.message==="settings_not_ready"?"Host Audio and Captions settings are not ready yet. Retry in a moment.":"Project was not saved. Check the name and connection, then retry."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;open.disabled=!list.value}}
  });
  retry.addEventListener("click",()=>void refreshList());
  if(headerStatus&&typeof MutationObserver==="function")new MutationObserver(()=>{headerStatus.textContent=status.textContent}).observe(status,{childList:true,characterData:true,subtree:true});
  window.scProjectSessionReady=()=>{if(csrf&&csrf!==session){session=csrf;current=null;savedName="";if(header)header.hidden=false;void refreshList(session)}};
  window.scProjectSessionEnded=()=>clear();
  if(csrf)window.scProjectSessionReady();
})();'''

JS = (JS.replace("__SC_MIX_KEYS__", json.dumps(MIX_KEYS))
      .replace("__SC_SUBTITLE_KEYS__", json.dumps(SUBTITLE_KEYS)))
