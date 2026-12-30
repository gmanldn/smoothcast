"""Markup and script for list searches in Find and their Settings rows (#9139).

Guests and the host use the Find tools; only the host has the Settings rows.
Lists are read and split in the browser; each line then goes through the same
search and queue routes a person uses, one at a time.
"""
from __future__ import annotations

from html import escape

import find_extras


def settings_html() -> str:
    rows = "".join(
        f'<li><label><input type="checkbox" id="findFeature-{name}" data-find-feature="{name}" title="{escape(why, quote=True)}">'
        f'<span>{escape(title)}<small class="field-hint">{escape(why)}</small></span></label></li>'
        for name, (title, why) in find_extras.FEATURES.items())
    return f"""<div class="tracker-manager">
<div class="tracker-heading"><h5>Lists and automatic search</h5></div>
<ul class="magnet-ticks" aria-label="List search features">{rows}</ul>
<p id="findUpstreamNotice" class="field-hint" role="status" hidden></p>
<p id="findHealthSummary" class="field-hint">Sources not checked yet.</p>
<ul id="findHealthRows" aria-label="Search source status"></ul>
<div class="queue-actions"><button type="submit" title="Why use it: apply the list and automatic search feature choices to future searches.">Save list settings</button></div>
</div>"""


def find_html() -> str:
    return """<details id="findLists" class="help" hidden><summary>Lists and new releases</summary><div class="help-body">
<div id="findListImport"><label for="findListText">Titles or songs, one per line (or CSV or m3u)</label>
<textarea id="findListText" rows="4" maxlength="20000"></textarea>
<label for="findListFile">Or choose a list file</label><input id="findListFile" type="file" accept=".txt,.csv,.m3u,.m3u8,text/plain">
<p id="findListLimit" class="field-hint" hidden>Guests can list up to 20 titles at a time.</p>
<div class="queue-actions"><button id="findListSearch" type="button">Search these titles</button><button id="findListSongs" type="button" class="secondary">Add songs to Up Next</button></div></div>
<div id="findSeason" class="queue-actions"><label for="findSeasonShow">Show</label><input id="findSeasonShow" type="text" maxlength="150"><label for="findSeasonNumber">Season</label><input id="findSeasonNumber" type="number" min="1" max="99" value="1"><label for="findSeasonEpisodes">Episodes</label><input id="findSeasonEpisodes" type="number" min="1" max="40" value="10"><button id="findSeasonSearch" type="button" class="secondary">Search season</button></div>
<div id="findReleases" class="queue-actions"><button id="findReleasesSearch" type="button" class="secondary">Show new releases</button></div>
<div class="queue-actions"><button id="findListStop" type="button" class="secondary" hidden>Stop</button></div>
<p id="findListStatus" class="field-hint" role="status" aria-live="polite"></p>
<ul id="findListRows" class="find-list" aria-label="List search results"></ul>
</div></details>"""


def script() -> str:
    return _SCRIPT.rstrip("\n")


