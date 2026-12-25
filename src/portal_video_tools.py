"""Video tab tools added in #9493: group navigation, view tools for this screen, capture, Cast looks.

Separate from ``portal_video_panel.SCRIPT`` (the settings mirror), which is unchanged. Rules:
- nothing here runs while the Video tab is hidden;
- view, loop and capture tools act only on the local player element and never write a setting;
- the Cast looks and "copy to the Cast" go through ``window.scSavePictureDefaults``, the same
  validated, owner-only save path the existing Reset uses, and only on a press;
- no state is kept except which groups are folded (per browser).
"""
from __future__ import annotations

from html import escape

import portal_video_guide as guide

STYLE = r"""<style>
#videoPanel .video-jump{position:sticky;top:0;z-index:2;display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);align-items:center;margin:0 0 var(--sc-space-sm);padding:var(--sc-space-xs) 0;background:var(--bg)}
#videoPanel .video-jump button{min-height:36px;padding:0 var(--sc-space-sm);border-radius:var(--sc-radius-pill);font-size:.8rem}
#videoPanel .video-jump input{flex:1 1 9rem;min-width:0;min-height:36px;margin:0}
#videoPanel .video-group{min-width:0;margin:0 0 var(--sc-space-sm);padding:var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card)}
#videoPanel .video-group>.video-group-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--sc-space-xs) var(--sc-space-sm);margin-bottom:var(--sc-space-xs)}
#videoPanel .video-group-head h3{margin:0;font-size:1rem}
#videoPanel .video-group-head p{flex:1 1 12rem;margin:0;color:var(--muted);font-size:.78rem}
#videoPanel .video-fold{min-height:32px;min-width:32px;padding:0 var(--sc-space-xs);font-size:.78rem}
#videoPanel .video-group[data-folded]>:not(.video-group-head){display:none}
#videoPanel .video-group .video-card,#videoPanel .video-group .video-adjustments{margin:0;padding:0;border:0;background:none}
#videoPanel .video-group .video-groups{columns:auto;margin:0}
#videoPanel [data-video-miss]{display:none}
#videoPanel .video-group .video-local-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,8.5rem),1fr))}
#videoPanel .video-kit{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8.5rem),1fr));gap:var(--sc-space-xs) var(--sc-space-sm);align-items:end;margin-top:var(--sc-space-xs)}
#videoPanel .video-kit label{display:grid;gap:2px;min-width:0;font-size:.82rem;font-weight:650}
#videoPanel .video-kit input,#videoPanel .video-kit select{width:100%;min-width:0;min-height:44px;margin:0;box-sizing:border-box}
#videoPanel .video-tools button[aria-pressed="true"]{border-color:var(--accent);color:var(--accent)}
#videoPanel .video-keys{margin-top:var(--sc-space-xs);font-size:.78rem;color:var(--muted)}
#videoPanel .video-keys kbd{padding:0 .3em;border:1px solid var(--line);border-radius:var(--sc-radius-sm);font:inherit}
#videoPanel h4{margin:var(--sc-space-sm) 0 var(--sc-space-xs);font-size:.86rem}
#videoPanel .video-monitor{display:grid;grid-template-columns:minmax(0,26rem) minmax(0,1fr);gap:var(--sc-space-sm);align-items:start;margin-bottom:var(--sc-space-xs)}
#videoPanel .video-monitor canvas{display:block;width:100%;height:auto;max-height:45vh;aspect-ratio:16/9;object-fit:contain;background:#000;border-radius:var(--sc-radius-sm)}
#videoPanel .video-monitor p{margin:0 0 var(--sc-space-xs);color:var(--muted);font-size:.78rem}
@media(max-width:48rem){#videoPanel .video-monitor{grid-template-columns:minmax(0,1fr)}}
#localPreview{position:relative}
#videoGuideOverlay{position:absolute;pointer-events:none;z-index:1}
#videoGuideOverlay[data-guide="thirds"]{background:linear-gradient(to right,transparent calc(33.33% - 1px),rgba(255,255,255,.7) 33.33%,transparent calc(33.33% + 1px),transparent calc(66.66% - 1px),rgba(255,255,255,.7) 66.66%,transparent calc(66.66% + 1px)),linear-gradient(to bottom,transparent calc(33.33% - 1px),rgba(255,255,255,.7) 33.33%,transparent calc(33.33% + 1px),transparent calc(66.66% - 1px),rgba(255,255,255,.7) 66.66%,transparent calc(66.66% + 1px))}
#videoGuideOverlay[data-guide="centre"]{background:linear-gradient(to right,transparent calc(50% - 1px),rgba(255,255,255,.75) 50%,transparent calc(50% + 1px)),linear-gradient(to bottom,transparent calc(50% - 1px),rgba(255,255,255,.75) 50%,transparent calc(50% + 1px))}
#videoGuideOverlay[data-guide="safe"]{background:linear-gradient(rgba(255,255,255,.75),rgba(255,255,255,.75)) 50% 5%/90% 1px no-repeat,linear-gradient(rgba(255,255,255,.75),rgba(255,255,255,.75)) 50% 95%/90% 1px no-repeat,linear-gradient(rgba(255,255,255,.75),rgba(255,255,255,.75)) 5% 50%/1px 90% no-repeat,linear-gradient(rgba(255,255,255,.75),rgba(255,255,255,.75)) 95% 50%/1px 90% no-repeat}
@media(max-width:36rem){#videoPanel .video-jump{position:static}}
</style>"""

