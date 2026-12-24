"""Host-only folder editors for the web Settings pane (#2094).

Markup and script served inside the settings catalogue. Folder names and paths
reach the page only after the host session asks for them, and are always
written with ``textContent``.
"""
from __future__ import annotations


def panel_html() -> str:
    return _PANEL


_PANEL = r"""<section id="hostFolders" class="preference-map" hidden aria-labelledby="hostFoldersHeading">
<h4 id="hostFoldersHeading">Folders on the SmoothCast computer</h4>
<p class="field-hint">Choose folders from the computer's own disks. Files are never removed by changing a folder here.</p>
<section aria-label="Library folders settings"><h5>Library folders</h5>
<p class="field-hint">Folders SmoothCast indexes on this computer. Shared folders can be searched and played from every device in the house.</p>
<p id="hostLibraryIndexNote" class="field-hint" role="status" aria-live="polite" hidden></p>
<ul id="hostLibraryList" class="host-folder-list"></ul>
<button id="hostLibraryAdd" type="button" class="secondary">Add folder…</button></section>
<section aria-label="Subtitle search folders settings"><h5>Search other folders for subtitles</h5>
<p class="field-hint">When Auto finds no sidecar next to the film, look in these folders. Nothing is downloaded.</p>
<ul id="hostSubtitleList" class="host-folder-list"></ul>
<button id="hostSubtitleAdd" type="button" class="secondary">Add folder…</button></section>
<section aria-label="External subtitle file settings"><h5>External subtitle file</h5>
<p class="field-hint">Use one subtitle file (.srt, .vtt, .ttml, .ass or .ssa) from this computer for the next film.</p>
<p id="hostSubtitleFileCurrent" class="field-hint"></p>
<button id="hostSubtitleFileChoose" type="button" class="secondary">Choose file…</button>
<button id="hostSubtitleFileClear" type="button" class="secondary">Back to Auto</button></section>
<section aria-label="Playlist settings"><h5>Playlists</h5>
<p class="field-hint">Load a playlist (.m3u, .pls or .xspf) into the queue, or save the queue as an .m3u. Saving never replaces an existing file.</p>
<label for="hostPlaylistName">Playlist file name</label>
<input id="hostPlaylistName" type="text" maxlength="120" value="smoothcast_playlist.m3u">
<button id="hostPlaylistLoad" type="button" class="secondary">Load playlist…</button>
<button id="hostPlaylistSave" type="button" class="secondary">Save queue in a folder…</button></section>
<section aria-label="Storage folder settings"><h5>Buffering &amp; upload storage</h5>
<p class="field-hint">Where the room keeps guest uploads and progressive-cast buffers.</p>
<p id="hostStorageCurrent" class="field-hint"></p>
<button id="hostStorageChoose" type="button" class="secondary">Choose folder…</button>
<button id="hostStorageReset" type="button" class="secondary">Reset to default</button></section>
<section aria-label="Screenshot folder settings"><h5>Screenshots</h5>
<p class="field-hint">Where screenshots captured from the current film are saved on this computer.</p>
<p id="hostScreenshotFolderCurrent" class="field-hint"></p>
<button id="hostScreenshotFolderChoose" type="button" class="secondary">Choose folder…</button>
<button id="hostScreenshotFolderReset" type="button" class="secondary">Reset to Pictures</button></section>
<p id="hostFoldersStatus" class="field-hint" role="status" aria-live="polite"></p>
<dialog id="hostFolderBrowser" aria-labelledby="hostFolderBrowserTitle">
<h4 id="hostFolderBrowserTitle">Choose a folder</h4>
<p id="hostFolderBrowserPath" class="field-hint"></p>
<div id="hostFolderRoots"></div>
<button id="hostFolderUp" type="button" class="secondary">Up one level</button>
<ul id="hostFolderEntries" class="host-folder-list"></ul>
<ul id="hostFolderFiles" class="host-folder-list"></ul>
<p id="hostFolderBrowserMsg" class="field-hint" role="status"></p>
<div><button id="hostFolderUse" type="button">Use this folder</button>
<button id="hostFolderCancel" type="button" class="secondary">Cancel</button></div>
</dialog>
<script type="text/javascript">
(()=>{
const gate=document.getElementById("hostSettingsControls"),box=document.getElementById("hostFolders");
if(!gate||!box)return;
const byId=id=>document.getElementById(id),status=byId("hostFoldersStatus"),dlg=byId("hostFolderBrowser");
const KIND_LABELS={auto:"Auto",video:"Films & TV",music:"Music",photos:"Photos & home video"};
let loaded=false,onPick=null,here=null,parent=null,fileMode=false;
const call=body=>post("/api/update",body);
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
function button(text,handler,cls){const b=el("button",text,cls||"secondary");b.type="button";b.addEventListener("click",handler);return b}
async function run(body,done){
  status.textContent="Saving…";
  try{const d=await call(body);render(d);status.textContent=done||"Saved on this computer."}
  catch(error){status.textContent=error.message||"Could not change that folder."}
}
function render(d){
  const note=byId("hostLibraryIndexNote"),bad=!!(d.indexer&&d.indexer.failed);
  note.textContent=bad?d.indexer.message:"";note.hidden=!bad;
  const lib=byId("hostLibraryList");lib.replaceChildren();
  if(!d.library.length)lib.append(el("li","No library folders yet. Add the folders that hold your films, shows and music.","empty"));
  for(const f of d.library){
    const li=el("li");li.append(el("strong",f.path));
    const name=el("input");name.type="text";name.maxLength=40;name.value=f.label;name.setAttribute("aria-label","Name for "+f.path);
    name.addEventListener("change",()=>run({action:"folders",op:"library_update",id:f.id,label:name.value}));
    const kind=el("select");kind.setAttribute("aria-label","Contains, "+f.label);
    for(const k of d.library_kinds){const o=el("option",KIND_LABELS[k]||k);o.value=k;o.selected=k===f.kind;kind.append(o)}
    kind.addEventListener("change",()=>run({action:"folders",op:"library_update",id:f.id,kind:kind.value}));
    const share=el("input");share.type="checkbox";share.checked=f.shared;share.setAttribute("aria-label","Share "+f.label+" with the house");
    share.addEventListener("change",()=>run({action:"folders",op:"library_update",id:f.id,shared:share.checked}));
    const shareLabel=el("label");shareLabel.append(share," Share with the house");
    li.append(name,kind,shareLabel,button("Stop indexing this folder",()=>{
      if(confirm("Stop indexing “"+f.label+"”? Its entries disappear from house search. Files are kept."))run({action:"folders",op:"library_remove",id:f.id})}));
    lib.append(li);
  }
  const sub=byId("hostSubtitleList");sub.replaceChildren();
  if(!d.subtitle.length)sub.append(el("li","No extra folders. Auto only looks next to each film.","empty"));
  for(const path of d.subtitle){const li=el("li");li.append(el("span",path),button("Remove",()=>run({action:"folders",op:"subtitle_remove",path})));sub.append(li)}
  byId("hostSubtitleFileCurrent").textContent=d.subtitle_file?"Current: "+d.subtitle_file:"No file chosen. Auto is used.";
  byId("hostSubtitleFileClear").disabled=!d.subtitle_file;
  byId("hostStorageCurrent").textContent="Current: "+d.storage.path+(d.storage.custom?"":" (default)");
  byId("hostStorageReset").disabled=!d.storage.custom;
  byId("hostScreenshotFolderCurrent").textContent="Current: "+d.screenshot.path+(d.screenshot.custom?"":" (Pictures default)");
  byId("hostScreenshotFolderReset").disabled=!d.screenshot.custom;
}
async function listFolder(path){
  const msg=byId("hostFolderBrowserMsg");msg.textContent="Loading…";
  try{
    const d=await call({action:"browse",path,files:fileMode});
    here=d.path;parent=d.parent;byId("hostFolderBrowserPath").textContent=d.path;byId("hostFolderUp").disabled=!d.parent;
    byId("hostFolderRoots").replaceChildren(...d.roots.map(r=>button(r.name,()=>listFolder(r.path))));
    byId("hostFolderEntries").replaceChildren(...d.folders.map(f=>{const li=el("li");li.append(button(f.name,()=>listFolder(f.path)));return li}));
    byId("hostFolderFiles").replaceChildren(...(d.files||[]).map(f=>{const li=el("li");li.append(button(f.name,()=>{const pick=onPick;dlg.close();if(pick)pick(f.path)}));return li}));
    byId("hostFolderUse").hidden=!!fileMode;
    msg.textContent=d.folders.length||(d.files||[]).length?(d.truncated?"Showing the first folders only.":""):"No sub-folders here.";
  }catch(error){msg.textContent=error.message||"Could not list that folder."}
}
function choose(title,handler,files){onPick=handler;fileMode=files||false;byId("hostFolderBrowserTitle").textContent=title;dlg.showModal();void listFolder(here)}
byId("hostFolderUp").addEventListener("click",()=>{if(parent)void listFolder(parent)});
byId("hostFolderCancel").addEventListener("click",()=>dlg.close());
byId("hostFolderUse").addEventListener("click",()=>{const pick=onPick,path=here;dlg.close();if(pick&&path)pick(path)});
byId("hostLibraryAdd").addEventListener("click",()=>choose("Choose a library folder",path=>run({action:"folders",op:"library_add",path})));
byId("hostSubtitleAdd").addEventListener("click",()=>choose("Choose a subtitle search folder",path=>run({action:"folders",op:"subtitle_add",path})));
byId("hostSubtitleFileChoose").addEventListener("click",()=>choose("Choose a subtitle file",path=>run({action:"folders",op:"subtitle_file",path},"Subtitle file selected."),true));
byId("hostSubtitleFileClear").addEventListener("click",()=>run({action:"folders",op:"subtitle_file_clear"},"Subtitles back to Auto."));
async function playlist(body,done){
  status.textContent="Working…";
  try{const d=await post("/api/update",{action:"playback",...body});const p=d.playlist||{};
    status.textContent=p.saved?"Saved "+p.saved+".":(done+" "+(p.added||0)+" added"+(p.skipped?", "+p.skipped+" skipped":"")+".")}
  catch(error){status.textContent=error.message||"Could not do that."}
}
byId("hostPlaylistLoad").addEventListener("click",()=>choose("Choose a playlist",path=>playlist({op:"playlist_load",path},"Playlist loaded:"),"playlist"));
byId("hostPlaylistSave").addEventListener("click",()=>choose("Choose a folder for the playlist",folder=>playlist({op:"playlist_save",folder,name:byId("hostPlaylistName").value})));
byId("hostStorageChoose").addEventListener("click",()=>choose("Choose buffering & upload storage folder",path=>run({action:"folders",op:"storage_set",path},"Storage folder updated.")));
byId("hostStorageReset").addEventListener("click",()=>run({action:"folders",op:"storage_reset"},"Storage folder reset to default."));
byId("hostScreenshotFolderChoose").addEventListener("click",()=>choose("Choose screenshot folder",path=>run({action:"folders",op:"screenshot_set",path},"Screenshot folder updated.")));
byId("hostScreenshotFolderReset").addEventListener("click",()=>run({action:"folders",op:"screenshot_reset"},"Screenshot folder reset to Pictures."));
async function sync(){
  box.hidden=gate.hidden;
  if(gate.hidden||loaded)return;loaded=true;
  try{render(await call({action:"folders",op:"state"}))}catch(error){loaded=false;status.textContent=error.message||"Folders are unavailable."}
}
new MutationObserver(sync).observe(gate,{attributes:true,attributeFilter:["hidden"]});sync();
})();
</script></section>"""
