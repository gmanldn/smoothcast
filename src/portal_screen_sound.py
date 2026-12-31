"""The song's sound on ``/screen`` when the film's own will not do: in another key, or exact after a jump.

The page decodes the whole song once and wraps it as a WAV whose header names a higher or lower sample
rate. Played at the opposite speed, with the browser keeping the pitch, it has the old length and the new
key; nothing here touches a sample. The film stays the picture and the one clock, muted, and this sound
follows it. Until it is ready, and whenever it cannot be made, the film's own sound plays on.

A jump in an MP3 of variable bitrate lands by a rough table: measured, up to 0.77 s away from what the
clock says, so lyrics and score were off until the song began again. This sound jumps to the sample.
"""
from __future__ import annotations

SCRIPT = r"""<script>
// #9594: key, and lyrics that stay in time after a jump in an MP3.
(()=>{
  const RATE=48000,LONGEST=900,LARGEST=150e6,PIECE=1<<17;
  let song=null,source="",key=0,why="",jumped=false;
  let body=null,making=null;      // the decoded song, kept by the browser as a Blob outside this page's own memory
  let own=null,next=null;         // what sounds instead of the film, and what is about to
  let lead=.04;                   // how long a started sound takes to come, learned
  const changed=()=>{globalThis.scSongKey=own?own.key:0;document.dispatchEvent(new Event("sc-sound"));globalThis.scSongShow?.()};
  const able="preservesPitch" in video&&typeof OfflineAudioContext==="function";
  const mp3=()=>current?.route?.mime==="audio/mpeg";
  const words=()=>(globalThis.scSinging?.().lines.length||0)>0;
  const drifts=()=>mp3()&&jumped&&words()&&!transcoded;
  function reason(){
    if(!able)return "This browser cannot change the key.";
    if(transcoded)return "The room converts this song while it plays, so the key cannot be changed.";
    if(video.duration>LONGEST)return "The key can be changed for songs of up to 15 minutes.";
    return why;
  }
  function discard(one){if(!one)return;one.pause();one.removeAttribute("src");one.load();URL.revokeObjectURL(one.url)}
  function drop(){
    making?.abort();making=null;discard(own);discard(next);
    const had=own;own=next=body=null;video.muted=false;if(had)changed();
  }
  function header(rate,bytes){
    const h=new DataView(new ArrayBuffer(44)),word=(at,text)=>[...text].forEach((c,i)=>h.setUint8(at+i,c.charCodeAt(0)));
    word(0,"RIFF");h.setUint32(4,36+bytes,true);word(8,"WAVEfmt ");h.setUint32(16,16,true);h.setUint16(20,1,true);h.setUint16(22,2,true);
    h.setUint32(24,rate,true);h.setUint32(28,4*rate,true);h.setUint16(32,4,true);h.setUint16(34,16,true);word(36,"data");h.setUint32(40,bytes,true);return h;
  }
  async function decode(signal){
    const answer=await fetch(video.currentSrc,{credentials:"same-origin",signal});
    if(!answer.ok)throw Error("The song could not be read again, so the key stays.");
    if(!(Number(answer.headers.get("Content-Length"))<=LARGEST))throw Error("This file is too large to change its key here.");
    const cannot="This browser cannot take this song's sound out of its file, so the key stays.";
    const heard=await new OfflineAudioContext(2,1,RATE).decodeAudioData(await answer.arrayBuffer()).catch(()=>{throw Error(cannot)});
    if(heard.duration>LONGEST+5)throw Error(cannot);
    const left=heard.getChannelData(0),right=heard.getChannelData(Math.min(1,heard.numberOfChannels-1)),parts=[];
    for(let at=0;at<heard.length;at+=PIECE){
      const n=Math.min(PIECE,heard.length-at),out=new Int16Array(2*n);
      for(let i=0;i<n;i++){out[2*i]=32767*Math.max(-1,Math.min(1,left[at+i]));out[2*i+1]=32767*Math.max(-1,Math.min(1,right[at+i]))}
      parts.push(out);await new Promise(go=>setTimeout(go));    // the picture and the lyrics go on meanwhile
      signal.throwIfAborted();
    }
    return new Blob(parts);
  }
  async function make(){
    const mine=making=new AbortController();globalThis.scSongShow?.();
    try{const made=await decode(mine.signal);if(making===mine)body=made}
    catch(error){
      if(making!==mine)return;
      why=error instanceof RangeError?"There is not enough memory to change the key of this song.":error.name==="Error"?error.message:"The song could not be read again, so the key stays.";
      key=0;
    }
    if(making===mine)making=null;
    globalThis.scSongShow?.();tend();
  }
  function build(){
    const rate=Math.round(RATE*2**(key/12)),url=URL.createObjectURL(new Blob([header(rate,body.size),body],{type:"audio/wav"})),one=new Audio(url);
    one.url=url;one.key=key;one.turn=rate/RATE;one.preservesPitch=true;one.muted=true;one.volume=video.volume;one.born=performance.now();
    one.addEventListener("playing",()=>{if(one===own)document.dispatchEvent(new Event("sc-sound"))});
    one.addEventListener("error",()=>{if(one!==own&&one!==next)return;why="This browser would not play the song in another key.";key=0;drop();globalThis.scSongShow?.()});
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
      one.play().catch(error=>{if(error.name==="NotAllowedError"&&(one===own||one===next)){why="This browser did not allow the changed sound to start.";key=0;drop();globalThis.scSongShow?.()}});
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
    const wanted=key!==0||drifts();
    if(!wanted){
      // Back to the film's own sound; it was playing silently all the time.
      if(own&&!drifts()){drop()}else if(next){discard(next);next=null}
      return;
    }
    if(!current||reason()){if(own||next)drop();return}
    if(!body){if(!making)void make();return}
    if(own?.key===key){discard(next);next=null}
    else if(next?.key!==key){discard(next);next=build();globalThis.scSongShow?.()}
    follow(own);follow(next);
    if(!next)return;
    const there=video.paused||next.tried&&next.learned&&Math.abs(off(next))<.03||performance.now()-next.born>4000&&!next.paused;
    if(there){const old=own;own=next;next=null;own.volume=video.volume;own.muted=false;video.muted=true;discard(old);changed()}
  }
  function loaded(){
    if(song!==current){key=0;song=current}
    source=video.currentSrc;why="";jumped=false;drop();globalThis.scSongShow?.();
  }
  for(const name of ["emptied","loadstart"])video.addEventListener(name,loaded);
  video.addEventListener("seeking",()=>{jumped=video.currentTime>.05;follow(own);follow(next)});
  for(const name of ["playing","seeked","pause","waiting","ended","ratechange","timeupdate","durationchange"])video.addEventListener(name,tend);
  video.addEventListener("volumechange",()=>{if(own)own.volume=video.volume});
  globalThis.scSound={
    element:()=>own||video,
    setKey(value){key=reason()?0:Math.max(-6,Math.min(6,Math.round(value)));tend();globalThis.scSongShow?.()},
    key:()=>key,busy:()=>Boolean(making||next&&key!==0),reason,
    // Only true where the sound cannot be made: then a jump leaves the words where the file's rough table put them.
    late:()=>drifts()&&!own&&Boolean(reason()),
  };
})();
</script>
"""
