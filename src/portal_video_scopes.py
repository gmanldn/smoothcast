"""Video tab scopes, marks and tune-by-measurement for the picture on this device (#9518).

Reads pixels of the local film through a small off-screen canvas. Rules, as for the other
Video tools: nothing runs while the Video tab is hidden or no film is playing here; nothing
is sent; the only things changed are this device's own picture sliders, and only on a press
of "Tune this screen". The Cast is never touched.
"""
from __future__ import annotations

from html import escape

import portal_video_guide as guide

T = guide.tip

STYLE = r"""<style>
#videoPanel .video-scopes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr));gap:var(--sc-space-sm);margin-top:var(--sc-space-xs)}
#videoPanel .video-scopes figure{margin:0;min-width:0}
#videoPanel .video-scopes figcaption{font-size:.72rem;font-weight:650;color:var(--muted);letter-spacing:.04em;text-transform:uppercase}
#videoPanel .video-scopes canvas{display:block;width:100%;height:8.5rem;border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:#0b0f14}
#videoPanel .video-marks{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);margin-top:var(--sc-space-xs)}
#videoPanel .video-marks button{display:grid;gap:2px;justify-items:center;min-height:0;padding:4px;font-size:.74rem}
#videoPanel .video-marks canvas{display:block;width:96px;height:54px;border-radius:var(--sc-radius-sm)}
#videoPanel .video-probe{display:inline-flex;align-items:center;gap:var(--sc-space-xs);font-size:.78rem;color:var(--muted);font-variant-numeric:tabular-nums}
#videoPanel .video-probe i{display:inline-block;width:1.1rem;height:1.1rem;border:1px solid var(--line);border-radius:var(--sc-radius-sm)}
#videoPanel #videoMonitor{cursor:crosshair}
#videoPanel label[for=videoSplitAt]{max-width:26rem}
</style>"""


def _button(bid: str, text: str, tip: str, attrs: str = "") -> str:
    return (f'<button id="{bid}" type="button" class="secondary" disabled {attrs} '
            f'title="{escape(tip, quote=True)}">{escape(text)}</button>')


def _signal(label: str, element: str, what: str, use: str) -> str:
    return f'<span title="{escape(T(what, use), quote=True)}">{label} <strong id="{element}">–</strong></span>'


def _scope(cid: str, caption: str, label: str, what: str, use: str) -> str:
    return (f'<figure title="{escape(T(what, use), quote=True)}"><figcaption>{caption}</figcaption>'
            f'<canvas id="{cid}" width="256" height="136" role="img" aria-label="{label}"></canvas></figure>')


def monitor_extras_html() -> str:
    """Controls that sit beside the preview: divider position, clipping stripes, probe, save as seen."""
    return (
        '<div class="video-kit"><label for="videoSplitAt">Before and after divider'
        '<input id="videoSplitAt" type="range" min="10" max="90" step="1" value="50" disabled title="'
        + escape(T("Moves the line between the untouched picture and your changes.",
                   "the part you care about, a face or the sky, is not in the middle."), quote=True)
        + '"></label></div><div class="video-tools" aria-label="Preview checks">'
        + _button("videoZebra", "Clipping stripes", T(
            "Paints stripes over parts of the preview that are pure white or pure black, where detail is lost.",
            "you are raising brightness or contrast and want to stop just before faces or skies burn out."), 'aria-pressed="false"')
        + _button("videoSaveSeen", "Save what I see", T(
            "Saves the preview as an image file exactly as shown: with your look, zoom, turn and guides.",
            "you want a still that includes your adjustments. Save this frame, under Inspect and capture, keeps the untouched original."))
        + '<span class="video-probe" id="videoProbe" title="'
        + escape(T("Click anywhere on the preview to read the colour at that point.",
                   "you want to know whether a white shirt is really white, or note an exact colour."), quote=True)
        + '"><i id="videoProbeSwatch"></i><span id="videoProbeText">Click the preview to read a colour.</span></span></div>')


