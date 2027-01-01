"""Subtitles for the two players inside the room page: the film's own and loaded files, with timing.

Those players let the browser draw the words (native text tracks), so they also show in the
browser's own full screen and its own subtitle menu. A film's track is fetched when it is first
shown. UTF-8 and UTF-16 files are read in the browser; the room's computer reads the others,
with the same code that reads the files beside a film.
"""
from __future__ import annotations


CSS = """
.caption-timing{display:grid;grid-template-columns:1fr minmax(6.5rem,auto) 1fr;gap:var(--sc-space-sm);align-items:center;text-align:center;margin-top:var(--sc-space-sm)}
.caption-timing[hidden],.caption-picture[hidden],.caption-full[hidden]{display:none}
.caption-picture{position:absolute;pointer-events:none}
.caption-full{position:absolute;top:8px;right:8px;min-height:44px;background:rgba(0,0,0,.72);color:white;border:1px solid rgba(255,255,255,.5);box-shadow:none}
"""

# Also used by the room's /screen page.
PICTURES_JS = r"""
// Subtitles drawn by the room's computer: pictures of the whole frame, fetched ten seconds of film
// at a time and laid over the video. Only the picture on show and the next few are kept unpacked.
const CaptionPictures=(function(){
"use strict";
const SPAN=10,PATIENCE=15000;
const BUSY="The room's computer is too busy to draw these subtitles, so this device writes them in plain letters.";
function create(stage,video,say,late){
  const canvas=document.createElement("canvas"),pen=canvas.getContext?.("2d"),tiny=document.createElement("canvas");
  const probe=tiny.getContext?.("2d",{willReadFrequently:true});
  canvas.className="caption-picture";canvas.hidden=true;stage.append(canvas);
  tiny.width=32;tiny.height=90;
  let ask=null,windows=new Map(),ready=new Map(),up=null,shape=0,roof=0,floor=1,rest=0,took=-1,missed=0,last=0;
  const drop=row=>{ready.get(row)?.close?.();ready.delete(row)};
  function stop(){ask=null;windows=new Map();for(const row of [...ready.keys()])drop(row);up=null;rest=0;canvas.hidden=true}
  // fetcher(seconds) answers with the pictures around that moment, or nothing when they are no longer wanted.
  function start(fetcher){stop();took=-1;missed=last=0;ask=fetcher}
  async function load(n){
    if(windows.has(n)||performance.now()<rest)return;
    const mine=windows,began=performance.now();mine.set(n,null);
    try{const found=await ask(n*SPAN);if(mine===windows&&found){mine.set(n,found);took=took<0?0:Math.min(SPAN,(performance.now()-began)/1000);say("")}}
    catch(err){if(mine===windows){mine.delete(n);rest=performance.now()+4000;say(err.message)}}
  }
  function unpack(row){
    if(ready.has(row))return;
    ready.set(row,null);
    const bytes=Uint8Array.from(atob(row[2]),letter=>letter.charCodeAt(0));
    createImageBitmap(new Blob([bytes],{type:"image/png"})).then(image=>{if(ready.has(row))ready.set(row,image);else image.close()},()=>{});
  }
  // Where the words are, as parts of the height: what lies at the bottom can move out of the way of controls.
  function measure(image){
    probe.clearRect(0,0,32,90);probe.drawImage(image,0,0,32,90);
    const dots=probe.getImageData(0,0,32,90).data,seen=[];
    for(let i=3;i<dots.length;i+=4)if(dots[i]>8)seen.push(Math.floor(i/128));
    roof=seen.length?seen[0]/90:0;floor=seen.length?(seen.at(-1)+1)/90:0;
  }
  function draw(t,limit){
    if(!ask)return;
    const n=Math.max(0,Math.floor(t/SPAN));
    // A busy computer may draw no faster than the film plays: ask for what will still be ahead when it comes.
    // The first piece does not count, because the words may have had to be taken out of the film for it.
    const next=video.paused?n:Math.floor((t+Math.max(0,took))/SPAN);
    if(next===n)void load(n);if(next>n||windows.get(n))void load(Math.max(n+1,next));
    for(const key of [...windows.keys()])if(key<n-1||key>n+2)windows.delete(key);
    // Too slow for this film: after a while without any, whoever asked is told, and may show the words plainly.
    const now=performance.now(),gone=last?Math.min(1000,now-last):0;last=now;
    if(windows.get(n))missed=0;else if(took>=0&&!video.paused&&(missed+=gone)>PATIENCE){missed=0;late();if(!ask)return}
    const soon=[n,n+1].flatMap(key=>(windows.get(key)?.pictures||[]).filter(row=>row[1]>t&&row[0]<t+1)).slice(0,10);
    soon.forEach(unpack);
    for(const row of [...ready.keys()])if(!soon.includes(row)&&row!==up)drop(row);
    const row=soon[0]&&soon[0][0]<=t?soon[0]:null;
    if(!row){canvas.hidden=true;up=null;return}
    const image=ready.get(row);
    if(row!==up&&image){
      if(canvas.width!==image.width||canvas.height!==image.height){canvas.width=image.width;canvas.height=image.height}
      else pen.clearRect(0,0,canvas.width,canvas.height);
      pen.drawImage(image,0,0);measure(image);up=row;shape=windows.get(n)?.shape||shape;
    }
    canvas.hidden=!up||up!==row&&up[1]<t-.3;
    if(!canvas.hidden)place(limit);
  }
  // As wide as the film's picture and level with its middle, which is right for films without black bars
  // too: discs draw for the whole screen. Never outside the player.
  function place(limit){
    const outer=stage.getBoundingClientRect(),box=video.getBoundingClientRect(),film=video.videoWidth/video.videoHeight||16/9;
    const seen=Math.min(box.width,box.height*film),wide=Math.min(seen,box.height*shape),high=wide/shape;
    const middle=box.top-outer.top+box.height/2,first=box.top-outer.top;
    let top=Math.max(first,Math.min(first+box.height-high,middle-high/2));
    const over=top+floor*high-(limit??first+box.height);
    if(over>0)top-=Math.min(over,top+roof*high);
    const css=canvas.style;
    css.width=wide+"px";css.height=high+"px";css.left=box.left-outer.left+(box.width-wide)/2+"px";css.top=top+"px";
  }
  return {start,stop,draw,able:!!pen&&typeof createImageBitmap==="function"};
}
return {create,BUSY};
})();
"""


