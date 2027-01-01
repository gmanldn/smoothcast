"""Finding lyrics for the song on ``/screen`` and keeping what a person corrected.

Runs after the karaoke script in the page's one inline script. It shows lyrics only through that
script's ``scKaraokeLoad`` and ``scKaraokeSay``, and hears from it through ``scKaraokeReplaced``
(the lyrics on show were chosen or cleared by hand) and ``scKaraokeTimingChanged``.
"""
from __future__ import annotations

CSS = """#karaokeWork{display:grid;gap:var(--sc-space-sm);margin-top:var(--sc-space-sm)}#karaokePrepare{margin-top:var(--sc-space-xs)}
#karaokeWork[hidden]{display:none}#karaokeWork p{margin:0;color:inherit;font-size:.9rem;overflow-wrap:anywhere}#karaokeWork progress{width:100%}
#karaokeWork div{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs)}
"""

PANEL = (
    '<div class="row"><button class="ghost" id="karaokePrepare" type="button" aria-expanded="false" aria-controls="karaokeWork" '
    'title="Let the SmoothCast computer listen to this song and time its words">Prepare song</button></div>'
    '<section id="karaokeWork" hidden aria-label="Prepare songs for singing"><p id="karaokeWorkText" role="status"></p>'
    '<progress id="karaokeWorkBar" max="1" hidden aria-label="How much of this song is prepared"></progress>'
    '<div><button class="ghost" id="karaokeWorkGo" type="button" hidden></button>'
    '<button class="ghost" id="karaokeWorkQueue" type="button" hidden>Prepare all songs in the queue</button>'
    '<button class="ghost" id="karaokeWorkStop" type="button" hidden>Cancel this song</button></div></section>')

