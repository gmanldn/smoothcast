"""Finding lyrics for the song on ``/screen`` and keeping what a person corrected.

Runs after the karaoke script in the page's one inline script. It shows lyrics only through that
script's ``scKaraokeLoad`` and ``scKaraokeSay``, and hears from it through ``scKaraokeReplaced``
(the lyrics on show were chosen or cleared by hand) and ``scKaraokeTimingChanged``.
"""
from __future__ import annotations

PREPARE_JS = r"""// #10196: lyrics from the SmoothCast computer, by exact recording.
(()=>{
  const find=$("karaokeFind");
  if(!find)return;
  const say=text=>globalThis.scKaraokeSay(text);
  const origins={"local-sidecar":"Lyrics from the file beside this song","file-tags":"Lyrics from this song file"};
  let ticket=0,finding=false,track=null,token="",kept="",keeping=null;
  const lyricsPath=()=>`/api/screens/${encodeURIComponent(screenId)}/lyrics`;
  const signed=seconds=>(seconds>0?"+":"")+seconds.toFixed(2)+" s";
  const same=()=>track!==null&&track===current&&token===csrf;
  function state(value){finding=value;find.textContent=value?"Cancel lookup":"Find lyrics"}
  function forget(){ticket++;state(false);kept="";clearTimeout(keeping)}
  globalThis.scKaraokeReplaced=forget;
  function described(doc,seconds){
    return (origins[doc.source]||"Lyrics for this song")+" · "+(doc.kind==="word"?"timed by word":"timed by line")+
      " · "+(doc.checked?"checked against the voice":"not checked against the voice")+
      (seconds?" · your correction "+signed(seconds):"");
  }
  const nothing={missing:"No lyrics beside this song or in it. Choose an LRC file.",
    untimed:"The words are here but have no times, so they cannot follow the song yet.",
    reading:"This file could not be read in time. Try again.",
    unusable:"The lyric file beside this song is unusable. Choose another LRC file."};
  function show(result){
    const doc=result.document;
    if(result.state!=="candidate"||!doc){say(nothing[result.state]||nothing.missing);return}
    globalThis.scKaraokeLoad(doc,result.delay||0,described(doc,result.delay));
    kept=result.revision||"";
  }
  find.addEventListener("click",async event=>{
    event.stopPropagation();globalThis.scKaraokeSync();
    if(finding){forget();say("Lyric lookup cancelled.");return}
    if(!current||!csrf)return;
    forget();track=current;token=csrf;
    const mine=ticket,owns=()=>mine===ticket&&same();
    state(true);say("Looking for lyrics on the SmoothCast computer…");
    try{
      let result,tries=0;
      do{ // a very large file takes a while to identify; the song plays on
        result=await api("GET",`${lyricsPath()}?item=${encodeURIComponent(track.item)}&play_seq=${encodeURIComponent(track.seq)}`);
        if(!owns())return;
      }while(result.state==="reading"&&++tries<60);
      if(result.item!==track.item||result.play_seq!==track.seq){say("Playback changed; find lyrics again.");return}
      show(result);
    }catch(_){if(owns())say("Lyric lookup failed. Try again or choose an LRC file.")}
    finally{if(owns())state(false)}
  });
  // Kept for the household: the same recording starts with this correction next time.
  globalThis.scKaraokeTimingChanged=seconds=>{
    clearTimeout(keeping);
    if(!kept||!same())return;
    const mine=ticket,owns=()=>mine===ticket&&same(),line="Lyrics timing: "+signed(seconds);
    const body={item:track.item,play_seq:track.seq,revision:kept,delay:seconds};
    keeping=setTimeout(async()=>{
      if(!owns())return;
      try{await api("POST",lyricsPath(),body);if(owns())say(line+" · kept for this song")}
      catch(_){if(owns())say(line+" · could not be kept: it lasts until this song ends")}
    },700);
  };
})();
"""
