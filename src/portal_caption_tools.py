"""Subtitles for the two players inside the room page: the film's own and loaded files, with timing.

Those players let the browser draw the words (native text tracks), so they also show in the
browser's own full screen and its own subtitle menu. A film's track is fetched when it is first
shown. UTF-8 and UTF-16 files are read in the browser; the room's computer reads the others,
with the same code that reads the files beside a film.
"""
from __future__ import annotations


CSS = """
.caption-timing{display:grid;grid-template-columns:1fr minmax(6.5rem,auto) 1fr;gap:var(--sc-space-sm);align-items:center;text-align:center;margin-top:var(--sc-space-sm)}
.caption-timing[hidden]{display:none}
"""


def html(prefix: str) -> str:
    """Timing and writing controls for a subtitle dialog whose element ids start with *prefix*."""
    return (f'<div id="{prefix}SubTiming" class="caption-timing" role="group" aria-label="Subtitle timing" hidden>'
            f'<button id="{prefix}SubEarlier" type="button" class="secondary" title="Show the words a quarter of a second sooner">Earlier</button>'
            f'<output id="{prefix}SubDelay" aria-live="polite">On time</output>'
            f'<button id="{prefix}SubLater" type="button" class="secondary" title="Show the words a quarter of a second later">Later</button></div>'
            f'<label id="{prefix}SubLetters" for="{prefix}SubEncoding" hidden>Wrong letters? '
            f'<select id="{prefix}SubEncoding"><option value="">Automatic</option></select></label>')


JS = r"""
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
function create(video,prefix,say){
  const $=name=>document.getElementById(prefix+name),entries=[],times=new WeakMap();
  const timing=$("SubTiming"),letters=$("SubLetters"),encoding=$("SubEncoding"),shown=$("SubDelay");
  let delay=0,visit=0;
  const showing=()=>Array.from(video.textTracks||[]).find(track=>track.mode==="showing"&&track.kind!=="metadata");
  const entryOf=track=>entries.find(entry=>entry.element.track===track);
  function retime(){
    for(const cue of Array.from(showing()?.cues||[])){
      if(!times.has(cue)){if(!delay)continue;times.set(cue,[cue.startTime,cue.endTime])}
      const [start,end]=times.get(cue);
      cue.startTime=Math.max(0,start+delay);cue.endTime=Math.max(0,end+delay);
    }
  }
  function sync(){
    const track=showing(),entry=entryOf(track);
    if(entry&&!entry.url&&!entry.busy)void fill(entry);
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
      if(asked===entry.encoding){put(entry,text);say("")}
    }catch(err){
      if(!entries.includes(entry))return;
      if(!entry.url)entry.element.track.mode="disabled";
      say(err.message);
    }finally{entry.busy=false}
    if(asked!==entry.encoding)void fill(entry);
  }
  // text is given when it is already known; otherwise it is fetched when the track is first shown.
  function add({label,language="",load,lettered=false,text="",own=false}){
    const element=document.createElement("track"),entry={element,load,lettered,own,url:"",encoding:"",busy:false,language};
    element.kind="subtitles";element.label=label;if(/^[a-z]{2,3}$/.test(language))element.srclang=language;
    element.addEventListener("load",sync);
    if(text)put(entry,text);
    entries.push(entry);video.append(element);
    // A browser turns on tracks in its own language by itself, but leaves alone those a page has set.
    element.track.mode="hidden";element.track.mode="disabled";
    return element.track;
  }
  // The film's own subtitles. A list that takes long comes when it comes: playing never waits for it.
  async function film(item,token){
    const mine=++visit,url=`/api/media/${item}?subtitles=`;
    async function ask(query){
      for(let turn=0;turn<400&&(mine===visit||query!=="list");turn++){
        const found=await answer(url+query,token);
        if(found.state!=="working")return found;
        if(query!=="list")say("Getting the subtitles out of the film. The first time this can take a few minutes.");
        await wait(1500);
      }
      throw Error("The subtitles took too long to get. Choose them again to try once more.");
    }
    let found;try{found=await ask("list")}catch(_){return}
    if(mine!==visit)return;
    const rows=found.tracks.filter(row=>row.text),mode=likes();
    let first=mode.off?"":found.first;
    if(!mode.off&&mode.language!==undefined){
      const same=rows.filter(row=>row.language===mode.language);
      first=(same.find(row=>row.forced===!!mode.forced)||same[0])?.id??first;
    }
    for(const row of rows){
      const track=add({label:row.label,language:row.language,lettered:row.beside,own:true,
        load:code=>ask(row.id+"&as=vtt"+(code?"&encoding="+code:"")).then(one=>one.text)});
      entryOf(track).row=row;
      if(row.id===first&&!showing())track.mode="showing";
    }
    sync();
  }
  // What the person picked in the dialog is also what the next film starts with.
  function picked(track){
    const row=entryOf(track)?.row;
    if(row)keep({off:false,language:row.language,forced:row.forced});else if(!track)keep({off:true});
  }
  function clear(){
    visit++;delay=0;
    for(const entry of entries.splice(0)){entry.element.remove();if(entry.url)URL.revokeObjectURL(entry.url)}
    sync();
  }
  const shift=by=>{delay=Math.max(-MOST,Math.min(MOST,Math.round((delay+by)*100)/100));sync()};
  $("SubEarlier").addEventListener("click",()=>shift(-STEP));
  $("SubLater").addEventListener("click",()=>shift(STEP));
  encoding.addEventListener("change",()=>{
    const entry=entryOf(showing());if(!entry)return;
    entry.encoding=encoding.value;if(!entry.busy)void fill(entry);
  });
  for(const event of ["addtrack","removetrack","change"])video.textTracks?.addEventListener(event,sync);
  return {add,film,picked,clear,sync,loaded:()=>entries.filter(entry=>!entry.own).length};
}
return {create,read};
})();
"""
