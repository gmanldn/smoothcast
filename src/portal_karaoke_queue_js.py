"""Preparing a song for karaoke from Up Next: a button in the song's own details and one quiet line (#10196).

Only the host's page has them; everyone reads "Ready for karaoke" in the song's own facts. The
page asks once when it opens or comes back into view, and goes on asking only while something is being prepared.
"""
from __future__ import annotations

_SCRIPT = r"""(()=>{
const place="/api/screens/preparation",usable=["word","partly","line"];
const steps={identify:"reading the song file",memory:"waiting until the computer has enough free memory",turn:"waiting for other listening work on this computer",
  voice:"taking the voice out of the music",melody:"following the melody",words:"listening for the words",timing:"finding when each word is sung"};
const empty={unsure:"Not ready for karaoke: the words found do not fit what is sung in this recording.",
  nothing:"Not ready for karaoke: no singing with clear words was found."};
let mine=false,view=null,timer=null,turn=0,asking=null;  // asking: the song whose download question is open
const rows=()=>[...document.querySelectorAll("#queue [data-queue-id]")].filter(li=>li._sing);
const busy=()=>Boolean(view)&&(view.state==="installing"||Object.values(view.songs).some(song=>song.state==="waiting"||song.state==="running"));
function words(id,song){
  if(song?.state==="running")return "Karaoke: "+(steps[song.step]||"working")+"… "+Math.round((song.part||0)*100)+" %";
  if(song?.state==="waiting")return view.state==="installing"?"Karaoke: downloading what is needed. This can take several minutes."
    :song.ahead?"Karaoke: waiting. Songs before this one: "+song.ahead+".":"Karaoke: starting…";
  if(song?.state==="failed")return "Not ready for karaoke: "+song.problem;
  if(song?.state==="done"&&!usable.includes(song.result?.outcome))return empty[song.result?.outcome]||empty.nothing;
  if(asking!==id||!view)return "";
  return view.error||{missing:"Karaoke needs a one-time download of about "+view.download_mb+" MB. "+view.licences+". Songs never leave this computer.",
    unavailable:"Songs cannot be prepared with this copy of SmoothCast.",installing:"Karaoke: another song already started the download."}[view.state]||"";
}
function paint(li){
  const id=li.dataset.queueId,song=view?.songs[id],active=song?.state==="waiting"||song?.state==="running";
  const press=li._sing,offer=asking===id&&view?.state==="missing";
  if(press){
    press.hidden=!mine;
    press.textContent=active?"Cancel karaoke preparation":offer?"Download and prepare":song?.state==="done"&&usable.includes(song.result?.outcome)?"Prepare for karaoke again":"Prepare for karaoke";
    press.dataset.op=active?"cancel":offer?"install_start":"start";
    press.setAttribute("aria-label",press.textContent+": "+li._singTitle);
  }
  const text=mine?words(id,song):"";
  if(text&&!li._singLine){li._singLine=document.createElement("p");li._singLine.className="queue-sing muted";li.append(li._singLine)}
  if(li._singLine){li._singLine.hidden=!text;if(li._singLine.textContent!==text)li._singLine.textContent=text}
}
function add(li,id,title){
  li._singTitle=title;
  if(!li._sing){
    const press=li._sing=document.createElement("button");press.type="button";press.className="secondary tiny";
    press.title="Time the words and the melody of this song, so that it can be sung on a screen.";
    press.addEventListener("click",()=>order(id,press.dataset.op));
    li._words.parentNode.append(press);
  }
  paint(li);
}
async function order(id,op){
  const say=text=>{asking=id;view={...view,error:text,songs:{...view?.songs}};delete view.songs[id];rows().forEach(paint)};
  try{
    if(op==="start"&&(await look())?.state!=="ready"){asking=id;rows().forEach(paint);if(view?.state!=="installing")return}
    asking=op==="install_start"?id:null;
    await post(place,{op,item:id});
  }catch(error){await look();say(error.message||"That did not work. Try again.");return}
  await look();
}
function look(){
  clearTimeout(timer);const now=++turn;
  if(!mine||!csrf||document.hidden)return Promise.resolve(view);
  view??={state:"",songs:{}};
  return fetch(place+"?queue=1",{credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf,...clientHeaders}}).then(async answer=>{
    const fresh=await answer.json();
    if(now!==turn||!answer.ok)return view;
    view=fresh;rows().forEach(paint);
    if(view.news)await tell();
    return view;
  }).catch(()=>view).finally(()=>{if(now===turn&&busy())timer=setTimeout(look,2000)});
}
async function tell(){
  const {news}=await post(place,{op:"news"});  // given to one page once, whichever asks first
  if(!news.length)return;
  const title=song=>queueState.find(row=>String(row.id)===song.id)?.title||song.title;
  window.scToast?.("info",news.length===1?"Ready for karaoke: "+title(news[0]):news.length+" songs are ready for karaoke.");
}
globalThis.scSong=add;
globalThis.scSongHost=is=>{if(is!==mine){mine=is;rows().forEach(paint);if(mine)look()}};
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&view)look()});
})();"""

HTML = ('<style>#queuePanel .queue-sing{grid-column:1/-1;margin:0;font-size:.82rem;overflow-wrap:anywhere}'
        '#queuePanel .queue-sing[hidden]{display:none}'
        # Beside the facts, not below: a row that opens much taller moves its own middle off the bar that is dragged.
        '@media(min-width:900px){#queuePanel #queue>.queue-item>.queue-row-inspect.with-tools'
        '{grid-template-columns:minmax(0,1fr) auto;align-items:center;column-gap:var(--sc-space-sm)}}</style><script type="text/javascript">' + _SCRIPT + "</script>")
