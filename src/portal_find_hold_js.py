"""Find: a video row under the pointer or holding focus stays put (#10131).

Magnet results now sit above the YouTube results and can arrive later. When
they grow, the page scrolls by the same amount, so the row in use does not move.
"""

JS = r"""
(()=>{
  const videos=$("youtubeResults"),above=$("magnetResultsPanel"),scroll=document.scrollingElement;
  if(!videos||!above||!scroll||typeof ResizeObserver!=="function")return;
  // Only real pointer movement decides which row is in use: after a layout shift the browser
  // reports the pointer as having left the row before this observer runs.
  let row=null,top=0,focused=false;
  const inUse=()=>row&&row.isConnected&&(!focused||row.contains(document.activeElement));
  const note=(target,byFocus)=>{
    const found=target instanceof Element?target.closest("li"):null;
    if(found&&videos.contains(found)){row=found;focused=byFocus;top=found.getBoundingClientRect().top}
    else if(!byFocus&&!focused)row=null;
  };
  document.addEventListener("pointermove",event=>note(event.target,false),{passive:true});
  videos.addEventListener("focusin",event=>note(event.target,true));
  videos.addEventListener("focusout",()=>{if(focused)row=null});
  window.addEventListener("scroll",()=>{if(inUse())top=row.getBoundingClientRect().top},{passive:true});
  new ResizeObserver(()=>{
    if(!inUse())return;
    const delta=row.getBoundingClientRect().top-top;
    if(Math.abs(delta)>0.5){scroll.scrollTop+=delta;top=row.getBoundingClientRect().top}
  }).observe(above);
})();
"""