T = guide.tip
JUMP_TIP = "Jump to this group of video controls."


def jump_html() -> str:
    chips = "".join(
        f'<button type="button" class="secondary" data-video-jump="{gid}" title="{escape(blurb, quote=True)}">{escape(title)}</button>'
        for gid, title, blurb in guide.GROUPS)
    return ('<div class="video-jump" role="group" aria-label="Video groups">' + chips +
            '<input id="videoFilter" type="search" autocomplete="off" aria-label="Filter video controls" '
            'placeholder="Filter controls, for example bars, speed, sharpen" '
            'title="Type a word to show only the controls that mention it, in their name or their help. '
            'Use it when you know what you want but not which group it is in.">'
            '<small id="videoFilterStatus" class="video-status" role="status" aria-live="polite"></small></div>')


def group_open(gid: str, heading_id: str = "") -> str:
    title, blurb = next((t, b) for g, t, b in guide.GROUPS if g == gid)
    hid = heading_id or gid + "Heading"
    return (f'<section class="video-group" id="{gid}" aria-labelledby="{hid}"><div class="video-group-head">'
            f'<h3 id="{hid}">{escape(title)}</h3><p>{escape(blurb)}</p>'
            f'<button type="button" class="secondary video-fold" data-video-fold="{gid}" aria-expanded="true" '
            f'aria-controls="{gid}" title="Fold this group away to keep the tab short, or open it again. '
            f'Your choice is remembered in this browser.">Fold</button></div>')


def _button(bid: str, text: str, tip: str, attrs: str = "") -> str:
    return (f'<button id="{bid}" type="button" class="secondary" disabled {attrs} '
            f'title="{escape(tip, quote=True)}">{escape(text)}</button>')


def monitor_html() -> str:
    """A live preview of the local film inside the tab, with play and a before-and-after split."""
    return (
        '<div class="video-monitor"><canvas id="videoMonitor" width="640" height="360" role="img" '
        'aria-label="Preview of the film playing on this device, with your picture changes"></canvas><div>'
        '<p id="videoMonitorHint">The film playing on this device appears here, so you can see every change as you make it. '
        'Start Play Locally in Live first.</p><div class="video-tools" aria-label="Preview controls">'
        + _button("videoMonitorPlay", "Play or pause", T("Plays or pauses the film on this device.",
                  "you want to freeze a frame while you adjust the picture, then carry on."))
        + _button("videoSplit", "Before and after", T(
            "Splits the preview down the middle: the untouched picture on the left, your changes on the right.",
            "you want to compare a look against the original while the film keeps playing."), 'aria-pressed="false"')
        + '</div></div></div>')


