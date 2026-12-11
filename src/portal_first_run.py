"""Web first-run "Get started" card (#2007 web-first, #211 first-run). GTK-free.

With the browser as the only desktop UI, a fresh install opens on an idle room
with disabled transport buttons and no hint of what to do first. This card sits
below Now Playing and walks through a media-first journey:

1. something to play (``status.queue_total`` or an active session),
2. optionally, a TV or speaker (``status.receiver``; open browser screens are
   counted but do not count as chosen),
3. optionally, inviting people (always available, never "done").

It is driven only by the status document the page already polls
(``shortcutState``), is synced by that same render
(``window.scSyncGetStarted``), links to existing page sections, and promises nothing the
running service cannot do (no scan button: discovery belongs to the screens and
settings panels). It hides itself once a TV or speaker is chosen and something
is waiting or playing, during local preview, and after "Dismiss" (remembered
in this page even when storage is blocked, otherwise in localStorage).

Stable element ids (for browser checks): ``getStarted`` (section),
``getStartedTarget``, ``getStartedMedia``, ``getStartedInvite`` (step items),
``getStartedHide`` (button).
"""
from __future__ import annotations

HIDE_KEY = "sc_get_started_hidden_v1"

SCRIPT = r"""
(()=>{
const playback=document.getElementById("playback");
// After the workspace, so onboarding never pushes transport below the fold.
const anchor=playback&&(playback.closest?.(".home-workspace")||playback);
if(!anchor||document.getElementById("getStarted"))return;
const HIDE_KEY="__HIDE_KEY__";
let dismissed=false;
try{dismissed=localStorage.getItem(HIDE_KEY)==="1"}catch(_){}
const el=(tag,props,...kids)=>{const node=document.createElement(tag);for(const [k,v] of Object.entries(props||{})){if(k==="text")node.textContent=v;else if(k==="hidden")node.hidden=v;else node.setAttribute(k,v)}node.append(...kids);return node};
const link=(href,text)=>el("a",{href,class:"get-started-link",text});
const step=(id,title,links)=>{
  const state=el("span",{class:"get-started-state"}),detail=el("span",{class:"get-started-detail"});
  const item=el("li",{id,"data-done":"0"},el("strong",{text:title}),state,detail,el("span",{class:"get-started-links"},...links));
  return {item,state,detail};
};
const target=step("getStartedTarget","2. Choose a TV or speaker (optional)",[link("#screensPanel","Choose a TV or speaker"),link("#advancedPanel","Add one by its IP address")]);
const health=el("p",{id:"getStartedHealth",class:"field-hint",role:"status","aria-live":"polite"});
const upload=link("#uploadCard","Upload a file");
upload.addEventListener("click",()=>{if(chooseQueueUpload())document.getElementById("videoFile").click()});
const localGuide=el("button",{id:"getStartedLocal",type:"button",class:"secondary",hidden:true,text:"Go to local player",title:"Focus Play here without starting playback"});
const localControl=()=>{
  const panel=document.getElementById("localPreview"),button=document.getElementById("localPreviewPlay");
  return panel&&!panel.hidden&&button&&!button.hidden&&!button.disabled?button:null;
};
localGuide.addEventListener("click",()=>{
  const button=localControl();
  if(button&&!dismissed&&!card.hidden)button.focus();
  else sync();
});
const media=step("getStartedMedia","1. Add something to play",[upload,link("#findPanel","Find something"),localGuide]);
const invite=step("getStartedInvite","3. Invite people (optional)",[link("#roomInvite","Share the room link")]);
invite.state.textContent="Optional";
invite.detail.textContent="Share the room over Wi-Fi.";
const hide=el("button",{id:"getStartedHide",type:"button",class:"secondary","aria-label":"Dismiss getting started",text:"Dismiss"});
const card=el("section",{id:"getStarted",class:"get-started","aria-labelledby":"getStartedHeading",hidden:true},
  el("div",{class:"get-started-head"},el("h2",{id:"getStartedHeading",text:"Get started"}),hide),
  el("ol",{class:"steps get-started-steps"},media.item,target.item,invite.item),health);
anchor.after(card);
const mark=(s,done,state,detail)=>{s.item.dataset.done=done?"1":"0";s.state.textContent=state;s.detail.textContent=detail};
let painted="";
const sync=()=>{
  const s=typeof shortcutState==="undefined"?null:shortcutState;
  if(!s||dismissed){card.hidden=true;painted="";return}
  const receiver=typeof s.receiver==="string"?s.receiver.trim():"";
  const waiting=Number.isFinite(s.queue_total)?s.queue_total:(Array.isArray(s.queue)?s.queue.length:0);
  const screens=Array.isArray(s.screens)?s.screens.length:0;
  const playing=Boolean(s.active||s.external||window.scLocalPreview?.active());
  const show=!playing&&!(receiver&&waiting>0);
  // Rows come from the daemon's status (ReceiverDirectory.view(): name, selected, selectable, note); absent on older daemons.
  const found=(Array.isArray(s.receivers)?s.receivers:[]).filter(r=>r&&typeof r.name==="string"&&r.name.trim()).map(r=>[r.name.trim(),r.selectable===true?"choose":r.selectable===false?"wait":"check"]);
  const scanning=Boolean(s.receivers_scanning),discoveryKnown=Array.isArray(s.receivers);
  const local=Boolean(localControl());
  const key=JSON.stringify([show,receiver,waiting,screens,found,scanning,discoveryKnown,local]);
  if(key===painted)return;
  painted=key;card.hidden=!show;
  if(!show)return;
  localGuide.hidden=!local;
  const namesFor=kind=>found.filter(row=>row[1]===kind).map(row=>row[0]).join(", ");
  const choices=namesFor("choose"),unavailable=namesFor("wait"),unknown=namesFor("check");
  const discoveryDetail=[choices&&"Choose in Settings on this computer: "+choices+".",
    unavailable&&"Not available yet: "+unavailable+".",unknown&&"Check availability in Settings: "+unknown+"."].filter(Boolean).join(" ");
  if(receiver)mark(target,true,"Chosen","Selected: "+receiver+". Check its connection before casting.");
  else mark(target,false,"Optional",screens
    ?(screens===1?"1 screen is open. Choose it, or another TV or speaker, before casting."
      :screens+" screens are open. Choose one, or another TV or speaker, before casting.")
    :found.length?discoveryDetail
    :"Switch the TV or speaker on and check it is on the same Wi-Fi, or open the screen page on a TV, tablet or laptop.");
  // Discovery evidence only: the room playback label is not a TV connection check.
  health.textContent=receiver?""
    :scanning?"Looking for TVs and speakers on your network…"
    :discoveryKnown&&!found.length?(screens?"No additional TVs or speakers discovered yet. Local playback does not need a TV.":"Nothing found on your network yet. Local playback does not need a TV. To cast, add a TV or speaker in Settings.")
    :"";
  health.hidden=!health.textContent;
  if(waiting>0)mark(media,true,"Added",(waiting===1?"1 item is waiting in Up Next.":waiting+" items are waiting in Up Next.")+(local?" Choose Play here in Live; no TV needed.":" Compatible media can play here; no TV needed."));
  else mark(media,false,"Nothing yet","Choose media from your device or library. Play on this device or choose a TV later.");
};
hide.addEventListener("click",()=>{dismissed=true;try{localStorage.setItem(HIDE_KEY,"1")}catch(_){}card.hidden=true;painted=""});
// The status render calls this right after it stores shortcutState, so the card
// changes in the same frame as the player (no timer to lag it, #3396).
window.scSyncGetStarted=sync;window.addEventListener("sc-local-preview-change",sync);sync();
})();
""".replace("__HIDE_KEY__", HIDE_KEY)
