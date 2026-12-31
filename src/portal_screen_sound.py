"""The song's sound on ``/screen`` when the film's own will not do: in another key, with the recorded
singer quieter, or exact after a jump.

The page decodes the whole song once and wraps it as a WAV whose header names a higher or lower sample
rate. Played at the opposite speed, with the browser keeping the pitch, it has the old length and the new
key; nothing here touches a sample. The film stays the picture and the one clock, muted, and this sound
follows it. Until it is ready, and whenever it cannot be made, the film's own sound plays on.

A jump in an MP3 of variable bitrate lands by a rough table: measured, up to 0.77 s away from what the
clock says, so lyrics and score were off until the song began again. This sound jumps to the sample.

A song that was prepared also has its music without the voice (``/music``). Mixed into the song it makes the
singer quieter, never quite silent. Both recordings are fitted to each other by comparing them, because
browsers leave a different piece of silence at the start of an MP3 than of an MP4.
"""
from __future__ import annotations

import json

import screen_karaoke

SCRIPT = r"""<script>
// #9594: key, and lyrics that stay in time after a jump in an MP3.
(()=>{
  const RATE=48000,LONGEST=900,LARGEST=150e6,PIECE=1<<17;
  const NOTES=/*KEY_NOTES*/;
  let song=null,source="",key=0,why="",jumped=false;      // why: one of NOTES
  let voice=100,music=false,misfit=false;                 // how much of the recorded singer is left, in percent
  // The decoded song, its music without the voice, and the mix of both: kept by the browser as Blobs outside this page's own memory.
  let body=null,tune=null,mixed=null,making=null;
  let own=null,next=null;         // what sounds instead of the film, and what is about to
  let lead=.04;                   // how long a started sound takes to come, learned
  const changed=()=>{globalThis.scSongKey=own?own.key:0;document.dispatchEvent(new Event("sc-sound"));globalThis.scSongShow?.()};
  const able="preservesPitch" in video&&typeof OfflineAudioContext==="function";
  const mp3=()=>current?.route?.mime==="audio/mpeg";
  const words=()=>(globalThis.scSinging?.().lines.length||0)>0;
  const drifts=()=>mp3()&&jumped&&words()&&!transcoded;
  function reason(){
    if(!able)return "browser";
    if(transcoded)return "converted";
    if(video.duration>LONGEST)return "long";
    return why;
  }
  function discard(one){if(!one)return;one.pause();one.removeAttribute("src");one.load();URL.revokeObjectURL(one.url)}
  function drop(){
    making?.abort();making=null;discard(own);discard(next);
    const had=own;own=next=body=tune=mixed=null;if(had){video.muted=had.muted;changed()}
  }
  function header(rate,bytes){
    const h=new DataView(new ArrayBuffer(44)),word=(at,text)=>[...text].forEach((c,i)=>h.setUint8(at+i,c.charCodeAt(0)));
    word(0,"RIFF");h.setUint32(4,36+bytes,true);word(8,"WAVEfmt ");h.setUint32(16,16,true);h.setUint16(20,1,true);h.setUint16(22,2,true);
    h.setUint32(24,rate,true);h.setUint32(28,4*rate,true);h.setUint16(32,4,true);h.setUint16(34,16,true);word(36,"data");h.setUint32(40,bytes,true);return h;
  }
  const breathe=()=>new Promise(go=>setTimeout(go));          // the picture and the lyrics go on meanwhile
  async function decode(address,signal){
    const answer=await fetch(address,{credentials:"same-origin",signal});
    if(!answer.ok)throw Error("unread");
    if(!(Number(answer.headers.get("Content-Length"))<=LARGEST))throw Error("large");
    const heard=await new OfflineAudioContext(2,1,RATE).decodeAudioData(await answer.arrayBuffer()).catch(error=>{throw error instanceof RangeError?error:Error("sound")});
    if(heard.duration>LONGEST+5)throw Error("long");
    const left=heard.getChannelData(0),right=heard.getChannelData(Math.min(1,heard.numberOfChannels-1)),parts=[];
    for(let at=0;at<heard.length;at+=PIECE){
      const n=Math.min(PIECE,heard.length-at),out=new Int16Array(2*n);
      for(let i=0;i<n;i++){out[2*i]=32767*Math.max(-1,Math.min(1,left[at+i]));out[2*i+1]=32767*Math.max(-1,Math.min(1,right[at+i]))}
      parts.push(out);await breathe();
      signal.throwIfAborted();
    }
    return new Blob(parts);
  }
  const samples=async(blob,from,count)=>new Int16Array(await blob.slice(4*from,4*(from+count)).arrayBuffer());
  // How many samples later the music is in its own recording than in the song, or null when they do not belong together.
  async function fit(whole,part){
    const NEAR=2400,LONG=48000;let best={like:0,lag:0};
    for(const share of [.2,.4,.6,.8]){
      const from=Math.floor(whole.size/4*share);if(from<NEAR||from+LONG+NEAR>whole.size/4)continue;
      const a=await samples(whole,from,LONG),b=await samples(part,from-NEAR,LONG+2*NEAR);if(b.length<2*(LONG+2*NEAR))continue;
      const like=(lag,step)=>{let ab=0,aa=0,bb=0;for(let i=0;i<LONG;i+=step){const x=a[2*i]+a[2*i+1],k=2*(i+NEAR+lag),y=b[k]+b[k+1];ab+=x*y;aa+=x*x;bb+=y*y}return aa&&bb?ab/Math.sqrt(aa*bb):0};
      let here={like:0,lag:0};
      for(let lag=-NEAR;lag<=NEAR;lag+=4){const now=like(lag,16);if(now>here.like)here={like:now,lag}}
      for(let lag=here.lag-4,end=here.lag+4;lag<=end;lag++){if(Math.abs(lag)>NEAR)continue;const now=like(lag,1);if(now>=here.like||lag===end-8)here={like:now,lag}}
      if(here.like>best.like)best=here;
      await breathe();
    }
    return best.like>.4?best.lag:null;
  }
  async function mix(part,signal){
    const parts=[],whole=body.size/4,keep=part/100;
    for(let at=0;at<whole;at+=PIECE){
      const out=await samples(body,at,Math.min(PIECE,whole-at)),from=at+tune.lag,skip=Math.max(0,-from),only=await samples(tune.blob,Math.max(0,from),out.length/2-skip);
      for(let i=2*skip,k=0;i<out.length;i++,k++)out[i]=out[i]*keep+(only[k]||0)*(1-keep);
      parts.push(out);await breathe();signal.throwIfAborted();
    }
    return new Blob(parts);
  }
  const musicPath=()=>`/api/screens/${encodeURIComponent(screenId)}/music?item=${encodeURIComponent(current.item)}&play_seq=${encodeURIComponent(current.seq)}`;
  async function quieter(mine,part){
    if(!tune){
      const blob=await decode(musicPath(),mine.signal),lag=await fit(body,blob);
      if(lag===null)throw Error("singer");
      if(making===mine)tune={blob,lag};
    }
    if(making!==mine)return;
    const made=await mix(part,mine.signal);if(making===mine)mixed={blob:made,voice:part};
  }
  async function make(){
    const mine=making=new AbortController(),first=!body;globalThis.scSongShow?.();
    try{
      if(first){const made=await decode(video.currentSrc,mine.signal);if(making===mine)body=made}
      else await quieter(mine,voice);
    }
    catch(error){
      if(making!==mine)return;
      if(!first){misfit=true;voice=100}      // only the singer stays; the key goes on as before
      else why=error instanceof RangeError?"memory":error.name==="Error"?error.message:"unread";
      if(first){key=0;voice=100}
    }
    if(making===mine)making=null;
    globalThis.scSongShow?.();tend();
  }
  function build(){
    const rate=Math.round(RATE*2**(key/12)),heard=voice<100?mixed.blob:body,url=URL.createObjectURL(new Blob([header(rate,heard.size),heard],{type:"audio/wav"})),one=new Audio(url);
    one.url=url;one.key=key;one.voice=voice;one.turn=rate/RATE;one.preservesPitch=true;one.muted=true;one.volume=video.volume;one.born=performance.now();
    one.addEventListener("playing",()=>{if(one===own)document.dispatchEvent(new Event("sc-sound"))});
    one.addEventListener("error",()=>{if(one!==own&&one!==next)return;why="refused";key=0;drop();globalThis.scSongShow?.()});
    return one;
  }
  const off=one=>one.currentTime*one.turn-video.currentTime;
  // Keep one sound at the film's place. Small errors are caught up by a slightly other speed, which nobody hears; a cut would be.
  function follow(one){
    if(!one)return;
    const rate=video.playbackRate/one.turn;
    if(video.paused||video.seeking||video.ended||video.readyState<3){one.pause();one.placed=false;return}
    const away=off(one),set=value=>{if(Math.abs(one.playbackRate-value)>1e-4)one.defaultPlaybackRate=one.playbackRate=value};
    if(one.paused||one.placed&&Math.abs(away)>.2){
      set(rate);one.currentTime=Math.max(0,video.currentTime+lead*video.playbackRate)/one.turn;one.placed=true;one.settled=0;one.learned=false;
      one.play().catch(error=>{if(error.name==="NotAllowedError"&&(one===own||one===next)){why="refused";key=0;drop();globalThis.scSongShow?.()}});
      return;
    }
    if(one.seeking||one.readyState<3)return;
    if(!one.settled){one.settled=performance.now();return}
    if(performance.now()-one.settled<300)return;
    if(!one.learned){
      one.learned=true;
      // The very first start takes longer than all later ones. Nobody hears it yet, so it is simply done again.
      if(one===next&&!one.tried){one.tried=true;one.pause();follow(one);return}
      lead=Math.max(0,Math.min(.3,lead-away/video.playbackRate));
    }
    set(Math.abs(away)<.012?rate:rate*(1-Math.max(-.04,Math.min(.04,away))));
  }
  function tend(){
    if(song!==current||source!==video.currentSrc)return;
    const wanted=key!==0||voice<100||drifts(),right=one=>one?.key===key&&one.voice===voice;
    if(!wanted){
      // Back to the film's own sound; it was playing silently all the time.
      if(own&&!drifts()){drop()}else if(next){discard(next);next=null}
      return;
    }
    if(!current||reason()){if(own||next)drop();return}
    if(!body){if(!making)void make();return}
    if(right(own)){discard(next);next=null}
    else if(voice<100&&mixed?.voice!==voice){if(!making)void make()}
    else if(!right(next)){discard(next);next=build();globalThis.scSongShow?.()}
    follow(own);follow(next);
    if(!next)return;
    const there=video.paused||next.tried&&next.learned&&Math.abs(off(next))<.03||performance.now()-next.born>4000&&!next.paused;
    if(there){const old=own;own=next;next=null;own.volume=video.volume;own.muted=(old||video).muted;video.muted=true;discard(old);changed()}
  }
  function loaded(){
    if(song!==current){key=0;voice=100;music=false;song=current}
    source=video.currentSrc;why="";misfit=false;jumped=false;drop();globalThis.scSongShow?.();
  }
  for(const name of ["emptied","loadstart"])video.addEventListener(name,loaded);
  video.addEventListener("seeking",()=>{jumped=video.currentTime>.05;follow(own);follow(next)});
  for(const name of ["playing","seeked","pause","waiting","ended","ratechange","timeupdate","durationchange"])video.addEventListener(name,tend);
  video.addEventListener("volumechange",()=>{if(own)own.volume=video.volume});
  globalThis.scSound={
    element:()=>own||video,
    setKey(value){key=reason()?0:Math.max(-6,Math.min(6,Math.round(value)));tend();globalThis.scSongShow?.()},
    // Whether the room has this song's music without the voice; known with the lyrics.
    setMusic(has){if(music!==has){music=has;globalThis.scSongShow?.()}},
    singer:()=>music&&!misfit&&!reason(),
    setVoice(value){voice=globalThis.scSound.singer()?Math.max(0,Math.min(100,Math.round(value))):100;tend();globalThis.scSongShow?.()},
    key:()=>key,voice:()=>voice,busy:()=>Boolean(making||next&&(key!==0||voice<100)),
    why:()=>reason()||(misfit?"singer":""),reason,note:()=>NOTES[globalThis.scSound.why()]||"",
    // Only true where the sound cannot be made: then a jump leaves the words where the file's rough table put them.
    late:()=>drifts()&&!own&&Boolean(reason()),
  };
})();
</script>
""".replace("/*KEY_NOTES*/", json.dumps(screen_karaoke.KEY_NOTES))
