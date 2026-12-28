"""Find: a video row under the pointer or holding focus stays put (#10131).

Magnet results now sit above the YouTube results and can arrive later. When
anything in the pane changes size, the page scrolls by the amount the row in
use moved, so it stays where it was.
"""

JS = r"""
(()=>{
  const videos=$("youtubeResults"),pane=$("findPanel"),scroll=document.scrollingElement;
  if(!videos||!pane||!scroll||typeof ResizeObserver!=="function")return;
  // Only real pointer movement decides which row is in use: after a layout shift the browser
  // reports the pointer as having left the row before this observer runs.
  let row=null,top=0,focused=false,last=scroll.scrollTop,expected=null;
  const inUse=()=>row&&row.isConnected&&(!focused||row.contains(document.activeElement));
  const note=(target,byFocus)=>{
    const found=target instanceof Element?target.closest("li"):null;
    if(found&&videos.contains(found)){row=found;focused=byFocus;top=found.getBoundingClientRect().top}
    else if(!byFocus&&!focused)row=null;
  };
  document.addEventListener("pointermove",event=>note(event.target,false),{passive:true});
  videos.addEventListener("focusin",event=>note(event.target,true));
  videos.addEventListener("focusout",()=>{if(focused)row=null});
  // The person's own scrolling moves the row's place with it; this script's corrections do not.
  window.addEventListener("scroll",()=>{
    const now=scroll.scrollTop;
    if(expected===null||Math.abs(now-expected)>1)top-=now-last;
    expected=null;last=now;
  },{passive:true});
  // Anything that changes size in the pane may have moved the row: put it back where it was.
  new ResizeObserver(()=>{
    if(!inUse())return;
    const delta=row.getBoundingClientRect().top-top;
    if(Math.abs(delta)<=0.5)return;
    const before=scroll.scrollTop;
    scroll.scrollTop=before+delta;
    if(scroll.scrollTop!==before)expected=scroll.scrollTop;
  }).observe(pane);
})();
"""
