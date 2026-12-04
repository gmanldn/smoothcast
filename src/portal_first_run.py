"""Web first-run "Get started" card (#2007 web-first, #211 first-run). GTK-free.

With the browser as the only desktop UI, a fresh install opens on an idle room
with disabled transport buttons and no hint of what to do first. This card sits
above Now Playing and walks through the three things a first cast needs:

1. a TV or speaker (``status.receiver``; open browser screens are counted from
   ``status.screens`` but do not count as chosen),
2. something to play (``status.queue_total`` or an active session),
3. optionally, inviting people (always available, never "done").

It is driven only by the status document the page already polls
(``shortcutState``), is synced by that same render
(``window.scSyncGetStarted``), links to existing page sections, and promises nothing the
running service cannot do (no scan button: discovery belongs to the screens and
settings panels). It hides itself once a TV or speaker is chosen and something
is waiting or playing, while anything plays, and for good after "Hide" (kept in
``localStorage`` on this device only).

Stable element ids (for browser checks): ``getStarted`` (section),
``getStartedTarget``, ``getStartedMedia``, ``getStartedInvite`` (step items),
``getStartedHide`` (button).
"""
from __future__ import annotations

HIDE_KEY = "sc_get_started_hidden_v1"

SCRIPT = r"""
(()=>{
const playback=document.getElementById("playback");
// Above the whole player column so the card spans the room width, not one column.
const anchor=playback&&(playback.closest?.(".home-player-column")||playback);
if(!anchor||document.getElementById("getStarted"))return;
const HIDE_KEY="__HIDE_KEY__";
const hiddenForGood=()=>{try{return localStorage.getItem(HIDE_KEY)==="1"}catch(_){return false}};
const el=(tag,props,...kids)=>{const node=document.createElement(tag);for(const [k,v] of Object.entries(props||{})){if(k==="text")node.textContent=v;else if(k==="hidden")node.hidden=v;else node.setAttribute(k,v)}node.append(...kids);return node};
const link=(href,text)=>el("a",{href,class:"get-started-link",text});
const step=(id,title,links)=>{
  const state=el("span",{class:"get-started-state"}),detail=el("span",{class:"get-started-detail"});
  const item=el("li",{id,"data-done":"0"},el("strong",{text:title}),state,detail,el("span",{class:"get-started-links"},...links));
  return {item,state,detail};
};
const target=step("getStartedTarget","1. Choose a TV or speaker",[link("#screensPanel","Choose a TV or speaker"),link("#advancedPanel","Add one by its IP address")]);
const health=el("p",{id:"getStartedHealth",class:"field-hint",role:"status","aria-live":"polite"});
const media=step("getStartedMedia","2. Add something to play",[link("#uploadCard","Upload a file"),link("#findPanel","Find something")]);
const invite=step("getStartedInvite","3. Invite people (optional)",[link("#roomInvite","Share the room link")]);
invite.state.textContent="Optional";
invite.detail.textContent="Anyone on the same Wi-Fi can join, add to Up Next and help choose.";
const hide=el("button",{id:"getStartedHide",type:"button",class:"secondary",text:"Hide"});
const card=el("section",{id:"getStarted",class:"get-started","aria-labelledby":"getStartedHeading",hidden:true},
  el("h2",{id:"getStartedHeading",text:"Get started"}),
  el("p",{class:"field-hint",text:"Three steps to your first cast. This card goes away once something is playing."}),
  el("ol",{class:"steps get-started-steps"},target.item,media.item,invite.item),health,
  el("div",{class:"actions"},hide));
anchor.before(card);
const mark=(s,done,state,detail)=>{s.item.dataset.done=done?"1":"0";s.state.textContent=state;s.detail.textContent=detail};
let painted="";
const sync=()=>{
  const s=typeof shortcutState==="undefined"?null:shortcutState;
  if(!s||hiddenForGood()){card.hidden=true;painted="";return}
  const receiver=typeof s.receiver==="string"?s.receiver.trim():"";
  const waiting=Number.isFinite(s.queue_total)?s.queue_total:(Array.isArray(s.queue)?s.queue.length:0);
  const screens=Array.isArray(s.screens)?s.screens.length:0;
  const playing=Boolean(s.active);
  const show=!playing&&!(receiver&&waiting>0);
  // Rows come from the daemon's status (ReceiverDirectory.view(): name, selected, selectable, note); absent on older daemons.
  const found=(Array.isArray(s.receivers)?s.receivers:[]).filter(r=>r&&typeof r.name==="string"&&r.name.trim()).map(r=>r.name.trim());
  const scanning=Boolean(s.receivers_scanning),stateLabel=typeof s.state_label==="string"?s.state_label.trim():"";
  const key=JSON.stringify([show,receiver,waiting,screens,found,scanning,stateLabel]);
  if(key===painted)return;
  painted=key;card.hidden=!show;
  if(!show)return;
  if(receiver)mark(target,true,"Done","Ready to play on "+receiver+".");
  else mark(target,false,"Not chosen yet",screens
    ?(screens===1?"1 screen is open. Choose it, or another TV or speaker, before casting."
      :screens+" screens are open. Choose one, or another TV or speaker, before casting.")
    :found.length?"Found on your network: "+found.join(", ")+". Choose one in Settings on this computer."
    :"Switch the TV or speaker on and check it is on the same Wi-Fi, or open the screen page on a TV, tablet or laptop.");
  // Connection health: one line that says what the room is doing about finding or reaching a TV or speaker.
  health.textContent=receiver?"Connection: "+(stateLabel||"checking")+"."
    :scanning?"Looking for TVs and speakers on your network…"
    :Array.isArray(s.receivers)&&!found.length?"Nothing found on your network yet. Add a TV or speaker by its IP address in Settings."
    :"";
  health.hidden=!health.textContent;
  if(waiting>0)mark(media,true,"Done",waiting===1?"1 item is waiting in Up Next.":waiting+" items are waiting in Up Next.");
  else mark(media,false,"Nothing yet","Upload a file from this device, or find something in the house library.");
};
hide.addEventListener("click",()=>{try{localStorage.setItem(HIDE_KEY,"1")}catch(_){}card.hidden=true;painted=""});
// The status render calls this right after it stores shortcutState, so the card
// changes in the same frame as the player (no timer to lag it, #3396).
window.scSyncGetStarted=sync;sync();
})();
""".replace("__HIDE_KEY__", HIDE_KEY)
