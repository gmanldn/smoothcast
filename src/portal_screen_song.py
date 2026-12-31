"""The song itself on ``/screen``: start again, how fast, in which key, and what a remote may set.

Runs after the karaoke script. The room's own screen command carries a remote's wishes
(screen_karaoke.py); the page does them and says in its reports what it can do and does.
Times stay seconds of the song at any speed, so lyrics, subtitles, seeking and the
room's position need nothing for it.
"""
from __future__ import annotations

PANEL = r"""<section id="songPanel" aria-labelledby="songHeading"><h3 id="songHeading">The song</h3>
<div class="row"><button class="ghost" id="songAgain" type="button">Start again</button></div>
<div class="row" role="group" aria-label="Speed"><button class="ghost" id="songSlower" type="button">Slower</button><output id="songSpeed" aria-live="polite">Normal speed</output><button class="ghost" id="songFaster" type="button">Faster</button></div>
<div class="row" role="group" aria-label="Key" aria-describedby="songNote"><button class="ghost" id="songLower" type="button">Lower</button><output id="songKey" aria-live="polite">Own key</output><button class="ghost" id="songHigher" type="button">Higher</button></div>
<p id="songNote" role="status" hidden></p></section>"""

SCRIPT = r"""<script>
// #9594: the song's speed, and a remote for it. Settings belong to one song.
(()=>{
  const speedText=$("songSpeed");
  if(!speedText)return;
  let song=null,rev=0,speed=1;
  // Another song starts at its own speed. defaultPlaybackRate also holds when the same song is loaded anew.
  function fresh(){if(song!==current){song=current;setSpeed(1);show()}}
  function setSpeed(value){
    speed=Math.max(.5,Math.min(1.5,Math.round(20*value)/20));
    video.defaultPlaybackRate=video.playbackRate=speed;
    speedText.textContent=speed===1?"Normal speed":Math.round(100*speed)+" % speed";
  }
  const sound=globalThis.scSound,keyed=()=>Boolean(current)&&!sound.reason();
  function show(){
    const key=sound.key(),why=current?sound.note():"";
    $("songKey").textContent=key?Math.abs(key)+(Math.abs(key)===1?" semitone ":" semitones ")+(key>0?"higher":"lower"):"Own key";
    $("songLower").disabled=!keyed()||key<=-6;$("songHigher").disabled=!keyed()||key>=6;
    const note=sound.late()?"After a jump the words may be off in this MP3. Start again puts them right.":sound.busy()?"Changing the key…":why;
    if($("songNote").textContent!==note)$("songNote").textContent=note;
    $("songNote").hidden=!note;
  }
  globalThis.scSongShow=()=>{show();if(current)report(true)};
  const lyrics=()=>globalThis.scSinging?.()||{lines:[],delay:0};
  const change=(what,...given)=>{fresh();if(current){what(...given);report(true)}};
  // What a remote asked for. The room sends all of it with every answer, so each change is taken once.
  globalThis.scSongOrder=order=>{
    fresh();if(!order||order.rev===rev)return;rev=order.rev;
    const {speed:wanted,words,key}=order.values;
    if(!current)return;
    if(wanted!==undefined&&wanted!==speed)setSpeed(wanted);
    if(key!==undefined&&key!==sound.key())sound.setKey(key);
    if(words!==undefined&&words!==lyrics().delay)globalThis.scKaraokeDelay?.(words);
    report(true);
  };
  globalThis.scSongReport=()=>{
    if(!current)return null;
    const {lines,delay}=lyrics(),words=lines.length>0;
    return {rev,why:sound.reason(),can:["speed",...(keyed()?["key"]:[]),...(words?["words"]:[])],values:{speed,...(keyed()?{key:sound.key()}:{}),...(words?{words:Math.round(100*delay)/100}:{})}};
  };
  $("songAgain").addEventListener("click",()=>change(()=>{seekTo(0);if(video.paused)tryPlay()}));
  $("songSlower").addEventListener("click",()=>change(setSpeed,speed-.05));
  $("songFaster").addEventListener("click",()=>change(setSpeed,speed+.05));
  $("songLower").addEventListener("click",()=>change(sound.setKey,sound.key()-1));
  $("songHigher").addEventListener("click",()=>change(sound.setKey,sound.key()+1));
  for(const name of ["loadstart","loadedmetadata","seeked"])video.addEventListener(name,()=>{fresh();show()});
  fresh();
})();
</script>
"""