def view_tools_html() -> str:
    """Zoom, pan, mirror, flip, turn, guides and compare: this screen only."""
    def slider(sid, label, low, high, step, value, tip):
        return (f'<label for="{sid}">{label}<input id="{sid}" type="range" min="{low}" max="{high}" step="{step}" '
                f'value="{value}" data-video-view disabled title="{escape(tip, quote=True)}"></label>')
    return (
        '<h4>Look closer</h4><div class="video-kit">'
        + slider("videoZoom", "Zoom", "1", "4", "0.1", "1",
                 T("Magnifies the picture on this device up to four times.",
                   "you want to read a sign, a scoreboard or small on-screen text.",
                   "the picture is turned; zoom is off while it is on its side."))
        + slider("videoPanX", "Move left or right", "-100", "100", "1", "0",
                 T("Slides the zoomed picture sideways.", "the detail you zoomed in on is off to one side."))
        + slider("videoPanY", "Move up or down", "-100", "100", "1", "0",
                 T("Slides the zoomed picture up or down.", "the detail you zoomed in on is near the top or bottom."))
        + '<label for="videoTurn">Turn<select id="videoTurn" data-video-view disabled title="'
        + escape(T("Turns the picture on this device in quarter turns.",
                   "a phone clip plays sideways and you only want to fix it here, at once, without converting it.",
                   "the TV shows it sideways too; use Video rotation under Shape and orientation for that."), quote=True)
        + '"><option value="0">Upright</option><option value="90">Quarter turn right</option>'
          '<option value="180">Upside down</option><option value="270">Quarter turn left</option></select></label>'
        + '<label for="videoGuides">Framing guides<select id="videoGuides" data-video-view disabled title="'
        + escape(T("Draws thin guide lines over the picture on this device.",
                   "you are checking whether a shot is level or centred, where automatic cropping will cut, "
                   "or whether titles sit inside the safe area of an older TV."), quote=True)
        + '"><option value="off">Off</option><option value="thirds">Rule of thirds</option>'
          '<option value="centre">Centre cross</option><option value="safe">Title safe area</option></select></label></div>'
        '<div class="video-tools" aria-label="View tools for this screen">'
        + _button("videoMirror", "Mirror", T("Swaps left and right on this device.",
                  "you are copying a dance or exercise video and want it to move like a mirror, "
                  "or a clip was filmed with a front camera and the writing is backwards."), 'aria-pressed="false"')
        + _button("videoFlip", "Flip", T("Swaps top and bottom on this device.",
                  "a clip was recorded upside down, or a projector is mounted on the ceiling."), 'aria-pressed="false"')
        + _button("videoCompare", "Hold to see original", T("While you hold it, shows the untouched picture: no colour look, zoom or turn.",
                  "you want to judge whether your changes really improved the picture."))
        + _button("videoViewReset", "Reset view", T("Puts zoom, position, mirror, flip, turn and guides back to normal.",
                  "you have finished looking closely. Colour is not changed; use Reset local picture for that."))
        + '</div>')


def capture_tools_html() -> str:
    """A to B loop, save a frame, timecode, picture-in-picture, full screen: this screen only."""
    return (
        '<h4>Loop, capture and windows</h4><div class="video-tools" aria-label="Loop and capture on this device">'
        + _button("videoLoopA", "Loop from here", T("Marks the start of a loop at the current moment.",
                  "you want to repeat a passage: a guitar riff, a line in another language, a dance step."))
        + _button("videoLoopB", "Loop to here", T("Marks the end of the loop; playback then repeats between the two marks on this device.",
                  "you have marked a start and reached the end of the passage."))
        + _button("videoLoopClear", "Stop loop", T("Removes both loop marks so the film plays on.",
                  "you have finished practising the passage."))
        + _button("videoSnapshot", "Save this frame", T("Saves the picture you see now as an image file on this device, at the film's full size.",
                  "you want a still for a message, a thumbnail, or to remember a recipe, map or slide. "
                  "Step frame by frame first to pick a sharp one."))
        + _button("videoCopyTime", "Copy the time", T("Copies the current position, such as 1:02:15.4, to the clipboard.",
                  "you want to tell someone exactly where a scene is, or note where you stopped."))
        + _button("videoPip", "Small floating window", T("Plays the film in a small window that stays on top while you use other pages and apps.",
                  "you want to keep watching while you look something up."))
        + _button("videoFull", "Full screen", T("Fills this device's screen with the film; press Escape to leave.",
                  "you are watching here and want nothing else on screen."))
        + '</div><small id="videoToolsStatus" class="video-state" role="status" aria-live="polite"></small>'
        '<p class="video-keys">With the film on this device selected: <kbd>Space</kbd> play or pause, '
        '<kbd>←</kbd> <kbd>→</kbd> ten seconds, <kbd>,</kbd> <kbd>.</kbd> one frame, <kbd>0</kbd> to <kbd>9</kbd> jump '
        'to tenths, <kbd>M</kbd> mute, <kbd>F</kbd> full screen.</p>')


