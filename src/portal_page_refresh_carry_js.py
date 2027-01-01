"""Page script: what a page tells its successor when an update refreshes it (#8352).

A refused press is owned up to once in the next document, and the reading place is found
again while that document still fills in. Extracted from ``portal_page_js`` and
``portal_page_update_js``.
"""
from __future__ import annotations

SCRIPT = r"""// #8352: the refresh can come before anyone reads that their press was refused, so the next
// document says it once. Only a change that someone just pressed counts: never a search, a
// lookup or the page's own work. When something unsent holds the refresh, the error stays.
function noteLostPress(path){
  const changes=/^\/api\/(?:action|profile|import|receivers|subtitles\/open|room\/(?:rename|access)|settings(?:\/[a-z]+)?|link-jobs(?:\/(?:playback|cancel|retry|remove))?)$/;
  const pressed=typeof navigator==="undefined"||navigator.userActivation?.isActive!==false;
  if(!pressed||!changes.test(path)||reloadBlocked())return;
  try{sessionStorage.setItem("sc_press_lost","at:"+Date.now())}catch(_){}
}
// #8352: left by a press that the host refused just before this refresh. Read and removed once.
let lostPress=false;
try{
  const at=/^at:(\d+)$/.exec(sessionStorage.getItem("sc_press_lost")||"");sessionStorage.removeItem("sc_press_lost");
  lostPress=!!at&&Math.abs(Date.now()-at[1])<30000;
}catch(_){}
window.scSayLostPress=()=>{
  if(!lostPress)return;
  lostPress=false;showError("errorDash","The page was refreshed. Your last press was not sent.");
};
window.scFollowScroll=top=>{
  if(!top||typeof ResizeObserver!=="function"||window.scrollY>=top-1)return;
  // #8352: the pane is still filling in and is too short yet. Follow it until the place is
  // reached; the person's own first move, or five seconds, ends it.
  const moves=["wheel","touchstart","pointerdown","keydown","hashchange"];
  const end=()=>{follow.disconnect();clearTimeout(limit);for(const name of moves)window.removeEventListener(name,end,true)};
  const follow=new ResizeObserver(()=>{window.scrollTo({top,behavior:"auto"});if(window.scrollY>=top-1)end()});
  const limit=setTimeout(end,5000);
  for(const name of moves)window.addEventListener(name,end,true);
  follow.observe(document.body);
};
"""
