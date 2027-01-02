"""Host-only settings export and watched-state import for the web Settings pane (#2094).

Markup and script served inside the settings catalogue. Both operations use the
existing host-only routes (``GET /api/export`` and ``POST /api/import``); the
page never receives a host path, and everything dynamic is written with
``textContent`` or a blob download link.
"""
from __future__ import annotations

import portal_plex_move_panel


def panel_html() -> str:
    return _PANEL.replace("<!--plex-move-->", portal_plex_move_panel.PANEL)


_PANEL = r"""<section id="hostTransfer" class="preference-map" hidden aria-labelledby="hostTransferHeading">
<h4 id="hostTransferHeading">Export and import</h4>
<div class="host-setting"><strong>Export settings and queue</strong>
<span class="field-hint">Plain files for this computer: queue, history, rooms and preferences. Tokens, PINs and passwords are never included.</span>
<button id="hostExportRun" type="button" class="secondary">Prepare export</button>
<ul id="hostExportFiles" class="host-folder-list"></ul></div>
<!--plex-move-->
<div class="host-setting"><strong>Import watched state</strong>
<span class="field-hint">Match a Jellyfin, Plex or Kodi export against your library folders. Preview first; nothing changes until you apply.</span>
<label for="hostImportSource">Source</label>
<select id="hostImportSource"><option value="jellyfin">Jellyfin (items.json)</option><option value="plex">Plex (library.csv)</option><option value="kodi">Kodi (MyVideos.db)</option></select>
<label for="hostImportFile">Export file</label>
<input id="hostImportFile" type="file">
<span><button id="hostImportPreview" type="button" class="secondary">Preview</button>
<button id="hostImportApply" type="button" class="secondary" disabled>Apply</button></span>
<span id="hostImportResult" class="field-hint" role="status" aria-live="polite"></span></div>
<script type="text/javascript">
(()=>{
const gate=document.getElementById("hostSettingsControls"),box=document.getElementById("hostTransfer");
if(!gate||!box)return;
const byId=id=>document.getElementById(id),MAX_BYTES=8*1024*1024;
const files=byId("hostExportFiles"),run=byId("hostExportRun"),out=byId("hostImportResult");
const preview=byId("hostImportPreview"),apply=byId("hostImportApply"),pick=byId("hostImportFile"),source=byId("hostImportSource");
function sync(){box.hidden=gate.hidden}
new MutationObserver(sync).observe(gate,{attributes:true,attributeFilter:["hidden"]});sync();
function item(text,cls){const li=document.createElement("li");li.textContent=text;if(cls)li.className=cls;return li}
run.addEventListener("click",async()=>{
  run.disabled=true;files.replaceChildren(item("Preparing…","empty"));
  try{
    const r=await fetch("/api/export",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const d=await r.json();if(!r.ok)throw Error(d.error||"Export is unavailable");
    files.replaceChildren(...Object.keys(d.files).sort().map(name=>{
      const a=document.createElement("a");a.textContent="Download "+name;a.download=name;
      a.href=URL.createObjectURL(new Blob([d.files[name]],{type:"text/plain;charset=utf-8"}));
      const li=document.createElement("li");li.append(a);return li}));
    if(d.notice)files.prepend(item(d.notice));
  }catch(error){files.replaceChildren(item(error.message||"Export is unavailable","empty"))}
  finally{run.disabled=false}
});
function readBase64(file){
  return new Promise((done,fail)=>{const reader=new FileReader();
    reader.onerror=()=>fail(Error("The file could not be read"));
    reader.onload=()=>done(String(reader.result).split(",",2)[1]||"");
    reader.readAsDataURL(file)});
}
async function send(applyChanges){
  const file=pick.files&&pick.files[0];
  if(!file){out.textContent="Choose the export file first.";return}
  if(file.size>MAX_BYTES){out.textContent="That file is too large to import here (limit 8 MB)."+(source.value==="plex"?" For Plex\u2019s own database, use Move from Plex above.":"");return}
  preview.disabled=true;apply.disabled=true;out.textContent=applyChanges?"Applying…":"Checking…";
  try{
    const d=await post("/api/import",{source:source.value,data:await readBase64(file),apply:applyChanges});
    out.textContent=(d.applied?"Applied: "+d.changed+" updated. ":"Preview: ")+d.matched+" matched, "+d.ambiguous+" ambiguous, "+d.unmatched+" not found of "+d.exported+" exported."+(d.applied?"":" Press Apply to save the matches.");
    apply.disabled=d.applied||d.matched===0;
  }catch(error){out.textContent=error.message||"Import failed."}
  finally{preview.disabled=false}
}
preview.addEventListener("click",()=>send(false));
apply.addEventListener("click",()=>send(true));
for(const control of [pick,source])control.addEventListener("change",()=>{apply.disabled=true;out.textContent=""});
})();
</script></section>"""