PREPARE_JS = r"""// #10196: lyrics from the SmoothCast computer, by exact recording.
(()=>{
  const find=$("karaokeFind");
  if(!find)return;
  const say=text=>globalThis.scKaraokeSay(text);
  const origins={"local-sidecar":"Lyrics from the file beside this song","file-tags":"Lyrics from this song file",
    aligned:"Your lyrics, timed by listening to the voice",heard:"Words written down by the computer: about one in five can be wrong, lines can be missing, and some can come early or late"};
  let ticket=0,finding=false,track=null,token="",kept="",keeping=null;
  const lyricsPath=()=>`/api/screens/${encodeURIComponent(screenId)}/lyrics`;
  const signed=seconds=>(seconds>0?"+":"")+seconds.toFixed(2)+" s";
  const same=()=>track!==null&&track===current&&token===csrf;
  function state(value){finding=value;find.textContent=value?"Cancel lookup":"Find lyrics"}
  function forget(){ticket++;state(false);kept="";clearTimeout(keeping)}
  globalThis.scKaraokeReplaced=forget;
  function described(doc,seconds){
    return (origins[doc.source]||"Lyrics for this song")+" · "+(doc.kind==="word"?"timed by word":"timed by line")+
      (doc.source==="heard"?"":doc.checked?" · checked against the voice":" · not checked against the voice")+
      (seconds?" · your correction "+signed(seconds):"");
  }
  const nothing={missing:"No lyrics beside this song or in it. Choose an LRC file, or prepare the song.",
    untimed:"The words are here but have no times, so they cannot follow the song yet. Prepare the song to time them.",
    reading:"This file could not be read in time. Try again.",
    unusable:"The lyric file beside this song is unusable. Choose another LRC file."};
  function show(result){
    const doc=result.document;globalThis.scSound?.setMusic(result.music===true);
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
  // Making the lyrics: the panel follows one song; asking is cheap and stops when nothing happens.
  const open=$("karaokePrepare"),panel=$("karaokeWork"),work=$("karaokeWorkText"),bar=$("karaokeWorkBar"),
    go=$("karaokeWorkGo"),queue=$("karaokeWorkQueue"),stop=$("karaokeWorkStop"),place="/api/screens/preparation";
  let asking=null,followed="",going="",turn=0;
  const steps={identify:"Reading the song file",memory:"Waiting until the computer has enough free memory",turn:"Waiting for other listening work on this computer",
    voice:"Taking the voice out of the music",melody:"Following the melody",words:"Listening for the words",
    timing:"Finding when each word is sung"};
  const results={word:"Done. Every word has its own time.",partly:"Done, but not sure when every line is sung. Those lines are on show early and are not followed word by word.",
    line:"Done, but the words could not be timed. The lyrics follow line by line.",
    unsure:"Not sure enough: the words found do not fit what is sung in this recording, so nothing was changed.",
    nothing:"No singing with clear words was found in this song, so there is nothing to show."};
  const usable=["word","partly","line"],by_ear=" The computer wrote the words down by ear: about one in five can be wrong, lines can be missing, and some lines can come more than a second early or late.";
  function button(el,text,op){el.hidden=!text;if(text)el.textContent=text;el.dataset.op=op||""}
  function paint(view){
    const song=view.song||{},active=song.state==="running"||song.state==="waiting";
    bar.hidden=song.state!=="running";if(!bar.hidden)bar.value=song.part||0;
    let text=view.error||"";
    if(song.state==="running")text=(steps[song.step]||"Working")+"… "+Math.round((song.part||0)*100)+" %. The song can keep playing.";
    else if(song.state==="waiting")text=song.ahead?"Waiting. Songs before this one: "+song.ahead+".":"Starting…";
    else if(song.state==="done"){const got=song.result||{};text=(results[got.outcome]||"Done.")+(got.heard&&usable.includes(got.outcome)?by_ear:"")}
    else if(song.state==="failed")text=song.problem;
    else if(!text)text={installing:"Downloading what is needed. This can take several minutes; the room stays usable.",
      unavailable:"Songs cannot be prepared with this copy of SmoothCast.",
      missing:"The SmoothCast computer can listen to a song and time its words. That needs a one-time download of about "+
        view.download_mb+" MB. "+view.licences+". The song itself never leaves the computer.",
      ready:"The SmoothCast computer listens to this song and times its words. This takes about as long as the song."}[view.state]||"";
    if(!view.can_control&&!active&&song.state!=="done")text+=" Only the SmoothCast computer can start this.";
    work.textContent=text;
    const host=view.can_control;
    button(go,host&&view.state==="missing"?"Download and install":host&&view.state==="ready"&&!active&&current?
      (song.state?"Prepare again":"Prepare this song"):"",view.state==="missing"?"install":"start");
    button(queue,host&&view.state==="ready"&&!active?"Prepare all songs in the queue":"","start_queue");
    button(stop,host&&active?"Cancel this song":"","cancel");
    return active||view.state==="installing";
  }
  async function ask(body){
    clearTimeout(asking);const mine=++turn,item=current?current.item:"";
    if(!csrf)return;
    let again=0;
    try{
      const view=body?await api("POST",place,{...body,item}):
        await api("GET",place+(item?"?item="+encodeURIComponent(item):""));
      if(mine!==turn)return;
      if((current?current.item:"")!==item){again=1}
      else{
        if(paint(view))again=2000;
        const state=view.song?view.song.state:"";
        // Lyrics made while the song plays are used at once; those of an earlier day when none are on show.
        const bare=$("karaokeControls").hidden,ready=state==="done"&&usable.includes(view.song.result.outcome);
        if(item&&!finding&&(ready&&(bare||going===item)||bare&&!state&&view.state==="ready"))find.click();
        going=state==="running"||state==="waiting"?item:"";
      }
    }catch(error){if(mine!==turn)return;work.textContent=body?(error&&error.message)||"That did not work. Try again.":"The SmoothCast computer did not answer.";again=body?0:5000}
    if(again&&(!panel.hidden||going))asking=setTimeout(()=>ask(),again);
  }
  open.addEventListener("click",event=>{
    event.stopPropagation();panel.hidden=!panel.hidden;open.setAttribute("aria-expanded",String(!panel.hidden));
    if(!panel.hidden){work.textContent="Asking the SmoothCast computer…";ask()}
  });
  for(const el of [go,queue,stop])el.addEventListener("click",event=>{event.stopPropagation();const op=el.dataset.op;el.hidden=true;ask({op})});
  video.addEventListener("loadedmetadata",()=>{const item=current?current.item:"";if(item!==followed){followed=item;going="";if(!panel.hidden)ask()}});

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
