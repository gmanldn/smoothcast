"""Subtitles on the ``/screen`` page: a button, a small panel and the words over the picture.

Added after the page's own script, whose ``$``, ``video``, ``current``, ``csrf``, ``position``,
``requestJSON``, ``store`` and ``wake`` it reads, so the page needs only the one line that adds ``PART``. The words are drawn by the page, not by the browser's own
caption renderer, because they must keep clear of the lyrics and of the controls.
"""
from __future__ import annotations

import portal_caption_tools

PART = r"""
<style>
__PICTURE_CSS__#captionView{position:absolute;left:5%;right:5%;bottom:6%;display:grid;justify-items:center;gap:.2em;pointer-events:none;text-align:center;font-size:clamp(1.05rem,3.4vw,2.7rem);font-weight:650;line-height:1.3;color:var(--media-text)}
#captionView[data-size=small]{font-size:clamp(.85rem,2.5vw,1.9rem)}
#captionView[data-size=large]{font-size:clamp(1.4rem,4.8vw,4rem)}
#captionView p{margin:0;max-width:100%;color:inherit;line-height:inherit;overflow-wrap:anywhere;white-space:pre-line;background:rgba(0,0,0,.72);border-radius:.2em;padding:.05em .45em;text-shadow:0 0 .12em rgb(0,0,0),0 0 .12em rgb(0,0,0)}
#captionView[data-background=none] p{background:none;text-shadow:0 0 .1em rgb(0,0,0),0 0 .16em rgb(0,0,0),.05em .05em .1em rgb(0,0,0)}
#captionPanel{position:absolute;z-index:41;right:max(14px,env(safe-area-inset-right));bottom:max(14px,env(safe-area-inset-bottom));width:min(23rem,calc(100% - 28px));max-height:calc(100% - 28px);overflow:auto;background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:var(--sc-radius-lg);padding:var(--sc-space-lg)}
#captionPanel h2{margin:0;font-size:1.1rem}
#captionPanel label{margin:var(--sc-space-sm) 0 4px}
#captionPanel select{width:100%;min-height:44px;font:inherit;color:var(--text);background:var(--input);border:1px solid var(--border);border-radius:var(--sc-radius-md);padding:0 10px}
#captionPanel select:focus-visible{outline:3px solid var(--focus);outline-offset:3px}
#captionPanel .pair{display:grid;grid-template-columns:1fr 1fr;gap:0 var(--sc-space-md)}
#captionPanel .delay{display:grid;grid-template-columns:auto 1fr auto;gap:var(--sc-space-sm);align-items:center;text-align:center}
#captionPanel .foot{display:flex;justify-content:flex-end;margin-top:var(--sc-space-md)}
#captionStatus{min-height:1.4em;margin:var(--sc-space-sm) 0 0}
@media(max-height:480px){#captionPanel .pair{grid-template-columns:repeat(3,1fr)}}
</style>
<div id="captionView"></div>
<section id="captionPanel" aria-labelledby="captionHeading" hidden><h2 id="captionHeading">Subtitles</h2>
<label for="captionTrack">Show</label><select id="captionTrack"><option value="">Off</option></select>
<div id="captionMore"><label id="captionDelayName">Timing</label>
<div class="delay" role="group" aria-labelledby="captionDelayName"><button class="ghost" id="captionEarlier" type="button" title="Show the words a quarter of a second sooner">Earlier</button><output id="captionDelay" aria-live="polite">On time</output><button class="ghost" id="captionLater" type="button" title="Show the words a quarter of a second later">Later</button></div>
<div class="pair"><div id="captionDrawn"><label for="captionDrawer">Letters drawn by</label><select id="captionDrawer" title="The room's computer keeps the places, colours and fonts a film asks for, and has letters this screen may lack"><option value="here">This screen</option><option value="room">The room's computer</option></select></div>
<div data-look><label for="captionSize">Size</label><select id="captionSize"><option value="small">Small</option><option value="normal">Normal</option><option value="large">Large</option></select></div>
<div data-look><label for="captionPlace">Place</label><select id="captionPlace"><option value="film">As in the film</option><option value="bottom">Bottom</option><option value="top">Top</option></select></div>
<div data-look><label for="captionBackground">Behind the words</label><select id="captionBackground"><option value="box">Dark box</option><option value="none">Outline only</option></select></div>
<div id="captionLetters"><label for="captionEncoding">Wrong letters?</label><select id="captionEncoding"><option value="">Automatic</option></select></div></div></div>
<p id="captionStatus" role="status" aria-live="polite"></p>
<div class="foot"><button class="ghost" id="captionDone" type="button">Done</button></div></section>
<script>
__PICTURES_JS__
// Rows are [start, end, words, 1 at the top], in order of start. A long line may still be up
// when later ones have come and gone, so everything that could be is looked at.
function captionsAt(rows,longest,t){
  let lo=0,hi=rows.length;
  while(lo<hi){const mid=(lo+hi)>>>1;if(rows[mid][0]<=t)lo=mid+1;else hi=mid}
  const found=[];
  for(let i=lo-1;i>=0&&rows[i][0]>t-longest;i--)if(rows[i][1]>t)found.unshift(rows[i]);
  return found;
}
// Only <i>, <b> and <u> mean anything; everything else is text, never HTML.
function captionLine(words){
  const line=document.createElement("p"),open=[line];line.dir="auto";
  for(const part of words.split(/(<\/?[ibu]>)/)){
    const tag=/^<(\/?)([ibu])>$/.exec(part);
    if(!tag){if(part)open.at(-1).append(part)}
    else if(!tag[1]){const next=document.createElement(tag[2]);open.at(-1).append(next);open.push(next)}
    else if(open.length>1)open.pop();
  }
  return line;
}
(function(){
  const tools=$("tools"),player=$("player");
  const button=document.createElement("button"),view=$("captionView"),panel=$("captionPanel");
  button.className="ghost";button.id="captionOpen";button.type="button";button.textContent="Subtitles…";button.hidden=true;
  button.setAttribute("aria-expanded","false");button.setAttribute("aria-controls","captionPanel");
  tools.prepend(button);player.append(view,panel);
  const track=$("captionTrack"),more=$("captionMore"),status=$("captionStatus"),encoding=$("captionEncoding"),letters=$("captionLetters");
  const looks={size:$("captionSize"),place:$("captionPlace"),background:$("captionBackground")};
  const drawnBox=$("captionDrawn"),drawer=$("captionDrawer"),pictures=CaptionPictures.create(player,video,text=>say(text||aside),()=>{
    if(tracks.find(row=>row.id===chosen)?.kind!=="picture"){plain=true;aside=[CaptionPictures.BUSY,aside].filter(Boolean).join(" ");void choose(chosen)}});
  view.before(player.querySelector(".caption-picture"));
  const STEP=.25,MOST=60;
  let film=null,tracks=[],chosen="",drawn=false,plain=false,rows=[],longest=0,delay=0,ticket=0,shown="",letterSet="";
  // What this device's people like: kept for the next film. "off" is as much a choice as a language.
  let likes={};try{likes=JSON.parse(store.get("sc_captions"))||{}}catch(_){}
  const keep=change=>{likes={...likes,...change};store.set("sc_captions",JSON.stringify(likes))};
  const say=text=>{if(status.textContent!==text)status.textContent=text};
  for(const [name,select] of Object.entries(looks)){
    if([...select.options].some(option=>option.value===likes[name]))select.value=likes[name];
    else select.value={size:"normal",place:"film",background:"box"}[name];
    select.addEventListener("change",()=>{keep({[name]:select.value});shown="";draw()});
  }
  const itemOf=()=>current&&current.route?.kind!=="audio"&&/^\/api\/media\/([\w-]{1,64})/.exec(current.url||"")?.[1]||null;
  // 202 means the words are still being taken out of the film, which can take minutes from a slow disk.
  async function ask(item,query,mine){
    for(let turn=0;turn<400;turn++){
      const answer=await requestJSON(`/api/media/${item}?subtitles=${query}`,{credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf}},20000);
      if(mine!==ticket)return null;
      if(answer.state!=="working")return answer;
      say("Getting the subtitles out of the film. The first time this can take a few minutes.");
      await new Promise(done=>setTimeout(done,1500));
      if(mine!==ticket)return null;
    }
    throw Error("The subtitles took too long to get. Choose them again to try once more.");
  }
  // Pictures always, styled text unless asked otherwise, plain text only when asked.
  const byRoom=row=>!!row&&pictures.able&&(row.kind==="picture"||!plain&&(likes["draw_"+row.kind]||(row.kind==="styled"?"room":"here"))==="room");
  let aside="";        // what the film also has and the room cannot read
  function forget(){ticket++;aside="";plain=false;pictures.stop();drawn=false;tracks=[];chosen="";rows=[];longest=0;delay=0;letterSet="";encoding.value="";panel.hidden=true;
    // Nothing of the last film may be picked while this one's list is on its way.
    track.replaceChildren(new Option("Off",""));track.disabled=true;sync()}
  async function begin(item){
    const mine=++ticket;say("Looking for subtitles…");
    try{
      const answer=await ask(item,"list",mine);if(!answer)return;
      tracks=answer.tracks.filter(row=>row.kind==="picture"?pictures.able:row.kind);
      track.disabled=false;
      track.replaceChildren(new Option("Off",""),...tracks.map(row=>new Option(row.label,row.id)));
      if(encoding.options.length===1)encoding.append(...Object.entries(answer.encodings).map(([code,name])=>new Option(name,code)));
      aside=answer.unread||"";
      say(aside||(tracks.length?"":answer.tracks.length?"This screen cannot show the kind of subtitles this film has.":"This film has no subtitles."));
      let first=answer.first;
      if(likes.off)first="";
      else if(likes.language!==undefined){
        const same=tracks.filter(row=>row.language===likes.language&&row.id!=="made");
        first=(same.find(row=>row.forced===!!likes.forced)||same[0])?.id??first;
      }
      if(first)await choose(first);else sync();
    }catch(err){if(mine===ticket){say(err.message);sync()}}
  }
  async function choose(id){
    const mine=++ticket,code=letterSet?"&encoding="+letterSet:"";
    chosen=id;rows=[];pictures.stop();drawn=byRoom(tracks.find(row=>row.id===id));sync();draw();
    if(!id){say(aside);return}
    if(drawn){say(aside);pictures.start(at=>ask(film,id+"&as=pictures&at="+at+code,mine));return}
    try{
      if(id==="made"){await follow(mine);return}
      const answer=await ask(film,id+code,mine);if(!answer)return;
      rows=answer.cues;longest=rows.reduce((most,row)=>Math.max(most,row[1]-row[0]),0);say(aside);draw();
    }catch(err){if(mine===ticket){say(err.message);chosen="";sync()}}
  }
  // Words heard by speech recognition: more keep coming while the film is still being listened to.
  async function follow(mine){
    for(let known="";;await new Promise(done=>setTimeout(done,3000))){
      if(mine!==ticket)return;
      const answer=await ask(film,"made&known="+known,mine);if(!answer)return;
      if(answer.cues){rows=answer.cues;longest=rows.reduce((most,row)=>Math.max(most,row[1]-row[0]),0);known=answer.revision}
      say(answer.growing?"SmoothCast is still listening to this film. More words come as it goes on.":aside);draw();
      if(!answer.growing)return;
    }
  }
  // A transcript can be started while the film plays; then it joins the list.
  async function lookAgain(){
    if(!film||track.disabled||document.hidden||tracks.some(row=>row.id==="made"))return;
    const item=film,answer=await requestJSON(`/api/media/${item}?subtitles=list`,{credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf}},20000).catch(()=>null);
    const row=answer?.tracks?.find(one=>one.id==="made");
    if(row&&item===film&&!track.disabled&&!tracks.some(one=>one.id==="made")){tracks.push(row);track.append(new Option(row.label,row.id))}
  }
  function sync(){
    button.hidden=!film;
    track.value=chosen;more.hidden=!chosen;
    const row=tracks.find(one=>one.id===chosen);
    letters.hidden=!row?.beside||row.kind==="picture";
    drawnBox.hidden=!pictures.able||!["text","styled"].includes(row?.kind);drawer.value=drawn?"room":"here";
    for(const look of panel.querySelectorAll("[data-look]"))look.hidden=drawn;
    $("captionDelay").textContent=delay?`${Math.abs(delay).toFixed(2)} s ${delay<0?"earlier":"later"}`:"On time";
    button.setAttribute("aria-expanded",String(!panel.hidden));
  }
  function draw(){
    const item=itemOf();
    if(item!==film){film=item;forget();if(film)void begin(film);return}
    if(drawn&&!video.error)pictures.draw(position()-delay,lowest());
    const now=film&&chosen&&!video.error?captionsAt(rows,longest,position()-delay):[];
    const key=now.map(row=>row[2]).join("\n\n");
    if(key!==shown){
      shown=key;view.replaceChildren(...now.map(row=>captionLine(row[2])));
      view.dataset.size=looks.size.value;view.dataset.background=looks.background.value;
    }
    if(now.length)settle(looks.place.value==="top"||looks.place.value==="film"&&now.every(row=>row[3]));
  }
  // The lowest line drawn words may reach: above the controls while they show, and above sung lyrics.
  function lowest(){
    const lyrics=$("karaokeView"),hudBox=$("hud");
    return Math.min(player.clientHeight,hudBox.classList.contains("hide")?1e6:hudBox.getBoundingClientRect().top-6,
      lyrics.hidden?1e6:lyrics.getBoundingClientRect().top-6);
  }
  // Keep clear of whatever else is on the picture: the controls while they show, and sung lyrics always.
  function settle(top){
    const high=player.clientHeight,edge=Math.round(high*.05),lyrics=$("karaokeView"),hudBox=$("hud"),room=view.offsetHeight;
    let floor=high-edge,roof=edge;
    if(!hudBox.classList.contains("hide"))floor=Math.min(floor,hudBox.getBoundingClientRect().top-10);
    if(!tools.classList.contains("hide"))roof=Math.max(roof,tools.getBoundingClientRect().bottom+10);
    const sung=lyrics.hidden?null:lyrics.getBoundingClientRect();
    // On an upright phone the picture is a band in the middle: the words belong just under it.
    const picture=video.videoWidth?Math.min(high,player.clientWidth*video.videoHeight/video.videoWidth):high,under=(high+picture)/2+8;
    if(!sung&&under+room<floor)floor=under+room;
    // The controls of a phone can reach down to the lyrics; then the words go below them.
    if(sung&&!(sung.top-10-room<roof&&sung.bottom+10+room<=floor))floor=Math.min(floor,sung.top-10);
    const at=top?Math.max(0,Math.min(roof,floor-room)):Math.max(0,floor-room);
    view.style.bottom="auto";view.style.top=at+"px";
  }
  button.addEventListener("click",event=>{event.stopPropagation();panel.hidden=!panel.hidden;sync();if(!panel.hidden)track.focus()});
  const close=()=>{panel.hidden=true;sync();wake();button.focus()};
  $("captionDone").addEventListener("click",close);
  panel.addEventListener("click",event=>event.stopPropagation());
  panel.addEventListener("keydown",event=>{if(event.key==="Escape"){event.preventDefault();event.stopPropagation();close()}});
  track.addEventListener("change",()=>{
    const row=tracks.find(one=>one.id===track.value);
    keep(row?.id==="made"?{off:false}:row?{off:false,language:row.language,forced:row.forced}:{off:true});
    letterSet="";encoding.value="";delay=0;void choose(track.value);
  });
  drawer.addEventListener("change",()=>{const row=tracks.find(one=>one.id===chosen);plain=false;aside=aside.replace(CaptionPictures.BUSY,"").trim();keep({["draw_"+row.kind]:drawer.value});void choose(chosen)});
  encoding.addEventListener("change",()=>{letterSet=encoding.value;void choose(chosen)});
  const shift=by=>{delay=Math.max(-MOST,Math.min(MOST,Math.round((delay+by)*100)/100));sync();draw()};
  $("captionEarlier").addEventListener("click",()=>shift(-STEP));
  $("captionLater").addEventListener("click",()=>shift(STEP));
  setInterval(draw,100);
  setInterval(()=>void lookAgain(),15000);
  setInterval(()=>{if(drawn&&!video.paused)draw()},40);
})();
</script>
""".replace("__PICTURE_CSS__", portal_caption_tools.CSS).replace("__PICTURES_JS__", portal_caption_tools.PICTURES_JS)
