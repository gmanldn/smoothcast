"""Singing on ``/screen``: the microphone, the melody lane, the score and hearing yourself.

Runs after the karaoke script (portal_screen_karaoke_js.py), whose ``karaokeVoice``,
``karaokePitchNote`` and ``scSinging`` it reads. All sound stays in the browser: nothing is
recorded and nothing is sent. The melody comes with the lyrics as ``reference`` (one pitch every
``hop`` seconds, 0 where nobody sings); without one there is a tuner but no score.
"""
from __future__ import annotations

CSS = r"""#singLane{display:block;color:var(--media-text);accent-color:var(--lyric-sung);width:min(100%,76rem);height:clamp(84px,21vh,230px);background:var(--media-surface);border-radius:var(--sc-radius-sm)}
@media(max-height:480px){#singLane{height:64px}}
html[data-sc-lane] #audioTitle{display:none}
/* The tools stay for somebody at the keys or a remote; after a click or a tap they leave the song alone. */
@supports selector(:has(a)){html[data-sc-lyrics] #tools.hide:not(:has(:focus-visible)){opacity:0;pointer-events:none}}
#singNow{font-size:clamp(.95rem,2.8vh,1.7rem);font-weight:650;font-variant-numeric:tabular-nums;background:var(--media-surface);border-radius:var(--sc-radius-sm);padding:.1em .6em;min-height:1.5em}
#singPanel p{margin:var(--sc-space-xs) 0;font-size:.9rem}
#singPanel select,#singPanel input[type=range]{width:100%;min-height:44px;font:inherit;color:var(--text)}
#singPanel select{background:var(--input);border:1px solid var(--border);border-radius:var(--sc-radius-md);padding:0 10px}
#singPanel input[type=range]{padding:0;background:none;border:0;accent-color:var(--accent)}
#singPanel :is(select,summary):focus-visible{outline:3px solid var(--focus);outline-offset:3px}
#singWhere a{color:inherit;font-weight:650;display:inline-block;padding:12px 0}
#singPanel meter{width:100%;height:14px}
#singPanel summary{min-height:44px;display:flex;align-items:center;font-weight:650;cursor:pointer}
#singPanel summary::before{content:"▸";width:1.2em}#singPanel [open]>summary::before{content:"▾"}
#singPanel .even>button{flex:1 1 auto}
#singCard{position:absolute;z-index:42;inset:0;margin:auto;width:min(30rem,calc(100% - 28px));height:max-content;max-height:calc(100% - 28px);overflow:auto;background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:var(--sc-radius-lg);padding:var(--sc-space-lg);text-align:center}
#singCard h2{margin:0;font-size:1.1rem}
#singCard strong{display:block;font-size:clamp(2.4rem,9vh,4.6rem);line-height:1.15}
"""

LANE = '<canvas id="singLane" hidden aria-hidden="true"></canvas><output id="singNow" hidden></output>'

PANEL = r"""<section id="singPanel" aria-labelledby="singHeading"><h3 id="singHeading">Sing</h3>
<p id="singWhere" hidden></p>
<div class="row"><button class="ghost" id="singMic" type="button">Use the microphone</button><button class="ghost" id="singScore" type="button" hidden>Show my score</button></div>
<p id="singStatus" role="status" hidden></p>
<div id="singMore" hidden><meter id="singLevel" min="0" max="1" high="0.92" optimum="0.5" aria-label="How loud the microphone is"></meter>
<label for="singInput">Microphone or line-in</label><select id="singInput"></select>
<div id="singChannels" hidden><label for="singChannel">Use input</label><select id="singChannel"><option value="both">1 and 2 together</option><option value="0">1 (left)</option><option value="1">2 (right)</option></select></div>
<p id="singDeaf" hidden>This browser cannot tell the loudspeaker from your voice. Sing with headphones, or the recording may score for you.</p>
<p id="singDelay"></p>
<div class="row"><button class="ghost" id="singMeasure" type="button">Measure the delay</button><button class="ghost" id="singSooner" type="button" aria-label="Score me 20 milliseconds sooner">−20 ms</button><button class="ghost" id="singLater" type="button" aria-label="Score me 20 milliseconds later">+20 ms</button></div>
<label id="singKeyName">I sing in another key</label><div class="row" role="group" aria-labelledby="singKeyName"><button class="ghost" id="singLower" type="button">Lower</button><output id="singKey" aria-live="polite">Same key</output><button class="ghost" id="singHigher" type="button">Higher</button></div>
<details id="singBoothBox"><summary>Hear yourself</summary>
<p>Wear headphones: through a loudspeaker the microphone hears itself and howls. If your audio interface already lets you hear yourself, leave this off, or you hear yourself twice.</p>
<div class="row"><button class="ghost" id="singHear" type="button" aria-pressed="false">Hear yourself: off</button></div>
<p id="singHearDelay"></p>
<div id="singBoothPick"><label for="singBooth">Play it on</label><select id="singBooth"></select></div>
<label for="singGain">Your voice</label><input id="singGain" type="range" min="0" max="100" value="50">
<label for="singPan">Left or right</label><input id="singPan" type="range" min="-100" max="100" value="0">
<div id="singBlendBox"><label for="singBlend">Add the song</label><input id="singBlend" type="range" min="0" max="100" value="0"></div></details>
</div></section>"""