def html(prefix: str, *, drawn: bool = False) -> str:
    """Timing and writing controls for a subtitle dialog whose element ids start with *prefix*.

    *drawn* where the room can also draw the subtitles, which it cannot for a file that stays on the device.
    """
    drawer = (f'<label id="{prefix}SubDrawn" for="{prefix}SubDrawer" hidden>Letters drawn by '
              f'<select id="{prefix}SubDrawer" title="The room\'s computer keeps the places, colours and fonts a film asks for, and has letters this device may lack">'
              '<option value="here">This device</option><option value="room">The room\'s computer</option></select></label>'
              f'<p id="{prefix}SubNote" class="field-hint" hidden></p>') if drawn else ""
    return (f'<div id="{prefix}SubTiming" class="caption-timing" role="group" aria-label="Subtitle timing" hidden>'
            f'<button id="{prefix}SubEarlier" type="button" class="secondary" title="Show the words a quarter of a second sooner">Earlier</button>'
            f'<output id="{prefix}SubDelay" aria-live="polite">On time</output>'
            f'<button id="{prefix}SubLater" type="button" class="secondary" title="Show the words a quarter of a second later">Later</button></div>'
            f'<label id="{prefix}SubLetters" for="{prefix}SubEncoding" hidden>Wrong letters? '
            f'<select id="{prefix}SubEncoding"><option value="">Automatic</option></select></label>' + drawer)