CAST_LOOKS = (
    ("neutral", "Original", "Sends the untouched picture to the TV: every colour value back to the source.",
     "a look was left on from last time and tonight's film looks wrong."),
    ("cinema", "Cinema", "A little less colour and a little more contrast on the TV.", "you watch a film with the lights down."),
    ("vivid", "Vivid", "More colour and contrast on the TV.", "cartoons, sport or faded old footage look dull."),
    ("night", "Night", "A darker, softer picture on the TV.", "a bright TV is tiring late at night."),
    ("mono", "Mono", "Black and white on the TV.", "you want a classic look for an old film."),
)


def cast_looks_html() -> str:
    looks = "".join(_button(f"videoCastLook-{key}", label, T(what, use), f'data-video-cast-look="{key}"')
                    for key, label, what, use in CAST_LOOKS)
    return ('<div class="video-tools" aria-label="Looks for the Cast">' + looks
            + _button("videoCastFromScreen", "Use this screen's look", T(
                "Copies the brightness, contrast, colour and hue you set for this device to the Cast.",
                "you tuned the picture by eye on this screen and want the TV to match."))
            + _button("videoScreenFromCast", "Preview the Cast look here", T(
                "Copies the Cast's brightness, contrast, colour and hue to this device's picture.",
                "you want to see roughly what the TV is being sent without walking to it."))
            + '</div>')


SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),panel=get("videoPanel"),dash=get("dashboard");
  if(!panel||!dash)return;
  const video=get("localPreviewVideo"),status=get("videoToolsStatus");
  const shown=()=>dash.getAttribute("data-room-blade")==="videoPanel";
  const ready=()=>shown()&&!!video&&!video.hidden&&video.videoWidth>0&&!video.error;
  const say=text=>{if(status&&status.textContent!==text)status.textContent=text};
  const flag=(node,name,value)=>{if(node&&node[name]!==value)node[name]=value};
  const fire=(node,type)=>node.dispatchEvent(new Event(type,{bubbles:true}));
  const clock=t=>{
    if(!Number.isFinite(t)||t<0)return "";
    const h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=(t%60).toFixed(1).padStart(4,"0");
    return (h?h+":"+String(m).padStart(2,"0"):String(m))+":"+s;
  };

  // ---- groups: jump, fold, filter ----
  const groups=[...panel.querySelectorAll(".video-group")];
  let folded=[];
  try{folded=JSON.parse(localStorage.getItem("sc.video.folded")||"[]")}catch(_error){folded=[]}
  if(!Array.isArray(folded))folded=[];
  function paintFolds(){
    for(const group of groups){
      const closed=folded.includes(group.id),button=group.querySelector(".video-fold");
      if(closed)group.setAttribute("data-folded","");else group.removeAttribute("data-folded");
      if(button){button.setAttribute("aria-expanded",String(!closed));button.textContent=closed?"Open":"Fold"}
    }
  }
  function setFolded(id,closed){
    folded=folded.filter(item=>item!==id);
    if(closed)folded.push(id);
    try{localStorage.setItem("sc.video.folded",JSON.stringify(folded))}catch(_error){/* remembered for this visit only */}
    paintFolds();
  }
  for(const button of panel.querySelectorAll("[data-video-fold]"))
    button.addEventListener("click",()=>setFolded(button.dataset.videoFold,!folded.includes(button.dataset.videoFold)));
  for(const chip of panel.querySelectorAll("[data-video-jump]"))chip.addEventListener("click",()=>{
    const group=get(chip.dataset.videoJump);
    if(!group)return;
    setFolded(group.id,false);
    group.scrollIntoView?.({block:"start",behavior:"smooth"});
    group.querySelector("h3")?.focus?.({preventScroll:true});
  });
  const filter=get("videoFilter"),filterStatus=get("videoFilterStatus");
  function words(node){
    let text=node.textContent||"";
    for(const item of node.querySelectorAll("[title]"))text+=" "+item.getAttribute("title");
    return text.toLowerCase();
  }
  function applyFilter(){
    const query=(filter.value||"").trim().toLowerCase();
    let hits=0;
    for(const group of groups){
      let any=false;
      for(const row of group.querySelectorAll(".video-row,.video-adjustment,.video-kit>label,.video-local-grid>label,.video-tools>button,.video-signal>span")){
        const match=!query||words(row).includes(query);
        if(match){row.removeAttribute("data-video-miss");any=true;if(query)hits++}else row.setAttribute("data-video-miss","");
      }
      if(query&&!any)group.setAttribute("data-video-miss","");else group.removeAttribute("data-video-miss");
      if(query&&any)group.removeAttribute("data-folded");
    }
    if(!query)paintFolds();
    if(filterStatus)filterStatus.textContent=!query?"":hits?hits+(hits===1?" control":" controls"):"Nothing matches. Try another word.";
  }
  filter?.addEventListener("input",applyFilter);
  paintFolds();

  // ---- view on this screen: zoom, pan, mirror, flip, turn, guides ----
  const zoom=get("videoZoom"),panX=get("videoPanX"),panY=get("videoPanY"),turn=get("videoTurn"),guides=get("videoGuides");
  const mirror=get("videoMirror"),flip=get("videoFlip"),compare=get("videoCompare"),viewReset=get("videoViewReset");
  const view={zoom:1,x:0,y:0,mirror:false,flip:false,turn:0,guide:"off"};
  let comparing=null,overlay=null;
  const num=(node,low,high,fallback)=>{const v=Number(node?.value);return Number.isFinite(v)&&v>=low&&v<=high?v:fallback};
  function applyView(){
    if(!video||comparing)return;
    const turned=view.turn===90||view.turn===270;
    const s=turned?1:view.zoom,mx=view.mirror?-1:1,my=view.flip?-1:1;
    if(s===1&&mx===1&&my===1&&!view.turn){video.style.transform="";video.style.clipPath=""}
    else if(view.turn){
      const w=video.offsetWidth,h=video.offsetHeight,k=turned&&w>0&&h>0?Math.min(w/h,h/w):1;
      video.style.transform="rotate("+view.turn+"deg) scale("+(k*mx)+","+(k*my)+")";video.style.clipPath="";
    }else{
      const reach=0.5-0.5/s,tx=-reach*view.x/100*mx,ty=-reach*view.y/100*my;
      video.style.transform="scale("+(s*mx)+","+(s*my)+") translate("+(tx*100).toFixed(3)+"%,"+(ty*100).toFixed(3)+"%)";
      const left=(0.5-tx-0.5/s)*100,top=(0.5-ty-0.5/s)*100,right=100-(0.5-tx+0.5/s)*100,bottom=100-(0.5-ty+0.5/s)*100;
      video.style.clipPath=s>1?"inset("+top.toFixed(3)+"% "+right.toFixed(3)+"% "+bottom.toFixed(3)+"% "+left.toFixed(3)+"%)":"";
    }
    placeGuide();kick();
  }
  // ---- preview monitor: the film is on the Live tab, so draw it here with the same changes ----
  const canvas=get("videoMonitor"),hint=get("videoMonitorHint"),monitorPlay=get("videoMonitorPlay"),split=get("videoSplit");
  const ctx=canvas&&canvas.getContext?canvas.getContext("2d"):null;
  let raf=0,splitOn=false,sized="";
  const splitSlider=get("videoSplitAt");
  const splitAt=()=>{const v=Number(splitSlider?.value);return Number.isFinite(v)&&v>=10&&v<=90?v/100:0.5};
  splitSlider?.addEventListener("input",()=>kick());
  function drawFrame(filter,changed,from,to){
    const W=canvas.width,H=canvas.height;
    ctx.save();ctx.beginPath();ctx.rect(from*W,0,(to-from)*W,H);ctx.clip();
    if("filter" in ctx)ctx.filter=filter||"none";
    ctx.translate(W/2,H/2);
    if(changed){
      const turned=view.turn===90||view.turn===270,s=turned?1:view.zoom,mx=view.mirror?-1:1,my=view.flip?-1:1;
      const k=turned?Math.min(W/H,H/W):1,reach=0.5-0.5/s;
      if(view.turn)ctx.rotate(view.turn*Math.PI/180);
      ctx.scale(s*k*mx,s*k*my);ctx.translate(-reach*view.x/100*mx*W,-reach*view.y/100*my*H);
    }
    ctx.drawImage(video,-W/2,-H/2,W,H);ctx.restore();
  }
  function drawGuides(){
    const W=canvas.width,H=canvas.height,line=(x1,y1,x2,y2)=>{ctx.beginPath();ctx.moveTo(x1*W,y1*H);ctx.lineTo(x2*W,y2*H);ctx.stroke()};
    ctx.save();ctx.strokeStyle="rgba(255,255,255,.75)";ctx.lineWidth=Math.max(1,W/640);
    if(view.guide==="thirds")for(const t of [1/3,2/3]){line(t,0,t,1);line(0,t,1,t)}
    else if(view.guide==="centre"){line(.5,0,.5,1);line(0,.5,1,.5)}
    else if(view.guide==="safe")ctx.strokeRect(.05*W,.05*H,.9*W,.9*H);
    if(splitOn){ctx.strokeStyle="rgba(255,255,255,.9)";line(splitAt(),0,splitAt(),1)}
    ctx.restore();
  }
  function draw(){
    raf=0;
    if(!ctx||!ready())return;
    const size=video.videoWidth+"x"+video.videoHeight;
    if(size!==sized){sized=size;canvas.width=Math.min(960,video.videoWidth);canvas.height=Math.round(canvas.width*video.videoHeight/video.videoWidth)}
    ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,canvas.width,canvas.height);
    const look=comparing?comparing.filter:video.style.filter;
    try{
      if(comparing)drawFrame("none",false,0,1);
      else if(splitOn){drawFrame("none",false,0,splitAt());drawFrame(look,true,splitAt(),1)}
      else drawFrame(look,true,0,1);
      drawGuides();
      window.scVideoMonitorOverlay?.(ctx,canvas);   // clipping stripes from portal_video_scopes
    }catch(_error){/* a frame that cannot be drawn is skipped */}
    if(!video.paused&&!video.ended)kick();
  }
  function kick(){if(!raf&&ctx&&ready())raf=requestAnimationFrame(draw)}
  monitorPlay?.addEventListener("click",()=>{
    if(!ready())return;
    if(video.paused)void video.play().catch(()=>say("This device would not start the film."));else video.pause();
  });
  split?.addEventListener("click",()=>{if(!ready())return;splitOn=!splitOn;split.setAttribute("aria-pressed",String(splitOn));kick()});
  function placeGuide(){
    if(view.guide==="off"||!video||video.hidden||!video.parentElement){if(overlay)overlay.hidden=true;return}
    if(!overlay){overlay=document.createElement("div");overlay.id="videoGuideOverlay";overlay.setAttribute("aria-hidden","true");video.parentElement.append(overlay)}
    overlay.hidden=false;overlay.setAttribute("data-guide",view.guide);
    overlay.style.left=video.offsetLeft+"px";overlay.style.top=video.offsetTop+"px";
    overlay.style.width=video.offsetWidth+"px";overlay.style.height=video.offsetHeight+"px";
  }
  function readView(){
    view.zoom=num(zoom,1,4,1);view.x=num(panX,-100,100,0);view.y=num(panY,-100,100,0);
    view.turn=[0,90,180,270].includes(Number(turn?.value))?Number(turn.value):0;
    view.guide=["off","thirds","centre","safe"].includes(guides?.value)?guides.value:"off";
    applyView();sync();
  }
  function resetView(){
    Object.assign(view,{zoom:1,x:0,y:0,mirror:false,flip:false,turn:0,guide:"off"});
    if(zoom)zoom.value="1";if(panX)panX.value="0";if(panY)panY.value="0";if(turn)turn.value="0";if(guides)guides.value="off";
    applyView();sync();
  }
  for(const node of [zoom,panX,panY])node?.addEventListener("input",()=>{if(ready())readView()});
  for(const node of [turn,guides])node?.addEventListener("change",()=>{if(ready())readView()});
  mirror?.addEventListener("click",()=>{if(!ready())return;view.mirror=!view.mirror;applyView();sync()});
  flip?.addEventListener("click",()=>{if(!ready())return;view.flip=!view.flip;applyView();sync()});
  viewReset?.addEventListener("click",()=>{if(ready())resetView()});
  function holdStart(){
    if(!ready()||comparing)return;
    comparing={filter:video.style.filter,transform:video.style.transform,clip:video.style.clipPath};
    video.style.filter="";video.style.transform="";video.style.clipPath="";say("Showing the original picture.");kick();
  }
  function holdEnd(){
    if(!comparing)return;
    video.style.filter=comparing.filter;video.style.transform=comparing.transform;video.style.clipPath=comparing.clip;
    comparing=null;say("");kick();
  }
  if(compare){
    compare.addEventListener("pointerdown",holdStart);
    for(const name of ["pointerup","pointerleave","pointercancel","blur"])compare.addEventListener(name,holdEnd);
    compare.addEventListener("keydown",event=>{if((event.key===" "||event.key==="Enter")&&!event.repeat)holdStart()});
    compare.addEventListener("keyup",holdEnd);
  }

  // ---- loop, capture, windows ----
  const loopA=get("videoLoopA"),loopB=get("videoLoopB"),loopClear=get("videoLoopClear");
  const snapshot=get("videoSnapshot"),copyTime=get("videoCopyTime"),pip=get("videoPip"),full=get("videoFull");
  const loop={a:null,b:null};
  function loopText(){
    return loop.a===null?"":loop.b===null?"Loop starts at "+clock(loop.a)+". Play on, then press Loop to here."
      :"Repeating "+clock(loop.a)+" to "+clock(loop.b)+" on this device.";
  }
  loopA?.addEventListener("click",()=>{if(!ready())return;loop.a=video.currentTime;loop.b=null;say(loopText());sync()});
  loopB?.addEventListener("click",()=>{
    if(!ready()||loop.a===null)return;
    if(!(video.currentTime>loop.a+0.2)){say("The end of a loop must come after its start.");return}
    loop.b=video.currentTime;video.currentTime=loop.a;say(loopText());sync();
  });
  loopClear?.addEventListener("click",()=>{loop.a=loop.b=null;say("");sync()});
  snapshot?.addEventListener("click",()=>{
    if(!ready())return;
    try{
      const canvas=document.createElement("canvas");
      canvas.width=video.videoWidth;canvas.height=video.videoHeight;
      canvas.getContext("2d").drawImage(video,0,0);
      canvas.toBlob(blob=>{
        if(!blob){say("This frame could not be saved.");return}
        const link=document.createElement("a"),url=URL.createObjectURL(blob);
        link.href=url;link.download="SmoothCast frame "+clock(video.currentTime).replace(/:/g,"-")+".png";
        document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
        say("Saved the frame at "+clock(video.currentTime)+" to this device.");
      },"image/png");
    }catch(_error){say("This frame could not be saved.")}
  });
  copyTime?.addEventListener("click",async ()=>{
    if(!ready())return;
    const text=clock(video.currentTime);
    try{await navigator.clipboard.writeText(text);say("Copied "+text+".")}catch(_error){say("The time is "+text+".")}
  });
  pip?.addEventListener("click",()=>{
    if(!ready())return;
    try{
      if(document.pictureInPictureElement)void document.exitPictureInPicture().catch(()=>{});
      else void video.requestPictureInPicture().catch(()=>say("This browser would not open a floating window."));
    }catch(_error){say("This browser has no floating window.")}
  });
  full?.addEventListener("click",()=>{
    if(!ready())return;
    try{void (video.requestFullscreen||video.webkitRequestFullscreen).call(video)?.catch?.(()=>{})}
    catch(_error){say("This browser would not go full screen.")}
  });

  // ---- Cast looks: the existing validated, owner-only save path, only on a press ----
  const names=["Brightness","Contrast","Saturation","Hue"],keys=["picture_brightness","picture_contrast","picture_saturation","picture_hue"];
  const presets={neutral:[0,1,1,0],cinema:[0,1.1,0.9,0],vivid:[0.05,1.1,1.2,0],night:[-0.1,0.9,0.9,0],mono:[0,1,0,0]};
  const castLooks=[...panel.querySelectorAll("[data-video-cast-look]")];
  const fromScreen=get("videoCastFromScreen"),fromCast=get("videoScreenFromCast");
  const hostBox=get("hostSettingsControls");
  let saving=false;
  const hostInput=key=>get("hostSetting-"+key);
  const canCast=()=>shown()&&!saving&&!!hostBox&&!hostBox.hidden&&typeof window.scSavePictureDefaults==="function"&&
    keys.every(key=>{const input=hostInput(key);return !!input&&!input.disabled&&!!input.dataset.bound});
  async function saveCast(values,done){
    if(!canCast())return;
    saving=true;sync();
    try{
      const ok=await window.scSavePictureDefaults(keys.map((key,i)=>[key,String(values[i])]));
      say(ok?done:"The Cast picture could not be changed. Check Settings and try again.");
    }catch(error){say("The Cast picture could not be changed: "+String(error.message||error))}
    finally{saving=false;sync();window.scVideoTabSync?.()}
  }
  for(const button of castLooks)button.addEventListener("click",()=>{
    const values=presets[button.dataset.videoCastLook];
    if(values)void saveCast(values,button.textContent+" look set for the Cast.");
  });
  const localInput=name=>get("localPicture"+name);
  fromScreen?.addEventListener("click",()=>{
    if(!ready())return;
    const values=names.map(name=>Number(localInput(name)?.value));
    if(values.every(Number.isFinite))void saveCast(values,"The Cast now uses this screen's look.");
  });
  fromCast?.addEventListener("click",()=>{
    if(!ready())return;
    const values=keys.map(key=>hostInput(key)?.value);
    if(values.some(value=>value===undefined||value===""||!Number.isFinite(Number(value))))return;
    names.forEach((name,i)=>{const input=localInput(name);if(input&&!input.disabled){input.value=String(values[i]);fire(input,"input")}});
    say("This screen now previews the Cast look.");window.scVideoTabSync?.();
  });

  // ---- keep buttons honest ----
  let queued=false;
  function sync(){
    const on=ready(),turned=view.turn===90||view.turn===270;
    for(const node of [turn,guides,mirror,flip,compare,viewReset,loopA,snapshot,copyTime,monitorPlay,split])flag(node,"disabled",!on);
    if(hint)hint.hidden=on;
    if(monitorPlay&&on)monitorPlay.textContent=video.paused?"Play":"Pause";
    if(!on&&ctx&&sized){sized="";ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,canvas.width,canvas.height)}
    kick();
    flag(zoom,"disabled",!on||turned);flag(panX,"disabled",!on||turned||view.zoom<=1);flag(panY,"disabled",!on||turned||view.zoom<=1);
    flag(loopB,"disabled",!on||loop.a===null);flag(loopClear,"disabled",loop.a===null);
    flag(pip,"disabled",!on||!document.pictureInPictureEnabled||typeof video.requestPictureInPicture!=="function");
    flag(full,"disabled",!on||!(video.requestFullscreen||video.webkitRequestFullscreen));
    mirror?.setAttribute("aria-pressed",String(view.mirror));flip?.setAttribute("aria-pressed",String(view.flip));
    const cast=canCast();
    for(const button of castLooks)flag(button,"disabled",!cast);
    flag(fromScreen,"disabled",!cast||!on);
    flag(fromCast,"disabled",!on||!keys.every(key=>hostInput(key)&&hostInput(key).value!==""));
    if(on)placeGuide();
  }
  function request(){
    if(queued||!shown())return;
    queued=true;requestAnimationFrame(()=>{queued=false;if(shown())sync()});
  }
  if(video){
    video.addEventListener("timeupdate",()=>{
      if(loop.a!==null&&loop.b!==null&&video.currentTime>=loop.b)video.currentTime=loop.a;
    });
    video.addEventListener("emptied",()=>{loop.a=loop.b=null;holdEnd();resetView();say("")});
    for(const name of ["loadedmetadata","loadeddata","resize","error","playing","pause","seeked","emptied"])video.addEventListener(name,request);
    const picture=get("localPicture");
    if(picture){picture.addEventListener("input",()=>kick(),true);picture.addEventListener("change",()=>kick(),true)}
  }
  if(typeof MutationObserver==="function"){
    const watch=new MutationObserver(request);
    watch.observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
    for(const node of [video,hostBox])if(node)watch.observe(node,{attributes:true,attributeFilter:["hidden","disabled"],subtree:true});
  }
  if(hostBox){hostBox.addEventListener("input",request,true);hostBox.addEventListener("change",request,true)}
  // A turned picture is scaled to its box; measure again once the film is visible (it lives on the Live tab).
  const refit=()=>requestAnimationFrame(()=>{if(view.turn&&video&&video.offsetWidth>0)applyView()});
  if(typeof MutationObserver==="function")new MutationObserver(refit).observe(dash,{attributes:true,attributeFilter:["data-room-blade"]});
  addEventListener("resize",()=>{request();refit()});
  request();
})();
</script>"""