CARD = ('<section id="singCard" hidden aria-labelledby="singCardName"><h2 id="singCardName"></h2>'
        '<strong id="singCardScore"></strong><p id="singCardText"></p><p id="singCardLines"></p>'
        '<button class="ghost" id="singCardDone" type="button">Close</button></section>')

SCRIPT = r"""<script>
// #9598 #9597: singing. Times are seconds of the song; pitches are Hz; differences are cents.
const SING_WINDOW=.06,SING_REACH=.1,SING_SMALLEST=.0008;
// How far from the note, whatever octave the singer has: a man may sing a woman's song.
function singCents(hz,want){const cents=1200*Math.log2(hz/want);return cents-1200*Math.round(cents/1200)}
// The melody's pitch that best explains what is sung about this moment, or 0 where nobody sings.
function singWanted(melody,index,hz,shift){
  if(!(melody.hz[index]>0))return 0;
  const near=Math.round(SING_WINDOW/melody.hop),turn=2**(shift/12);
  let best=melody.hz[index]*turn;
  if(hz)for(let i=index-near;i<=index+near;i++){
    const want=melody.hz[i]*turn;
    if(want>0&&Math.abs(singCents(hz,want))<Math.abs(singCents(hz,best)))best=want;
  }
  return best;
}
// Points for a note: all of them while the page calls it "in tune", none from a semitone away.
function singPoints(cents){return Math.round(100*Math.max(0,Math.min(1,(100-Math.abs(cents))/75)))}
// How far the singer is off on held notes, of late: positive is sharp. Somebody a semitone flat all
// the way meets the right pitch in every slide between two notes, and must not live off that.
function singOwn(){
  let last=[],off=[];
  return {
    add(hz,want){
      if(!hz||!want){last=[];return}
      last.push([hz,want]);if(last.length>5)last.shift();
      if(last.length<5||last.some(one=>Math.abs(singCents(hz,one[0]))>50||Math.abs(singCents(want,one[1]))>50))return;
      off.push(singCents(hz,want));if(off.length>100)off.shift();
    },
    cents(){return off.length<5?0:[...off].sort((a,b)=>a-b)[off.length>>1]},
  };
}
// Mark the steps from..to with 0 to 100 points for what was heard there. Music without singing gets no
// mark. A note counts from a moment before it was heard to a moment after: consonants and breath have no
// pitch, and nobody starts every note on the dot. Coming in late is told apart from singing out of tune.
function singMark(marks,melody,from,to,hz,shift,own=0){
  const near=Math.round(SING_REACH/melody.hop),turn=2**(shift/12);
  for(let k=from;k<=to;k++)if(melody.hz[k]>0&&!(marks.ahead>=k&&marks[k]>0))marks[k]=0;
  if(!hz)return;
  for(let k=Math.max(0,from-near);k<=to+near&&k<marks.length;k++)if(melody.hz[k]>0){
    // Steps not reached yet in this pass may hold points from before a jump back: those do not count.
    marks[k]=Math.max(k>to&&k>marks.ahead?0:marks[k],singPoints(Math.max(Math.abs(own),Math.abs(singCents(hz,melody.hz[k]*turn)))));
  }
  marks.ahead=to+near;
}
// The melody steps of each lyric line. A step is counted once, in the line it is sung in.
function singLines(lines,delay,melody){
  const step=t=>Math.max(0,Math.min(melody.hz.length,Math.round((t+delay)/melody.hop))),found=[];
  lines.forEach((line,i)=>{
    if(!line.text)return;
    // A line whose place in the song was not found is only on show early: it counts as not judged.
    if(line.loose){found.push({text:line.text,from:0,to:0,notes:0});return}
    const after=lines.slice(i+1).find(next=>next.t>line.t&&!next.loose),from=step(line.t-.1);
    const to=step(Math.min(after?after.t-.1:Infinity,Number.isFinite(line.end)?line.end+.3:Infinity,line.t+30));
    let notes=0;for(let k=from;k<to;k++)if(melody.hz[k]>0)notes++;
    found.push({text:line.text,from,to,notes});
  });
  return found;
}
// marks: -1 not sung past yet, else points of 100. Music without singing has no marks to win or lose.
function singScore(rows,marks,melody){
  let hits=0,heard=0;
  const lines=rows.map(row=>{
    let hit=0,seen=0;
    for(let k=row.from;k<row.to;k++)if(melody.hz[k]>0&&marks[k]>=0){seen++;hit+=marks[k]}
    // Too little melody (a shout, a spoken word) or a line joined half-way is not judged.
    const judged=row.notes*melody.hop>=.4&&seen>=.6*row.notes;
    if(judged){hits+=hit;heard+=seen}
    return {text:row.text,percent:judged?Math.round(hit/seen):null};
  });
  return {lines,percent:heard?Math.round(hits/heard):null};
}
// What reaches the microphone in the music between the lines is the loudspeaker, always about the same
// share of what is played. It tells a silent singer from the recording's own voice. People hum and
// breathe there too, but a voice comes and goes: where the share is not steady, its low side is the
// loudspeaker. Until a second of such music was heard, share is null and nothing can be judged.
function singLeak(){
  const seen=[];let share=null;
  return {
    learn(heard,played){
      if(played<.002)return;
      seen.push(heard/played);if(seen.length>200)seen.shift();
      if(seen.length<50||seen.length%10)return;
      const [low,usual,middle]=(one=>[.2,.35,.5].map(part=>one[Math.floor(one.length*part)]))([...seen].sort((a,b)=>a-b));
      if(middle<=2*low||middle<.003)share=usual;else share??=low;
    },
    share:()=>share,
    only:(heard,played)=>share>0&&heard<1.6*share*played,
  };
}
// Positions of clicks in a recording made while they played: each the first loud sample after quiet.
function singOnsets(levels,times,quiet){
  const loud=levels.reduce((most,one)=>Math.max(most,one),0),line=Math.max(loud*.3,quiet*4),found=[];
  if(!(loud>.003))return found;
  for(let i=0;i<levels.length;i++)if(levels[i]>=line&&(!found.length||times[i]-found.at(-1)>.25))found.push(times[i]);
  return found;
}
// The delay that most of the clicks agree on, or null. Each heard click is tried against each played one.
function singDelay(played,heard){
  let best=null,most=0;
  for(const a of played)for(const b of heard){
    const delay=b-a;if(delay<-.05||delay>1)continue;
    const near=played.map(t=>heard.map(h=>h-t-delay).filter(d=>Math.abs(d)<.012)[0]).filter(d=>d!==undefined).sort((x,y)=>x-y);
    if(near.length>most){most=near.length;best=delay+near[near.length>>1]}
  }
  return most>=Math.ceil(played.length*.6)?best:null;
}
function singNoteWords(cents){return Math.abs(cents)<=25?"in tune":Math.abs(Math.round(cents))+" cents "+(cents>0?"sharp ↑":"flat ↓")}
(()=>{
  const mic=$("singMic"),status=$("singStatus"),lane=$("singLane"),nowText=$("singNow");
  if(!mic||!lane||!lane.getContext)return;
  // The first click waits until the end of the song, which was just paused, has left the room and the microphone.
  const CLICKS=[1,1.7,2.5,3.15,3.95],KEEP="sc_sing";
  let run=null,own=singOwn(),asking=0,song=null,melody=null,rows=[],marks=null,rowsKey="",trace=[],key=0,before=null,entries=[],quietSince=0,unclear=false;
  let kept={};try{kept=JSON.parse(store.get(KEEP))||{}}catch(_){}
  const keep=change=>{kept={...kept,...change};store.set(KEEP,JSON.stringify(kept))};
  const say=text=>{status.textContent=text;status.hidden=!text};
  const secure=window.isSecureContext&&navigator.mediaDevices?.getUserMedia&&window.AudioContext;
  if(!secure){
    mic.disabled=true;
    const where=$("singWhere");
    // The host can switch HTTPS on at any time, so the room is asked each time the panel opens.
    const look=async()=>{
      let room={};try{room=await requestJSON("/join-info.json",{credentials:"same-origin",cache:"no-store"})}catch(_){}
      where.hidden=false;
      if(window.isSecureContext){where.textContent="This browser cannot use a microphone.";return}
      if(!room.secure_url){
        where.textContent="Browsers give the microphone only to a safe address. It works "+
          (room.local_url?"on the SmoothCast computer at "+room.local_url+"screen, and on phones ":"")+"once the host switches on HTTPS in Settings.";
        return;
      }
      const open=document.createElement("a");open.href=room.secure_url+"screen";open.textContent="Open this screen at the room's safe address";
      where.replaceChildren("The microphone does not work at this address. ",open," and sign in again to sing there.");
    };
    $("karaokeOpen").addEventListener("click",()=>void look());
  }
  const problems={NotAllowedError:"The browser does not allow the microphone here. Allow it beside the address, then press again.",
    NotFoundError:"No microphone was found. Plug one in, then press again.",
    OverconstrainedError:"That microphone is not there any more. Press again to use another one.",
    NotReadableError:"Another program is using the microphone. Close it, then press again."};

  // ---- the delay between the song's clock and the singer's sound
  const pair=()=>(run?.device||"")+"|"+(video.sinkId||""),boothPair=()=>(run?.device||"")+"|"+(run?.context.sinkId||"");
  const reported=()=>run?.track.getSettings().latency||0;
  function delay(){
    const measured=kept.delays?.[pair()];
    return measured!==undefined?{seconds:measured,measured:true}:{seconds:(reported()||.02)+(run?.context.baseLatency||.01)+.02,measured:false};
  }
  function showDelay(){
    const now=delay(),booth=kept.booths?.[boothPair()];
    $("singDelay").textContent="Your sound arrives "+Math.round(1000*now.seconds)+" ms after the song"+
      (now.measured?" with this microphone. The score allows for it.":" (a guess). Measure it once for a fair score.");
    const late=booth??(run?.booth?run.context.baseLatency+(run.context.outputLatency||0)+reported():0);
    $("singHearDelay").textContent=!late?"":"You hear yourself about "+Math.round(1000*late)+" ms late"+
      (booth!==undefined?" (measured).":" (the browser's guess; measure the delay to be sure).")+
      (late>.03?" More than about 30 ms is hard to sing with. If your audio interface has direct monitoring, use that and leave this off.":"");
  }
  function setDelay(seconds){keep({delays:{...kept.delays,[pair()]:Math.max(-.2,Math.min(1,seconds))}});showDelay()}

  // ---- turning the microphone on and off
  const release=stream=>{for(const track of stream?.getTracks()||[])track.stop()};
  function off(text=""){
    asking++;const old=run;hearing(false);run=null;
    if(old){
      clearInterval(old.timer);cancelAnimationFrame(old.frame);old.click?.player.pause();release(old.stream);release(old.song?.mediaStream);void old.context.close().catch(()=>{});
    }
    mic.textContent="Use the microphone";mic.setAttribute("aria-pressed","false");
    $("singMore").hidden=true;say(text);sync();
  }
  async function on(device=kept.device){
    off();const mine=asking;mic.textContent="Cancel";
    say("Waiting for you to allow the microphone. The sound stays in this browser.");
    let stream,context;
    try{
      stream=await navigator.mediaDevices.getUserMedia({video:false,audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false,
        channelCount:{ideal:2},...(device?{deviceId:{exact:device}}:{})}});
      if(mine!==asking){release(stream);return}
      context=new AudioContext({latencyHint:"interactive"});await context.resume();
      if(mine!==asking||document.hidden||!csrf){release(stream);void context.close();if(mine===asking)off();return}
    }catch(error){
      release(stream);
      if(mine!==asking)return;
      if(device&&["OverconstrainedError","NotFoundError"].includes(error.name)){keep({device:""});return on("")}
      off(problems[error.name]||"The microphone could not be started. Press again to try once more.");return;
    }
    const track=stream.getAudioTracks()[0],settings=track.getSettings();
    run={stream,track,context,source:context.createMediaStreamSource(stream),device:settings.deviceId||"",level:0,noise:.02,leak:singLeak(),played:[],shown:0};
    track.addEventListener("ended",()=>{if(run?.track===track)off("The microphone was unplugged or taken away. Press to use the microphone again.")});
    wire();hearSong();
    mic.textContent="Turn the microphone off";mic.setAttribute("aria-pressed","true");$("singMore").hidden=false;
    say("The microphone is on. Nothing is recorded or sent.");
    run.timer=setInterval(listen,20);
    sync();showDelay();draw();await devices();
  }
  function wire(){
    const {context,source}=run,count=run.track.getSettings().channelCount||1,pick=$("singChannel").value;source.disconnect();
    const mono=run.mono=new GainNode(context,{channelCount:1,channelCountMode:"explicit"});
    $("singChannels").hidden=count<2;
    if(count>1&&pick!=="both"){const split=context.createChannelSplitter(2);source.connect(split);split.connect(mono,Number(pick))}
    else source.connect(mono);
    const analyser=run.analyser=context.createAnalyser();analyser.fftSize=context.sampleRate>48000?4096:2048;
    mono.connect(analyser);run.samples=new Float32Array(analyser.fftSize);run.band=band(mono);
    if(run.booth)booth();
  }
  // Loudness where voices are, so that a rumble or a hiss does not count as singing.
  function band(from){
    const {context}=run,low=new BiquadFilterNode(context,{type:"highpass",frequency:110}),high=new BiquadFilterNode(context,{type:"lowpass",frequency:2000});
    const meter=context.createAnalyser(),samples=new Float32Array(2048);
    meter.fftSize=2048;from.connect(low).connect(high).connect(meter);
    return ()=>{meter.getFloatTimeDomainData(samples);let sum=0;for(const v of samples)sum+=v*v;return Math.sqrt(sum/samples.length)};
  }
  // The song as this page plays it, to know what the loudspeaker is saying. Not every browser offers it.
  // Chrome's copy falls silent after a jump or a new song, so a fresh one is taken each time playing starts.
  function hearSong(){
    if(!run)return;
    run.song?.disconnect();release(run.song?.mediaStream);run.song=run.songLevel=null;
    try{
      const stream=sounding().captureStream?.();
      if(stream?.getAudioTracks().length){run.song=run.context.createMediaStreamSource(stream);run.songLevel=band(run.song)}
    }catch(_){}
    if(run.booth)booth();
    $("singBlendBox").hidden=!run.song;$("singDeaf").hidden=Boolean(video.captureStream);
  }
  async function devices(){
    const list=await navigator.mediaDevices.enumerateDevices().catch(()=>[]);if(!run)return;
    const fill=(select,kind,name,chosen)=>{
      const found=list.filter(one=>one.kind===kind);
      select.replaceChildren(...found.map((one,i)=>new Option(one.label||name+" "+(i+1),one.deviceId)));
      select.value=found.some(one=>one.deviceId===chosen)?chosen:found[0]?.deviceId||"";
      return found;
    };
    fill($("singInput"),"audioinput","Microphone",run.device);
    $("singBoothPick").hidden=!run.context.setSinkId;
    const chosen=run.context.sinkId,outs=fill($("singBooth"),"audiooutput","Output",chosen||"default");
    if(chosen&&!outs.some(one=>one.deviceId===chosen)){
      const was=run.booth;hearing(false);void run.context.setSinkId("").catch(()=>{});
      if(was)say("The headphones were unplugged, so hearing yourself is off. The song plays on.");
    }
  }

  // ---- hearing yourself: silent until asked, eased in, held below a ceiling, cut when it howls
  function booth(){
    const {context,mono,song:played}=run;run.booth?.out.disconnect();
    // Straight up to half of full scale, then bending to a ceiling of 0.7: no added delay.
    const curve=Float32Array.from({length:1025},(_,i)=>{const x=(i-512)/512,a=Math.abs(x);return Math.sign(x)*(a<=.5?a:.5+.2*Math.tanh((a-.5)/.2))});
    const out=new GainNode(context,{gain:0}),voice=new GainNode(context,{gain:$("singGain").value/50}),blend=new GainNode(context,{gain:$("singBlend").value/100});
    const pan=new StereoPannerNode(context,{pan:$("singPan").value/100}),limit=new WaveShaperNode(context,{curve}),meter=context.createAnalyser();
    mono.connect(voice).connect(limit).connect(pan).connect(out);limit.connect(meter);played?.connect(blend).connect(out);out.connect(context.destination);
    out.gain.setTargetAtTime(1,context.currentTime+.05,.15);
    run.booth={out,voice,blend,pan,limit,meter,samples:new Float32Array(1024),hot:0};
  }
  function hearing(wanted){
    if(run&&wanted)booth();
    else if(run?.booth){
      const {out}=run.booth,at=run.context.currentTime;run.booth=null;
      out.gain.cancelScheduledValues(at);out.gain.setTargetAtTime(0,at,.01);setTimeout(()=>out.disconnect(),120);
    }
    const button=$("singHear"),is=Boolean(run?.booth);
    button.setAttribute("aria-pressed",String(is));button.textContent="Hear yourself: "+(is?"on":"off");
    if(run)showDelay();
  }
  function howl(){
    const now=run.booth;now.meter.getFloatTimeDomainData(now.samples);
    let sum=0;for(const v of now.samples)sum+=v*v;
    now.hot=Math.sqrt(sum/now.samples.length)>.4?now.hot+1:0;
    if(now.hot>20){hearing(false);say("Hearing yourself was turned off: the microphone hears the loudspeaker and howls. Use headphones, or turn your voice down.")}
  }

  // ---- listening, fifty times a second
  function sync(){
    const now=globalThis.scSinging?.()||{lines:[],delay:0,melody:null};
    if(song!==current){if(song&&marks&&run)card();song=current;melody=null;marks=null;trace=[];rowsKey="";before=null;entries=[];own=singOwn()}
    const notes=now.melody?.unfit?null:now.melody;unclear=now.melody?.unfit===true;
    if(notes!==melody){melody=notes;marks=melody?new Int8Array(melody.hz.length).fill(-1):null;rowsKey=""}
    if(melody&&(rowsKey!==String(now.delay)||rows.of!==now.lines)){rowsKey=String(now.delay);rows=singLines(now.lines,now.delay,melody);rows.of=now.lines}
    $("singScore").hidden=!marks||!marks.some(mark=>mark>=0);
    lane.hidden=!run||!melody;nowText.hidden=!run;document.documentElement.toggleAttribute("data-sc-lane",!lane.hidden);
  }
  function listen(){
    if(!run)return;
    if(!current||!csrf){off();return}
    const {context,analyser,samples}=run,wall=performance.now()/1000;
    if(run.click){measure();return}
    if(context.state!=="running"||run.track.muted){tell("The microphone is silent");return}
    if(run.booth)howl();
    analyser.getFloatTimeDomainData(samples);
    const level=run.band(),at=position(),rate=video.playbackRate||1,late=delay().seconds;
    run.level=Math.max(level,run.level*.93);$("singLevel").value=Math.max(0,Math.min(1,1+Math.log10(run.level+1e-6)/3));
    run.noise=level<run.noise?level:Math.max(1e-5,run.noise*1.0008); // the quietest of the last while
    const moving=!video.paused&&!video.seeking&&video.readyState>2;
    if(run.songLevel)run.played.push([wall,moving&&!sounding().muted?run.songLevel()*video.volume:0]);
    while(run.played.length>75)run.played.shift();
    const played=run.played.reduce((most,one)=>Math.abs(one[0]-(wall-late))<.09?Math.max(most,one[1]):most,0);
    // The middle of what was just heard belongs to this moment of the song.
    const sung=at-rate*(late+samples.length/2/context.sampleRate),step=melody?Math.round(sung/melody.hop):-1;
    if(melody&&moving&&step>=0&&!melody.hz.slice(Math.max(0,step-20),step+21).some(hz=>hz!==0))run.leak.learn(level,played);
    const only=moving&&run.leak.only(level,played),unsure=moving&&played>.002&&run.leak.share()===null;
    const hz=only?0:karaokeVoice(samples,context.sampleRate,Math.max(SING_SMALLEST,run.noise*1.8))?.hz||0;
    if(moving&&!unsure&&marks&&step>=0&&step<marks.length)judge(step,hz,wall,rate);else before=null;
    const want=melody&&step>=0?singWanted(melody,step,hz,shift()):0;
    trace.push({t:sung,hz,want});while(trace.length>400||trace[0].t<sung-12||trace[0].t>sung+1)trace.shift();
    if(wall-run.shown>.16){run.shown=wall;describe(hz,want,only,moving,unsure,melody?.hz[step]<0)}
  }
  // The song's own key moves the melody; the singer's choice moves only what is wanted from the singer.
  const songKey=()=>globalThis.scSongKey||0,shift=()=>key+songKey();
  function judge(step,hz,wall,rate){
    // Steps between two looks belong to this look, unless the song jumped.
    const jumped=!before||step<before.step||step-before.step>Math.max(6,(wall-before.wall)*rate/melody.hop*1.5+3);
    if(jumped)marks.ahead=-1;
    own.add(hz,singWanted(melody,step,0,shift()));
    singMark(marks,melody,jumped?step:before.step+1,step,hz,shift(),own.cents());
    enter(step,hz);before={step,wall};
  }
  // When singing starts after a rest, how far from the melody's own start: rhythm, kept apart from pitch.
  function enter(step,hz){
    const t=step*melody.hop;
    if(!hz){quietSince=quietSince||t;return}
    const rested=quietSince&&t-quietSince>=.25;quietSince=0;
    if(!rested)return;
    for(let away=0;away<=Math.round(.5/melody.hop);away++)for(const k of [step-away,step+away]){
      if(melody.hz[k]>0&&!melody.hz.slice(Math.max(0,k-12),k).some(one=>one>0)){entries.push(t-k*melody.hop);return}
    }
  }
  function tell(text){if(nowText.textContent!==text)nowText.textContent=text}
  function describe(hz,want,only,moving,unsure,vague){
    const note=hz?karaokePitchNote(hz):null,name=note?note.note:"";
    if(only&&want)return tell("Mic on · only the loudspeaker is heard");
    if(unsure&&want)return tell("Listening to the room · the score starts after the next music without singing");
    if(!note)return tell(want?"Mic on · no clear note":"Mic on");
    if(!melody)return tell(name+" · "+singNoteWords(note.cents)+(unclear?" · the notes of this song are not clear enough, so no score":" · no melody for this song, so no score"));
    if(vague&&moving)return tell(name+" · the notes of this line are not clear, so it is not judged");
    if(!moving||!want)return tell(name+(moving?" · music":" · "+singNoteWords(note.cents)));
    const cents=singCents(hz,want);
    tell(name+" · "+(Math.abs(cents)<=300?singNoteWords(cents):cents>0?"too high ↑":"too low ↓"));
  }

  // ---- the lane: the melody comes from the right and is sung at the line
  const still=()=>document.documentElement.hasAttribute("data-sc-reduce-motion")||matchMedia("(prefers-reduced-motion: reduce)").matches;
  function draw(){
    if(!run)return;run.frame=requestAnimationFrame(draw);
    const wall=performance.now();if(lane.hidden||!melody||!lane.clientWidth||wall-(run.drawn||0)<30)return;run.drawn=wall;
    const scale=Math.min(2,devicePixelRatio||1),wide=Math.round(lane.clientWidth*scale),high=Math.round(lane.clientHeight*scale);
    if(lane.width!==wide||lane.height!==high){lane.width=wide;lane.height=high}
    if(!run.ink){const css=getComputedStyle(lane);run.ink={text:css.color,good:css.accentColor}}
    const g=lane.getContext("2d"),ink=run.ink,calm=still(),t=position(),seconds=lane.clientWidth<600?5:8;
    // With reduced motion the melody stands still and the line moves over it.
    const start=calm?Math.floor(t/seconds)*seconds:t-.3*seconds,x=at=>(at-start)/seconds*wide;
    const first=Math.max(0,Math.floor(start/melody.hop)),last=Math.min(melody.hz.length-1,Math.ceil((start+seconds)/melody.hop));
    const tone=hz=>12*Math.log2(hz/440)+69,moved=hz=>tone(hz)+songKey();
    let low=Infinity,top=-Infinity;for(let k=first;k<=last;k++)if(melody.hz[k]>0){const n=moved(melody.hz[k]);low=Math.min(low,n);top=Math.max(top,n)}
    if(low<=top){
      const spare=Math.max(3,(14-(top-low))/2),aim=[low-spare,top+spare];
      // The scale glides to a new range instead of jumping.
      run.range=run.range&&!calm?run.range.map((old,i)=>old+(aim[i]-old)*.12):aim;
    }
    const [from,to]=run.range||[50,64],y=n=>high-(n-from)/(to-from)*high,thick=Math.max(5*scale,Math.min(14*scale,high/(to-from)*.9));
    g.clearRect(0,0,wide,high);g.lineCap="round";g.lineJoin="round";
    const notes=(colour,alpha,wanted)=>{
      g.strokeStyle=colour;g.lineWidth=thick;g.globalAlpha=alpha;g.beginPath();let open=false;
      for(let k=first;k<=last;k++){
        open=open&&melody.hz[k]>0&&wanted(k)?(g.lineTo(x(k*melody.hop),y(moved(melody.hz[k]))),true):
          melody.hz[k]>0&&wanted(k)?(g.moveTo(x(k*melody.hop),y(moved(melody.hz[k]))),g.lineTo(x(k*melody.hop)+.1,y(moved(melody.hz[k]))),true):false;
      }
      g.stroke();
    };
    notes(ink.text,.34,()=>true);notes(ink.good,1,k=>marks[k]>=50);
    // The singer's own line, drawn in the octave of the melody.
    g.globalAlpha=1;g.strokeStyle=ink.text;g.lineWidth=2.5*scale;g.beginPath();let pen=null;
    for(const one of trace){
      if(!one.hz){pen=null;continue}
      const middle=one.want?tone(one.want)-key:(from+to)/2;let n=tone(one.hz)-key;n-=12*Math.round((n-middle)/12);
      if(!pen||one.t-pen.t>.1||Math.abs(n-pen.n)>4)g.moveTo(x(one.t),y(n));
      g.lineTo(x(one.t)+.1,y(n));pen={t:one.t,n};
    }
    g.stroke();
    g.globalAlpha=.8;g.fillStyle=ink.text;g.fillRect(Math.round(x(t)),0,Math.max(1,scale),high);g.globalAlpha=1;
  }

  // ---- the score
  const report=()=>marks&&melody?singScore(rows,marks,melody):{lines:[],percent:null};
  function rhythm(){
    if(entries.length<4)return "";
    const middle=[...entries].sort((a,b)=>a-b)[entries.length>>1];
    return Math.abs(middle)<.12?" You came in on time.":" You usually came in "+Math.abs(middle).toFixed(1)+" s "+(middle>0?"late.":"early.");
  }
  function card(){
    const now=report(),judged=now.lines.filter(line=>line.percent!==null);
    if(!judged.length)return;
    const best=judged.reduce((a,b)=>b.percent>a.percent?b:a);
    $("singCardName").textContent=song?.title||"This song";
    $("singCardScore").textContent=now.percent+" %";
    const off=Math.round(own.cents());
    $("singCardText").textContent=(now.percent?"of the points for singing in tune, in any octave."+rhythm():"The microphone heard no singing in tune.")+
      (Math.abs(off)>25?" On held notes you were about "+Math.abs(off)+" cents too "+(off>0?"high.":"low.")+(Math.abs(off)>80?" If you sing in another key, set it under Karaoke….":""):"");
    $("singCardLines").textContent=(2*judged.length<now.lines.length?"Only "+judged.length+" of "+now.lines.length+" lines were judged, so this is not a score for the whole song.":
      "Lines judged: "+judged.length+" of "+now.lines.length+".")+(melody?.unsure?" Left out because their notes are not clear in this recording: "+melody.unsure+".":"")+(best.percent?" Best line, "+best.percent+" %: “"+best.text+"”":"");
    $("singCard").hidden=false;
  }

  // ---- measuring the delay: clicks through the loudspeaker, heard by the microphone
  function clicks(rate=24000){
    const length=Math.round((CLICKS.at(-1)+1.2)*rate),view=new DataView(new ArrayBuffer(44+2*length)),text=(at,word)=>[...word].forEach((c,i)=>view.setUint8(at+i,c.charCodeAt(0)));
    text(0,"RIFF");view.setUint32(4,36+2*length,true);text(8,"WAVEfmt ");view.setUint32(16,16,true);view.setUint16(20,1,true);view.setUint16(22,1,true);
    view.setUint32(24,rate,true);view.setUint32(28,2*rate,true);view.setUint16(32,2,true);view.setUint16(34,16,true);text(36,"data");view.setUint32(40,2*length,true);
    for(const at of CLICKS)for(let i=0;i<rate*.02;i++)view.setInt16(44+2*(Math.round(at*rate)+i),26000*Math.sin(2*Math.PI*1500*i/rate)*Math.exp(-i/(rate*.006)),true);
    return URL.createObjectURL(new Blob([view],{type:"audio/wav"}));
  }
  async function begin(){
    if(!run||run.click)return;
    const mine=run,player=new Audio(clicks());
    if(!video.paused)video.pause();
    hearing(false);player.volume=video.volume||1;
    try{if(video.sinkId&&player.setSinkId)await player.setSinkId(video.sinkId);await player.play()}catch(_){say("The clicks could not be played.");return}
    if(run!==mine){player.pause();return}
    run.click={player,levels:[],times:[],last:run.context.currentTime,quiet:0,own:null};
    say("Listening for clicks. Hold the microphone near the loudspeaker, or to the headphones.");tell("Measuring the delay…");
  }
  // First the song's own way out (an audio element), then the way your voice takes (this sound graph).
  function measure(){
    const {click,analyser,samples,context}=run,{player}=click;
    analyser.getFloatTimeDomainData(samples);
    const now=context.currentTime,fresh=Math.min(samples.length,Math.round((now-click.last)*context.sampleRate)),block=Math.round(context.sampleRate/1000);
    const clock=click.own===null?player.currentTime:now-click.own;
    click.last=now;
    for(let i=samples.length-fresh;i+block<=samples.length;i+=block){
      let most=0;for(let j=i;j<i+block;j++)most=Math.max(most,Math.abs(samples[j]));
      const t=clock-(samples.length-i)/context.sampleRate;
      if(t<CLICKS[0]-.1)click.quiet=Math.max(click.quiet*.99,most);
      click.levels.push(most);click.times.push(t);
    }
    if(!(click.own===null&&player.ended)&&clock<CLICKS.at(-1)+1.1)return;
    const found=singDelay(CLICKS,singOnsets(click.levels,click.times,click.quiet));
    if(click.own===null){
      URL.revokeObjectURL(player.src);
      if(found===null){run.click=null;say("The clicks were not heard clearly. Turn the sound up, hold the microphone closer and measure again.");return}
      setDelay(found);click.levels=[];click.times=[];click.quiet=0;click.own=now;
      for(const at of CLICKS){const tone=new OscillatorNode(context,{frequency:1500}),gain=new GainNode(context,{gain:.7});tone.connect(gain).connect(context.destination);tone.start(now+at);tone.stop(now+at+.012)}
      return;
    }
    run.click=null;
    if(found!==null)keep({booths:{...kept.booths,[boothPair()]:found}});
    showDelay();say("Measured. It is kept for this microphone, and you can measure again at any time.");
  }

  mic.addEventListener("click",()=>{if(run||mic.textContent==="Cancel")off("The microphone is off.");else if(current&&csrf)void on();else say("Play a song first.")});
  $("singInput").addEventListener("change",()=>{keep({device:$("singInput").value});void on()});
  $("singChannel").addEventListener("change",()=>{if(run)wire()});
  $("singMeasure").addEventListener("click",()=>void begin());
  $("singSooner").addEventListener("click",()=>setDelay(delay().seconds-.02));
  $("singLater").addEventListener("click",()=>setDelay(delay().seconds+.02));
  const setKey=by=>{own=singOwn();key=Math.max(-6,Math.min(6,key+by));$("singKey").textContent=key?Math.abs(key)+(Math.abs(key)===1?" semitone ":" semitones ")+(key>0?"higher":"lower"):"Same key"};
  $("singLower").addEventListener("click",()=>setKey(-1));$("singHigher").addEventListener("click",()=>setKey(1));
  $("singHear").addEventListener("click",()=>{if(run){say("");hearing(!run.booth)}});
  const ease=(param,value)=>{if(param)param.setTargetAtTime(value,run.context.currentTime,.04)};
  $("singGain").addEventListener("input",()=>ease(run?.booth?.voice.gain,$("singGain").value/50));
  $("singPan").addEventListener("input",()=>ease(run?.booth?.pan.pan,$("singPan").value/100));
  $("singBlend").addEventListener("input",()=>ease(run?.booth?.blend.gain,$("singBlend").value/100));
  $("singBooth").addEventListener("change",async()=>{
    const wanted=$("singBooth").value;if(!run)return;
    try{await run.context.setSinkId(wanted==="default"?"":wanted);say("")}catch(_){say("Your voice cannot be played there. The song is not affected.");await devices()}
    if(run)showDelay();
  });
  $("singScore").addEventListener("click",card);
  $("singCardDone").addEventListener("click",()=>{$("singCard").hidden=true});
  $("singCard").addEventListener("click",event=>event.stopPropagation());
  if(secure){
    navigator.mediaDevices.addEventListener?.("devicechange",()=>void devices());
    document.addEventListener("visibilitychange",()=>{if(document.hidden&&(run||mic.textContent==="Cancel"))off("The microphone was turned off because this page was out of sight.")});
  }
  window.addEventListener("pagehide",()=>off());
  video.addEventListener("loadedmetadata",sync);
  const sounding=()=>globalThis.scSound?.element()||video;     // the film, or its sound in another key
  video.addEventListener("playing",hearSong);
  let inKey=0;
  document.addEventListener("sc-sound",()=>{hearSong();if(inKey!==songKey()){inKey=songKey();own=singOwn()}});
  // Back at the beginning is a new try.
  video.addEventListener("seeked",()=>{if(marks&&position()<1){marks.fill(-1);marks.ahead=-1;entries=[];before=null;own=singOwn()}});
  video.addEventListener("ended",()=>{sync();if(run&&marks)card()});
  setInterval(sync,250);
  globalThis.scSingReport=report;
})();
</script>
"""
