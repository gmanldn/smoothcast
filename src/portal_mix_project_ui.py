"""Named project pane for the LAN room (#6851).

This UI edits project metadata only. Opening a project never touches the shared
queue, playback target or transport.
"""
from __future__ import annotations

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
</section>
</div>
<section id="projectDetails" aria-labelledby="projectDetailsHeading" hidden>
<h3 id="projectDetailsHeading">Saved project contents</h3>
<p id="projectContents" class="field-hint"></p>
<p id="projectMissing" class="field-hint" role="status" hidden></p>
</section>
<details class="help"><summary>How projects work</summary><div class="help-body"><p>Projects save named media references and mix, subtitle and presentation choices for this room. Open loads the saved project record; it never starts playback, changes the selected TV or speaker, or adds items to Up Next.</p><p>Only the room host can create or change projects. A saved message appears only after the SmoothCast computer confirms the current revision. If a save fails, check the connection and retry.</p></div></details>
</section>'''

CSS = '''
#projectsPanel .project-grid{margin-block:var(--sc-space-md)}
#projectsPanel #projectDetails{margin-block:var(--sc-space-md);padding:var(--sc-space-md);border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--card)}
#projectsPanel #projectMissing{color:var(--danger)}
#projectsPanel .actions{align-items:end}
#projectsPanel input,#projectsPanel select{min-width:min(16rem,100%)}
@media(max-width:640px){#projectsPanel .actions{align-items:stretch}#projectsPanel .actions>*{min-width:0}}
'''

JS = r'''(()=>{
  const $=id=>document.getElementById(id);
  const list=$("projectSelect"),open=$("projectOpenButton"),name=$("projectRenameName"),save=$("projectSaveButton");
  const status=$("projectStatus"),details=$("projectDetails"),contents=$("projectContents"),missing=$("projectMissing"),retry=$("projectRetryButton");
  if(!list||!status||!open||!name||!save)return;
  let session="",generation=0,current=null,savedName="",loading=false;
  const alive=(s,g)=>!!s&&csrf===s&&!stalePage&&generation===g;
  function dirty(){save.disabled=!current||name.value.trim()===savedName;}
  function clear(message=""){
    generation++;session="";current=null;savedName="";loading=false;
    list.replaceChildren(new Option("No saved projects",""));list.disabled=true;open.disabled=true;
    name.value="";name.disabled=true;save.disabled=true;details.hidden=true;missing.hidden=true;
    retry.hidden=true;status.textContent=message;
  }
  function rows(projects,currentId){
    const fragment=document.createDocumentFragment();
    for(const p of projects){const option=new Option(p.name,p.id);if(p.id===currentId)option.selected=true;fragment.append(option)}
    if(!projects.length)fragment.append(new Option("No saved projects",""));
    list.replaceChildren(fragment);list.disabled=!projects.length;open.disabled=!projects.length;
  }
  function paint(project,availability){
    current=project;savedName=project.name;name.value=project.name;name.disabled=false;dirty();
    details.hidden=false;
    const media=Array.isArray(project.media)?project.media:[];
    const choices=["mix","subtitle","presentation"].filter(key=>project[key]&&Object.keys(project[key]).length);
    contents.textContent=media.length+" saved media reference"+(media.length===1?"":"s")+"; "+(choices.length?"saved choices: "+choices.join(", "):"no mix, subtitle or presentation choices yet")+". Revision "+project.revision+".";
    const absent=availability?.missing;
    if(Array.isArray(absent)&&absent.length){missing.hidden=false;missing.textContent=absent.length+" saved media reference"+(absent.length===1?" is":"s are")+" unavailable in this room. No replacement was selected."}
    else{missing.hidden=true;missing.textContent=""}
  }
  async function refreshList(s=session){
    if(!s||csrf!==s||stalePage)return;
    const g=++generation;loading=true;status.textContent="Loading saved projects…";retry.hidden=true;
    try{
      const d=await post("/api/mix-projects",{op:"list"});if(!alive(s,g))return;
      rows(d.projects||[],d.current||"");
      const active=(d.projects||[]).find(p=>p.id===d.current);
      if(active){loading=false;await openProject(active.id,s,g,false)}
      else{current=null;savedName="";name.value="";name.disabled=true;save.disabled=true;details.hidden=true;status.textContent=(d.projects||[]).length?"Choose a saved project to open.":"No projects saved yet. Create one for this room."}
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can view saved projects.":"Project list could not be loaded. Check the connection and retry.";retry.hidden=false}
    finally{if(alive(s,g))loading=false}
  }
  async function openProject(id,s=session,g=++generation,ask=true){
    if(!id||!s||csrf!==s||stalePage||loading)return;
    if(ask&&current&&name.value.trim()!==savedName&&!confirm("Discard the unsaved project name before switching?")){list.value=current.id;return}
    loading=true;open.disabled=true;list.disabled=true;status.textContent="Opening project…";
    try{
      const d=await post("/api/mix-projects",{op:"get",id});if(!alive(s,g))return;
      const changed=await post("/api/mix-projects",{op:"switch",id});if(!alive(s,g))return;
      if(!changed.ok)throw Error("switch_failed");
      paint(d.project,d.media);list.value=id;status.textContent="Opened “"+d.project.name+"” · saved revision "+d.project.revision+". Playback was not changed.";
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can open a project.":"Project could not be opened. Your current project remains selected; retry.";list.value=current?.id||"";retry.hidden=false}
    finally{if(alive(s,g)){loading=false;open.disabled=!list.value;list.disabled=!list.options.length||!list.options[0].value}}
  }
  list.addEventListener("change",()=>{if(list.value)void openProject(list.value)});
  open.addEventListener("click",()=>void openProject(list.value));
  name.addEventListener("input",()=>{dirty();if(current&&name.value.trim()!==savedName)status.textContent="Unsaved project name. Save it before switching."});
  $("projectRenameForm").addEventListener("submit",async event=>{
    event.preventDefault();if(!current||save.disabled||loading)return;
    const s=session,g=++generation,previous=current;loading=true;list.disabled=true;save.disabled=true;status.textContent="Saving project name…";
    try{
      const d=await post("/api/mix-projects",{op:"rename",id:current.id,base_revision:current.revision,name:name.value});if(!alive(s,g))return;
      if(!d.ok||!Number.isInteger(d.revision))throw Error("save_unconfirmed");
      const check=await post("/api/mix-projects",{op:"get",id:current.id});if(!alive(s,g))return;
      if(!check.ok||check.project?.revision!==d.revision)throw Object.assign(Error("save_readback_mismatch"),{status:409});
      current=check.project;savedName=current.name;name.value=savedName;
      const option=list.selectedOptions[0];if(option)option.textContent=savedName;
      status.textContent="Saved “"+savedName+"” · revision "+d.revision+".";
    }catch(error){if(!alive(s,g))return;current=previous;status.textContent=error.status===403?"Only the room host can save projects.":error.status===409?"This project changed on another device. Reload the project list before retrying.":"Save not confirmed. Check the connection and retry; the previous saved revision is unchanged."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;dirty()}}
  });
  $("projectCreateForm").addEventListener("submit",async event=>{
    event.preventDefault();const field=$("projectCreateName"),projectName=field.value.trim();if(!session||!projectName||loading)return;
    const s=session,g=++generation;loading=true;list.disabled=true;status.textContent="Creating project…";
    try{
      const d=await post("/api/mix-projects",{op:"create",name:projectName,media:[],mix:{},subtitle:{},presentation:{}});if(!alive(s,g))return;
      if(!d.ok||!d.project)throw Error("create_unconfirmed");
      field.value="";rows([...(Array.from(list.options).filter(option=>option.value).map(option=>({id:option.value,name:option.textContent}))),{id:d.project.id,name:d.project.name}],d.project.id);
      paint(d.project,{present:[],missing:[]});status.textContent="Saved “"+d.project.name+"” · revision "+d.project.revision+".";
    }catch(error){if(!alive(s,g))return;status.textContent=error.status===403?"Only the room host can create projects.":"Project was not saved. Check the name and connection, then retry."}
    finally{if(alive(s,g)){loading=false;list.disabled=!list.options.length||!list.options[0].value;open.disabled=!list.value}}
  });
  retry.addEventListener("click",()=>void refreshList());
  window.scProjectSessionReady=()=>{if(csrf&&csrf!==session){session=csrf;current=null;savedName="";void refreshList(session)}};
  window.scProjectSessionEnded=()=>clear();
  if(csrf)window.scProjectSessionReady();
})();'''