def scopes_html() -> str:
    return (
        '<h4>Measure the picture</h4><div class="video-tools" aria-label="Picture scopes">'
        + _button("videoScopesToggle", "Show scopes", T(
            "Starts or stops three live graphs of the picture on this device, measured with your look applied.",
            "you want to set brightness, contrast and colour by measurement instead of by eye."), 'aria-pressed="false"')
        + _button("videoAutoTune", "Tune this screen", T(
            "Measures the untouched picture and sets this device's brightness, contrast and colour to suit it, then tells you what it changed.",
            "a film looks dark, flat or washed out and you want a sensible starting point in one press.",
            "the film is meant to look dark or muted; press Original to undo."))
        + '</div><div class="video-scopes" id="videoScopes" hidden>'
        + _scope("videoScopeHistogram", "Histogram", "Histogram of the picture",
                 "How much of the picture is dark (left), mid-grey (middle) and bright (right), for red, green, blue and overall.",
                 "the picture feels wrong: a heap on the left is too dark, on the right too bright, a narrow lump in the middle is flat.")
        + _scope("videoScopeWave", "Waveform", "Brightness waveform of the picture",
                 "Brightness across the picture from left to right: each column of the film is drawn above its own position, dark at the bottom, bright at the top.",
                 "you want to see where the bright and dark areas are, and whether anything is stuck to the very top or bottom.")
        + _scope("videoScopeVector", "Colour wheel", "Colour wheel plot of the picture",
                 "Every colour in the picture as a dot: grey in the centre, stronger colour further out, hue round the circle. The faint line marks skin tone.",
                 "you are fixing a colour cast: the cloud should sit on the centre, and faces along the skin line.")
        + '</div><div class="video-signal" aria-label="Picture measurements">'
        + _signal("Darkest", "videoScopeLow", "How dark the darkest part of the picture is; 0% is pure black.",
                  "shadows look grey: a figure well above 0% means the film never reaches black.")
        + _signal("Brightest", "videoScopeHigh", "How bright the brightest part is; 100% is pure white.",
                  "the picture looks dull: a figure well below 100% means there is room to add contrast.")
        + _signal("Average", "videoScopeMean", "The average brightness of the whole picture.",
                  "you are matching two films or judging a night scene.")
        + _signal("Colour strength", "videoScopeSat", "How strong the colours are on average; 0% is black and white.",
                  "colours look faded or garish and you want a number before you move the slider.")
        + _signal("Burnt out", "videoScopeClip", "The share of the picture that is pure white with no detail.",
                  "you have raised brightness or contrast: more than a few percent means highlights are lost.")
        + _signal("Blocked up", "videoScopeCrush", "The share of the picture that is pure black with no detail.",
                  "you have lowered brightness or raised contrast: more than a few percent means shadows are lost.")
        + '</div><h4>Marks</h4><div class="video-tools" aria-label="Marks">'
        + _button("videoMarkAdd", "Mark this moment", T(
            "Keeps a small picture and the time of this moment, up to twelve, until the film changes.",
            "you want to come back to a scene, compare two shots, or collect the moments worth showing someone."))
        + _button("videoMarkCopy", "Copy the list", T(
            "Copies the times of all your marks to the clipboard.", "you want to send someone the moments to watch."))
        + _button("videoMarkClear", "Clear marks", T("Removes every mark.", "you are done with this film."))
        + '</div><div class="video-marks" id="videoMarks" aria-label="Marked moments" role="list"></div>')


SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),panel=get("videoPanel"),dash=get("dashboard"),video=get("localPreviewVideo");
  if(!panel||!dash||!video||typeof document.createElement("canvas").getContext!=="function")return;
  const status=get("videoToolsStatus"),monitor=get("videoMonitor");
  const shown=()=>dash.getAttribute("data-room-blade")==="videoPanel"&&!document.hidden;
  const ready=()=>shown()&&!video.hidden&&video.videoWidth>0&&!video.error;
  const say=text=>{if(status&&status.textContent!==text)status.textContent=text};
  const fire=(node,type)=>node.dispatchEvent(new Event(type,{bubbles:true}));
  const clock=t=>{const h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=(t%60).toFixed(1).padStart(4,"0");return (h?h+":"+String(m).padStart(2,"0"):String(m))+":"+s};
  /*math*/
  const P={
    // Brightness (0..255), saturation (0..1) and colour-difference of one pixel.
    luma:(r,g,b)=>0.2126*r+0.7152*g+0.0722*b,
    measure(data){
      const hist={r:new Uint32Array(64),g:new Uint32Array(64),b:new Uint32Array(64),y:new Uint32Array(256)};
      let sum=0,sat=0,white=0,black=0;const n=data.length/4;
      for(let i=0;i<data.length;i+=4){
        const r=data[i],g=data[i+1],b=data[i+2],y=Math.round(P.luma(r,g,b)),hi=Math.max(r,g,b),lo=Math.min(r,g,b);
        hist.r[r>>2]++;hist.g[g>>2]++;hist.b[b>>2]++;hist.y[y]++;
        sum+=y;sat+=hi?(hi-lo)/hi:0;if(lo>=250)white++;if(hi<=5)black++;
      }
      const at=share=>{let seen=0;for(let v=0;v<256;v++){seen+=hist.y[v];if(seen>=share*n)return v}return 255};
      return {hist,n,mean:n?sum/n/255:0,sat:n?sat/n:0,low:at(0.01)/255,high:at(0.99)/255,white:n?white/n:0,black:n?black/n:0};
    },
    // A conservative starting look from the untouched picture, inside the sliders' own limits and steps.
    tune(m){
      const round=(value,step)=>Math.round(value/step)*step,clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
      const span=Math.max(0.2,m.high-m.low),contrast=span<0.8?clamp(round(0.94/span,0.05),1,1.4):1;
      const after=clamp((m.mean-0.5)*contrast+0.5,0.02,1),night=m.mean<0.12;   // a night scene stays a night scene
      const lift=night?(after<0.2?0.3/after:1):after<0.35?0.45/after:after>0.65?0.55/after:1;
      const brightness=clamp(round(clamp(lift,0.8,1.4)-1,0.05),-0.2,0.4);
      const saturation=m.sat<0.03?1:m.sat<0.22?1.2:m.sat>0.6?0.9:1;
      return {brightness:+brightness.toFixed(2),contrast:+contrast.toFixed(2),saturation};
    },
    hex:(r,g,b)=>"#"+[r,g,b].map(v=>v.toString(16).padStart(2,"0")).join("").toUpperCase(),
    pct:value=>Math.round(value*100)+"%",
  };
  /*end math*/
  const sample=document.createElement("canvas");sample.width=192;sample.height=108;
  const sctx=sample.getContext("2d",{willReadFrequently:true});
  function grab(withLook){
    try{
      sctx.clearRect(0,0,192,108);
      if("filter" in sctx)sctx.filter=withLook?(video.style.filter||"none"):"none";
      sctx.drawImage(video,0,0,192,108);
      return sctx.getImageData(0,0,192,108).data;
    }catch(_error){return null}
  }

  // ---- scopes ----
  const toggle=get("videoScopesToggle"),box=get("videoScopes"),tune=get("videoAutoTune");
  const cv={hist:get("videoScopeHistogram"),wave:get("videoScopeWave"),vector:get("videoScopeVector")};
  let scopes=false,timer=0;
  function drawHist(m){
    const c=cv.hist.getContext("2d"),W=cv.hist.width,H=cv.hist.height;
    c.clearRect(0,0,W,H);
    let top=1;for(const key of ["r","g","b"])for(let i=1;i<63;i++)if(m.hist[key][i]>top)top=m.hist[key][i];
    c.globalCompositeOperation="lighter";
    for(const [key,colour] of [["r","rgba(255,80,80,.8)"],["g","rgba(80,255,120,.8)"],["b","rgba(90,150,255,.8)"]]){
      c.beginPath();c.moveTo(0,H);
      for(let i=0;i<64;i++)c.lineTo(i/63*W,H-Math.min(1,m.hist[key][i]/top)*(H-4));
      c.lineTo(W,H);c.closePath();c.fillStyle=colour;c.fill();
    }
    c.globalCompositeOperation="source-over";c.fillStyle="rgba(255,255,255,.25)";
    for(const mark of [0.25,0.5,0.75])c.fillRect(mark*W,0,1,H);
  }
  function drawWave(data){
    const c=cv.wave.getContext("2d"),W=cv.wave.width,H=cv.wave.height;
    c.clearRect(0,0,W,H);c.fillStyle="rgba(255,255,255,.2)";
    for(const mark of [0.25,0.5,0.75])c.fillRect(0,mark*H,W,1);
    c.fillStyle="rgba(126,224,162,.22)";
    for(let y=0;y<108;y+=2)for(let x=0;x<192;x++){
      const i=(y*192+x)*4,l=P.luma(data[i],data[i+1],data[i+2])/255;
      c.fillRect(x/192*W,(1-l)*(H-2),W/192+0.5,2);
    }
  }
  function drawVector(data){
    const c=cv.vector.getContext("2d"),W=cv.vector.width,H=cv.vector.height,cx=W/2,cy=H/2,R=Math.min(W,H)/2-4;
    c.clearRect(0,0,W,H);c.strokeStyle="rgba(255,255,255,.25)";
    c.beginPath();c.arc(cx,cy,R,0,Math.PI*2);c.moveTo(cx+R/2,cy);c.arc(cx,cy,R/2,0,Math.PI*2);c.stroke();
    c.beginPath();c.moveTo(cx,cy);c.lineTo(cx+R*Math.cos(-2.15),cy+R*Math.sin(-2.15));c.strokeStyle="rgba(245,196,81,.6)";c.stroke();
    for(let i=0;i<data.length;i+=8){
      const r=data[i],g=data[i+1],b=data[i+2],y=P.luma(r,g,b),cb=(b-y)/255*0.9,cr=(r-y)/255*1.15;
      c.fillStyle="rgba("+r+","+g+","+b+",.5)";c.fillRect(cx+cb*R*1.6,cy-cr*R*1.6,1.5,1.5);
    }
  }
  function tick(){
    if(!scopes||!ready())return;
    const data=grab(true);
    if(!data){say("This film cannot be measured here.");return}
    const m=P.measure(data);
    drawHist(m);drawWave(data);drawVector(data);
    get("videoScopeLow").textContent=P.pct(m.low);get("videoScopeHigh").textContent=P.pct(m.high);
    get("videoScopeMean").textContent=P.pct(m.mean);get("videoScopeSat").textContent=P.pct(m.sat);
    get("videoScopeClip").textContent=(m.white*100).toFixed(1)+"%";get("videoScopeCrush").textContent=(m.black*100).toFixed(1)+"%";
  }
  function setScopes(value){
    scopes=value;box.hidden=!scopes;
    toggle.setAttribute("aria-pressed",String(scopes));toggle.textContent=scopes?"Hide scopes":"Show scopes";
    clearInterval(timer);timer=0;
    if(scopes){timer=setInterval(tick,180);tick()}
  }
  toggle?.addEventListener("click",()=>{if(ready()||scopes)setScopes(!scopes)});
  tune?.addEventListener("click",()=>{
    if(!ready())return;
    const data=grab(false);
    if(!data){say("This film cannot be measured here.");return}
    const m=P.measure(data),look=P.tune(m);
    const set=(name,value)=>{const input=get("localPicture"+name);if(input&&!input.disabled){input.value=String(value);fire(input,"input");return true}return false};
    if(!set("Brightness",look.brightness)|!set("Contrast",look.contrast)|!set("Saturation",look.saturation)){
      say("The picture controls for this device are not available yet.");return}
    const parts=[];
    if(look.brightness)parts.push((look.brightness>0?"raised":"lowered")+" brightness");
    if(look.contrast!==1)parts.push((look.contrast>1?"added":"eased")+" contrast");
    if(look.saturation!==1)parts.push((look.saturation>1?"strengthened":"calmed")+" colour");
    say(parts.length?"Tuned this screen: "+parts.join(", ")+". Average brightness was "+P.pct(m.mean)+", range "+P.pct(m.low)+" to "+P.pct(m.high)+". Press Original to undo."
      :"This picture already measures well; nothing changed.");
    window.scVideoTabSync?.();
  });

  // ---- preview extras: clipping stripes, probe, save as seen ----
  const zebra=get("videoZebra"),saveSeen=get("videoSaveSeen"),probeText=get("videoProbeText"),swatch=get("videoProbeSwatch");
  let zebraOn=false,phase=0;
  const small=document.createElement("canvas");small.width=96;small.height=54;
  const smallCtx=small.getContext("2d",{willReadFrequently:true});
  window.scVideoMonitorOverlay=(ctx,canvas)=>{
    if(!zebraOn)return;
    try{
      smallCtx.drawImage(canvas,0,0,96,54);
      const data=smallCtx.getImageData(0,0,96,54).data,cw=canvas.width/96,ch=canvas.height/54;
      phase=(phase+1)%8;
      for(let y=0;y<54;y++)for(let x=0;x<96;x++){
        const i=(y*96+x)*4,hi=Math.max(data[i],data[i+1],data[i+2]),lo=Math.min(data[i],data[i+1],data[i+2]);
        if(lo<250&&hi>5)continue;
        if(((x+y+(phase>>1))&3)>1)continue;
        ctx.fillStyle=lo>=250?"rgba(255,60,60,.85)":"rgba(70,140,255,.85)";ctx.fillRect(x*cw,y*ch,cw+0.5,ch+0.5);
      }
    }catch(_error){/* stripes are optional */}
  };
  zebra?.addEventListener("click",()=>{if(!ready())return;zebraOn=!zebraOn;zebra.setAttribute("aria-pressed",String(zebraOn));video.dispatchEvent(new Event("seeked"))});
  saveSeen?.addEventListener("click",()=>{
    if(!ready()||!monitor)return;
    try{monitor.toBlob(blob=>{
      if(!blob){say("The preview could not be saved.");return}
      const link=document.createElement("a"),url=URL.createObjectURL(blob);
      link.href=url;link.download="SmoothCast view "+clock(video.currentTime).replace(/:/g,"-")+".png";
      document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
      say("Saved the preview as you see it.");
    },"image/png")}catch(_error){say("The preview could not be saved.")}
  });
  monitor?.addEventListener("click",event=>{
    if(!ready())return;
    try{
      const box=monitor.getBoundingClientRect();
      const x=Math.max(0,Math.min(monitor.width-1,Math.floor((event.clientX-box.left)/box.width*monitor.width)));
      const y=Math.max(0,Math.min(monitor.height-1,Math.floor((event.clientY-box.top)/box.height*monitor.height)));
      const [r,g,b]=monitor.getContext("2d").getImageData(x,y,1,1).data;
      swatch.style.background="rgb("+r+","+g+","+b+")";
      probeText.textContent=P.hex(r,g,b)+" · red "+r+", green "+g+", blue "+b+" · brightness "+P.pct(P.luma(r,g,b)/255);
    }catch(_error){probeText.textContent="This point could not be read."}
  });

  // ---- marks ----
  const markAdd=get("videoMarkAdd"),markCopy=get("videoMarkCopy"),markClear=get("videoMarkClear"),list=get("videoMarks");
  let marks=[];
  function paintMarks(){
    list.replaceChildren(...marks.map(mark=>{
      const button=document.createElement("button"),label=document.createElement("span");
      button.type="button";button.className="secondary";button.setAttribute("role","listitem");
      button.title="Jump back to "+clock(mark.t)+" on this device. Use it when you want to see this moment again.";
      label.textContent=clock(mark.t);
      button.append(mark.thumb,label);
      button.addEventListener("click",()=>{if(ready()){video.currentTime=mark.t;say("Jumped to "+clock(mark.t)+".")}});
      return button;
    }));
    sync();
  }
  markAdd?.addEventListener("click",()=>{
    if(!ready())return;
    if(marks.length>=12){say("Twelve marks is the limit. Clear some first.");return}
    const t=video.currentTime;
    if(marks.some(mark=>Math.abs(mark.t-t)<0.5)){say("This moment is already marked.");return}
    const thumb=document.createElement("canvas");thumb.width=96;thumb.height=54;thumb.setAttribute("aria-hidden","true");
    try{thumb.getContext("2d").drawImage(video,0,0,96,54)}catch(_error){/* a mark without a picture still works */}
    marks.push({t,thumb});marks.sort((a,b)=>a.t-b.t);say("Marked "+clock(t)+".");paintMarks();
  });
  markCopy?.addEventListener("click",async ()=>{
    const text=marks.map(mark=>clock(mark.t)).join(", ");
    try{await navigator.clipboard.writeText(text);say("Copied "+marks.length+(marks.length===1?" mark.":" marks."))}catch(_error){say("Marks: "+text)}
  });
  markClear?.addEventListener("click",()=>{marks=[];say("");paintMarks()});
  video.addEventListener("emptied",()=>{marks=[];paintMarks();if(scopes)setScopes(false)});

  // ---- keep buttons honest ----
  function sync(){
    const on=ready();
    for(const node of [tune,zebra,saveSeen,markAdd,get("videoSplitAt")])if(node)node.disabled=!on;
    if(toggle)toggle.disabled=!on&&!scopes;
    if(markCopy)markCopy.disabled=!marks.length;if(markClear)markClear.disabled=!marks.length;
    if(!on&&scopes&&!shown()){clearInterval(timer);timer=0}
    else if(on&&scopes&&!timer)timer=setInterval(tick,180);
  }
  let queued=false;
  const request=()=>{if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;sync()})};
  for(const name of ["loadedmetadata","loadeddata","error","playing","pause","emptied"])video.addEventListener(name,request);
  if(typeof MutationObserver==="function"){
    const watch=new MutationObserver(request);
    watch.observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
    watch.observe(video,{attributes:true,attributeFilter:["hidden"]});
  }
  document.addEventListener("visibilitychange",request);
  request();
})();
</script>"""