_SCRIPT = r"""const FIND_LIST_MAX=100,FIND_GUEST_LIST_MAX=20;
let findFeatures={},findReleaseRows=[],findListRun=0;
function parseFindList(text){
  const lines=String(text||"").replace(/^\ufeff/,"").split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  const csv=line=>{const cells=[];let cell="",quoted=false;for(let i=0;i<line.length;i++){const c=line[i];if(c==='"'){if(quoted&&line[i+1]==='"'){cell+=c;i++}else quoted=!quoted}else if(c===","&&!quoted){cells.push(cell);cell=""}else cell+=c}cells.push(cell);return cells};
  const head=lines.length?csv(lines[0]).map(s=>s.trim().toLowerCase()):[];
  const column=head.findIndex(s=>s==="name"||s==="title");
  let values=[];
  if(column>=0&&head.length>1)values=lines.slice(1).map(line=>csv(line)[column]||"");
  else if(lines.some(l=>l.startsWith("#EXT"))){
    let named=false;
    for(const line of lines){
      if(line.startsWith("#EXTINF:")){values.push(line.slice(line.indexOf(",")+1));named=true}
      else if(!line.startsWith("#")){if(!named)values.push(line.split(/[\\/]/).pop().replace(/\.[a-z0-9]{2,4}$/i,""));named=false}
    }
  }else values=lines;
  const seen=new Set(),out=[];
  for(const value of values){
    const title=value.replace(/\s+/g," ").trim().slice(0,150),key=title.toLowerCase();
    if(title&&!seen.has(key)){seen.add(key);out.push(title)}
    if(out.length>=FIND_LIST_MAX)break;
  }
  return out;
}
function seasonTitles(show,season,episodes){
  const two=n=>String(n).padStart(2,"0"),name=show.trim();
  if(!name||!(season>=1&&season<=99)||!(episodes>=1&&episodes<=40))return [];
  return Array.from({length:Math.floor(episodes)},(_,i)=>name+" S"+two(Math.floor(season))+"E"+two(i+1));
}
function paintFindExtras(data){
  findFeatures=data.find_features||{};
  for(const box of document.querySelectorAll("input[data-find-feature]"))box.checked=findFeatures[box.dataset.findFeature]!==false;
  const daily=data.find_daily||{};
  findReleaseRows=Array.isArray(daily.releases)?daily.releases:[];
  const list=$("findHealthRows");list.replaceChildren();
  for(const [name,ok] of Object.entries(daily.sources||{})){
    const row=document.createElement("li");row.textContent=name+": "+(ok?"Answering":"No answer");list.append(row);
  }
  $("findHealthSummary").textContent=daily.checked?"Last checked "+new Date(daily.checked*1000).toLocaleString()+".":"Sources not checked yet. The first check runs when you search.";
  const notice=$("findUpstreamNotice"),up=daily.upstream;
  notice.hidden=!up;
  notice.textContent=up?"rssnyder/fetch-movies has a new commit "+up.commit+" (changed: "+(up.files.join(", ")||"not listed")+"). Nothing was downloaded or run. Raise a ticket to have it reviewed.":"";
  const on=name=>findFeatures[name]!==false;
  $("findListLimit").hidden=lastRoom?.can_rename===true;
  $("findListImport").hidden=!(on("film_lists")||on("song_lists"));
  $("findListSearch").hidden=!on("film_lists");$("findListSongs").hidden=!on("song_lists");
  $("findSeason").hidden=!on("seasons");$("findReleases").hidden=!on("new_releases");
  $("findLists").hidden=!["film_lists","song_lists","seasons","new_releases"].some(on);
}
const findPause=ms=>new Promise(done=>setTimeout(done,ms));
// A 429 waits as long as the host asks, once; the list never bursts.
async function findPost(path,body){
  try{return await post(path,body)}
  catch(error){if(error.status!==429)throw error;await findPause((error.retryAfter||5)*1000);return post(path,body)}
}
async function addTopYouTube(title){
  const found=await findPost("/api/search/youtube",{q:title.slice(0,200)});
  const top=(found.results||[]).find(r=>r&&/^[A-Za-z0-9_-]{11}$/.test(r.id||""));
  if(!top)return "No YouTube video found";
  const native=linkCapabilities.youtube_playback===true,name=String(top.title||title).slice(0,120);
  await findPost(native?"/api/link-jobs/playback":"/api/link-jobs",{url:"https://www.youtube.com/watch?v="+top.id,
    request_id:"yt-"+Date.now()+"-"+Math.random().toString(36).slice(2),...(native?{title:name}:{})});
  return "Added to Up Next: "+name;
}
function findListRow(title){
  const row=document.createElement("li"),info=document.createElement("div"),name=document.createElement("strong");
  const state=document.createElement("div"),actions=document.createElement("div");
  row.className="queue-item";name.textContent=title;state.className="muted";state.textContent="Waiting";actions.className="queue-actions";
  const open=document.createElement("button");open.type="button";open.className="tiny secondary";open.textContent="Open in Find";
  open.setAttribute("aria-label","Open "+title+" in Find");
  // The full result set: add to queue, where to watch and trailers.
  open.addEventListener("click",()=>{const input=$("findInput");input.value=title;input.dispatchEvent(new Event("input"));$("magnetSearch").click();$("magnetResultsPanel").scrollIntoView({block:"start"})});
  actions.append(open);
  if(findFeatures.youtube_top!==false){
    const top=document.createElement("button");top.type="button";top.className="tiny secondary";top.textContent="Add top YouTube result";
    top.setAttribute("aria-label","Add top YouTube result for "+title);
    top.addEventListener("click",async()=>{top.disabled=true;try{state.textContent=await addTopYouTube(title);void refresh()}catch(error){state.textContent=error.message;top.disabled=false}});
    actions.append(top);
  }
  info.append(name,state);row.append(info,actions);$("findListRows").append(row);
  return state;
}
async function runFindList(titles,songs,note=""){
  const run=++findListRun,session=csrf,status=$("findListStatus"),stop=$("findListStop");
  const rows=$("findListRows");rows.replaceChildren();
  if(!titles.length){status.textContent="Nothing to search. Add at least one title.";return}
  const states=titles.map(findListRow),auto=songs||findFeatures.auto_search!==false;
  if(!auto){for(const state of states)state.textContent="Automatic search is off";status.textContent=titles.length+" titles listed."+note;return}
  stop.hidden=false;
  let done=0;
  for(const [i,title] of titles.entries()){
    if(run!==findListRun||csrf!==session)break;
    status.textContent="Searching "+(i+1)+" of "+titles.length+"…";states[i].textContent="Searching";
    try{
      if(songs)states[i].textContent=await addTopYouTube(title);
      else{
        const data=await findPost("/api/search/magnets",{q:title.length<3?title+"  film":title});
        const count=Array.isArray(data.results)?data.results.length:0;
        states[i].textContent=count?count+(count===1?" magnet result":" magnet results"):"No magnet found. Open in Find for where to watch and trailers";
      }
      done++;
    }catch(error){states[i].textContent=error.message}
    if(i+1<titles.length)await findPause(2000);
  }
  if(songs)void refresh();
  if(run===findListRun){stop.hidden=true;status.textContent=done+" of "+titles.length+(songs?" songs handled.":" titles searched.")+note}
}
// A pasted or chosen list is capped for guests; the server's own limits apply to everyone.
function runPastedList(songs){
  window.scDraftSaved?.($("findListText"));
  const all=parseFindList($("findListText").value),max=lastRoom?.can_rename===true?FIND_LIST_MAX:FIND_GUEST_LIST_MAX;
  void runFindList(all.slice(0,max),songs,all.length>max?" Only the first "+max+" were taken.":"");
}
$("findListSearch").addEventListener("click",()=>runPastedList(false));
$("findListSongs").addEventListener("click",()=>runPastedList(true));
$("findListFile").addEventListener("change",async()=>{const file=$("findListFile").files[0];if(!file)return;
  if(file.size>200000){$("findListStatus").textContent="That list file is too large (200 kB at most).";return}
  $("findListText").value=(await file.text()).slice(0,20000)});
$("findSeasonSearch").addEventListener("click",()=>runFindList(seasonTitles($("findSeasonShow").value,Number($("findSeasonNumber").value),Number($("findSeasonEpisodes").value)),false));
$("findReleasesSearch").addEventListener("click",()=>{
  if(!findReleaseRows.length){$("findListStatus").textContent="No new releases yet. They arrive with the daily source check.";return}
  void runFindList(findReleaseRows.map(r=>String(r.title)),false);
});
$("findListStop").addEventListener("click",()=>{findListRun++;$("findListStop").hidden=true;$("findListStatus").textContent="Stopped."});
"""
