"""Host-only room banner for saved records ``store`` set aside at start-up (#701, #3384).

Web replacement for the desktop toast that ``error_banner_ui`` showed for the same
notice, so the warning survives GTK (GTK deletion manifest, section E PR 2). The host
session asks once when its controls appear; guests never see it, and the reply holds
only catalogued copy and file names, never a path.
"""
from __future__ import annotations

import store_notice

PANEL = r"""<div id="hostStoreNotice" class="host-setting" role="alert" hidden>
<strong>Some saved SmoothCast files were set aside</strong>
<p id="hostStoreNoticeText"></p>
<ul id="hostStoreNoticeSteps"></ul>
<button id="hostStoreNoticeDismiss" type="button" class="secondary">Dismiss</button></div>
"""

SCRIPT = r"""(()=>{
  const node=document.getElementById("hostStoreNotice"),gate=document.getElementById("hostSettingsControls");
  if(!node||!gate)return;
  const home=document.getElementById("homePanel");
  if(home&&home.parentNode)home.parentNode.insertBefore(node,home);
  let asked=false;
  async function load(){
    if(asked||gate.hidden)return;asked=true;
    try{
      const d=await post("/api/update",{action:"store_notice"}),n=d.notice;
      if(!n){node.hidden=true;return}
      document.getElementById("hostStoreNoticeText").textContent=n.message;
      document.getElementById("hostStoreNoticeSteps").replaceChildren(...n.steps.map(s=>{const li=document.createElement("li");li.textContent=s;return li}));
      node.hidden=false;
    }catch(error){asked=false}
  }
  document.getElementById("hostStoreNoticeDismiss").addEventListener("click",()=>{node.hidden=true});
  new MutationObserver(()=>void load()).observe(gate,{attributes:true,attributeFilter:["hidden"]});
  void load();
})();
"""


def notice() -> dict | None:
    """Catalogued, display-safe set-aside notice, or None when nothing was set aside."""
    failure = store_notice.set_aside_failure()
    if failure is None:
        return None
    return {"code": failure.code, "message": failure.message, "steps": list(failure.steps)}


def store_notice_response(handler) -> None:
    """Answer ``POST /api/update {action: store_notice}`` for the host session only."""
    import portal_host_maintenance as hm
    if not hm._is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    handler._send(200, {"ok": True, "notice": notice()})