JS = PICTURES_JS + r"""
const CaptionTools=(function(){
"use strict";
const STEP=.25,MOST=60,LIKES="sc_captions";
let writings=null;   // the names of the old writings, once the room has been asked about any subtitles
const wait=ms=>new Promise(done=>setTimeout(done,ms));
function likes(){try{return JSON.parse(localStorage.getItem(LIKES))||{}}catch(_){return {}}}
function keep(change){try{localStorage.setItem(LIKES,JSON.stringify({...likes(),...change}))}catch(_){}}
async function answer(url,token,options={}){
  const reply=await fetch(url,{credentials:"same-origin",cache:"no-store",...options,headers:{"X-CSRF-Token":token||"",...options.headers}});
  const data=await reply.json().catch(()=>null);
  if(!reply.ok||!data?.ok)throw Error(data?.error||"The room could not read the subtitles. Try again.");
  if(data.encodings)writings=data.encodings;
  return data;
}
function base64(bytes){
  let text="";
  for(let at=0;at<bytes.length;at+=32768)text+=String.fromCharCode(...bytes.subarray(at,at+32768));
  return btoa(text);
}
// A track's words as WebVTT, from a file on this device.
async function read(file,token,encoding=""){
  const kind=(/\.([a-z]+)$/i.exec(file.name)||["",""])[1].toLowerCase(),bytes=new Uint8Array(await file.arrayBuffer());
  if(!encoding&&["srt","vtt"].includes(kind)){
    const text=OpenLocalHelpers.unicode(bytes),here=text===null?null:OpenLocalHelpers.toVtt(text);
    if(here)return here;
  }
  const body=JSON.stringify({kind,encoding,data:base64(bytes)});
  return (await answer("/api/subtitles/text",token,{method:"POST",headers:{"Content-Type":"application/json"},body})).text;
}
// stage holds the video and the drawn pictures; without one only the browser's own tracks are used.
function create(video,prefix,say,stage=null){
  const $=name=>document.getElementById(prefix+name),entries=[],times=new WeakMap();
  const timing=$("SubTiming"),letters=$("SubLetters"),encoding=$("SubEncoding"),shown=$("SubDelay");
  const drawnBox=$("SubDrawn"),drawer=$("SubDrawer"),note=$("SubNote"),pictures=stage&&CaptionPictures.create(stage,video,text=>say(text||aside),()=>{if(entryOf(showing())?.row.kind!=="picture"){plain=true;sync();say(CaptionPictures.BUSY)}}),full=document.createElement("button");
  let delay=0,visit=0,drawing=null,ticking=0,plain=false;      // plain: the room was too slow to draw for this film
  if(pictures){
    full.type="button";full.className="caption-full";full.textContent="Full screen";full.hidden=true;
    full.addEventListener("click",()=>{if(document.fullscreenElement===stage)void document.exitFullscreen();else void stage.requestFullscreen?.().catch(()=>{})});
    stage.append(full);
  }
  const showing=()=>Array.from(video.textTracks||[]).find(track=>track.mode==="showing"&&track.kind!=="metadata");
  const entryOf=track=>entries.find(entry=>entry.element.track===track);
  function retime(){
    for(const cue of Array.from(showing()?.cues||[])){
      if(!times.has(cue)){if(!delay)continue;times.set(cue,[cue.startTime,cue.endTime])}
      const [start,end]=times.get(cue);
      cue.startTime=Math.max(0,start+delay);cue.endTime=Math.max(0,end+delay);
    }
  }
  // Pictures always, styled text unless asked otherwise, plain text only when asked.
  function byRoom(entry){
    const kind=entry?.row?.kind;
    return !!pictures?.able&&!!kind&&(kind==="picture"||!plain&&(likes()["draw_"+kind]||(kind==="styled"?"room":"here"))==="room");
  }
  function draw(){
    const entry=entryOf(showing()),want=entry&&byRoom(entry)&&video.readyState?entry:null,key=want?want.row.id+" "+want.encoding:"";
    if(key!==(drawing||"")){
      drawing=key;video.controlsList?.toggle("nofullscreen",!!want);full.hidden=!want||!stage.requestFullscreen;
      if(want){for(const cue of Array.from(want.element.track.cues||[]))want.element.track.removeCue(cue);want.url="";pictures.start(at=>want.pictures(at,want.encoding))}
      else pictures.stop();
    }
    const box=video.offsetTop+video.offsetHeight;
    if(want)pictures.draw(video.currentTime-delay,video.paused?box-72:box);
    else if(!byRoom(entry)){clearInterval(ticking);ticking=0}     // a film that is being opened again comes back
  }
  function sync(){
    const track=showing(),entry=entryOf(track),drawn=byRoom(entry);
    if(pictures&&(drawn||drawing)&&!ticking)ticking=setInterval(draw,40);
    if(entry&&!drawn&&!entry.url&&!entry.busy)void (entry.live?follow:fill)(entry);
    if(pictures){
      drawnBox.hidden=!pictures.able||!["text","styled"].includes(entry?.row?.kind);drawer.value=drawn?"room":"here";
      for(const look of ["SubPosition","SubSize","SubBackground"]){const row=$(look)?.closest?.("label");if(row)row.hidden=drawn}
      note.hidden=!drawn;
      if(drawn)note.textContent=stage.requestFullscreen?"For full screen, use the button on the picture. The browser's own full screen leaves these subtitles out.":
        "This device's own full screen leaves these subtitles out. Turn the device sideways for a larger picture.";
    }
    timing.hidden=!track;letters.hidden=!entry?.lettered||!writings;
    if(writings&&encoding.options.length===1)encoding.append(...Object.entries(writings).map(([code,name])=>new Option(name,code)));
    encoding.value=entry?.encoding||"";
    shown.textContent=delay?`${Math.abs(delay).toFixed(2)} s ${delay<0?"earlier":"later"}`:"On time";
    retime();
  }
  function put(entry,text){
    if(entry.url)URL.revokeObjectURL(entry.url);
    entry.url=URL.createObjectURL(new Blob([text],{type:"text/vtt"}));entry.element.src=entry.url;
  }
  async function fill(entry){
    const asked=entry.encoding;entry.busy=true;
    try{
      const text=await entry.load(asked);
      if(!entries.includes(entry))return;
      if(asked===entry.encoding&&!byRoom(entry)){put(entry,text);say(plain&&entry.row?.kind==="styled"?CaptionPictures.BUSY:aside)}
    }catch(err){
      if(!entries.includes(entry))return;
      if(!entry.url)entry.element.track.mode="disabled";
      say(err.message);
    }finally{entry.busy=false}
    if(asked!==entry.encoding)void fill(entry);
  }
  // Words heard by speech recognition: more keep coming while the film is still being listened to.
  async function follow(entry){
    const wanted=()=>entries.includes(entry)&&entryOf(showing())===entry,track=entry.element.track;
    entry.busy=true;
    try{
      while(wanted()){
        const found=await entry.live(entry.known||"");
        if(!wanted())break;
        if(found.cues){
          entry.known=found.revision;
          for(const cue of Array.from(track.cues||[]))track.removeCue(cue);
          for(const [start,end,words] of found.cues)track.addCue(new VTTCue(start,end,words.replace(/&/g,"&amp;").replace(/</g,"&lt;")));
          retime();
        }
        say(found.growing?"SmoothCast is still listening to this film. More words come as it goes on.":aside);
        if(!found.growing){entry.url="made";break}
        await wait(3000);
      }
    }catch(err){if(wanted()){track.mode="disabled";say(err.message)}}
    finally{entry.busy=false}
  }
  // text is given when it is already known; otherwise it is fetched when the track is first shown.
  function add({label,language="",load,lettered=false,text="",own=false,row=null,pictures:drawn=null,live=null}){
    const element=document.createElement("track"),entry={element,load,lettered,own,url:"",encoding:"",busy:false,language,row,pictures:drawn,live};
    element.kind="subtitles";element.label=label;if(/^[a-z]{2,3}$/.test(language))element.srclang=language;
    element.addEventListener("load",sync);
    if(text)put(entry,text);
    entries.push(entry);video.append(element);
    // A browser turns on tracks in its own language by itself, but leaves alone those a page has set.
    element.track.mode="hidden";element.track.mode="disabled";
    return element.track;
  }
  // The film's own subtitles. A list that takes long comes when it comes: playing never waits for it.
  let aside="";        // what the film also has and the room cannot read
  async function film(item,token,sound=()=>0){
    const mine=++visit,url=`/api/media/${item}?subtitles=`;
    async function ask(query){
      for(let turn=0;turn<400&&mine===visit;turn++){
        const found=await answer(url+query,token);
        if(found.state!=="working")return found;
        if(query!=="list")say("Getting the subtitles out of the film. The first time this can take a few minutes.");
        await wait(1500);
      }
      if(mine!==visit)return {};
      throw Error("The subtitles took too long to get. Choose them again to try once more.");
    }
    let found;try{found=await ask("list&sound="+sound())}catch(_){return}
    if(mine!==visit)return;
    aside=found.unread||"";say(aside);
    const rows=found.tracks.filter(row=>row.kind==="picture"?pictures?.able:row.kind),mode=likes();
    let first=mode.off?"":found.first;
    if(!mode.off&&mode.language!==undefined){
      const same=rows.filter(row=>row.language===mode.language&&row.id!=="made");
      first=(same.find(row=>row.forced===!!mode.forced)||same[0])?.id??first;
    }
    // A transcript can be started while the film plays; then it joins the list.
    const made=row=>add({label:row.label,language:row.language,own:true,row,live:known=>answer(url+"made&sound="+sound()+"&known="+known,token)});
    void (async()=>{
      for(let row=rows.find(one=>one.id==="made");mine===visit;){
        if(row){made(row);sync();return}
        await wait(15000);
        if(mine===visit&&!document.hidden)row=(await answer(url+"list&sound="+sound(),token).catch(()=>({}))).tracks?.find(one=>one.id==="made");
      }
    })();
    for(const row of rows.filter(one=>one.id!=="made")){
      const track=add({label:row.label,language:row.language,lettered:row.beside,own:true,
        load:code=>ask(row.id+"&as=vtt"+(code?"&encoding="+code:"")).then(one=>one.text),row,
        pictures:(at,code)=>ask(row.id+"&as=pictures&at="+at+(code?"&encoding="+code:""))});
      if(row.id===first&&!showing())track.mode="showing";
    }
    sync();
  }
  // What the person picked in the dialog is also what the next film starts with.
  function picked(track){
    const row=entryOf(track)?.row;
    if(row?.id==="made")keep({off:false});
    else if(row)keep({off:false,language:row.language,forced:row.forced});else if(!track)keep({off:true});
  }
  function clear(){
    visit++;delay=0;aside="";plain=false;
    for(const entry of entries.splice(0)){entry.element.remove();if(entry.url)URL.revokeObjectURL(entry.url)}
    sync();
  }
  const shift=by=>{delay=Math.max(-MOST,Math.min(MOST,Math.round((delay+by)*100)/100));sync()};
  $("SubEarlier").addEventListener("click",()=>shift(-STEP));
  $("SubLater").addEventListener("click",()=>shift(STEP));
  encoding.addEventListener("change",()=>{
    const entry=entryOf(showing());if(!entry)return;
    entry.encoding=encoding.value;if(byRoom(entry))entry.url="";else if(!entry.busy)void fill(entry);
  });
  drawer?.addEventListener("change",()=>{const kind=entryOf(showing())?.row?.kind;if(kind){plain=false;keep({["draw_"+kind]:drawer.value});sync()}});
  for(const event of ["addtrack","removetrack","change"])video.textTracks?.addEventListener(event,sync);
  return {add,film,picked,clear,sync,fullscreen:()=>drawing?stage:video,loaded:()=>entries.filter(entry=>!entry.own).length};
}
return {create,read};
})();
"""
