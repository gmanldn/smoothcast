"""Host-only room banner for data files set aside at start-up (#2094, #701).

Web counterpart of the desktop toast (``error_banner_ui.announce_store_notice``): when a damaged or
newer-schema record was set aside and defaults were used, the host session sees
the same catalogued banner (message, ordered fix steps, code) at the top of the
room. Guests never receive it, because the notice names host-local files.
Read-only, fetched once when the host controls appear; no polling.
"""
from __future__ import annotations

PANEL = r"""<section id="hostStoreNotice" class="host-notice" role="alert" hidden aria-labelledby="hostStoreNoticeHeading">
<h3 id="hostStoreNoticeHeading">Some saved data was reset</h3>
<p id="hostStoreNoticeMessage"></p>
<ol id="hostStoreNoticeSteps"></ol>
<p class="field-hint">Code: <code id="hostStoreNoticeCode"></code></p>
<button id="hostStoreNoticeDismiss" type="button" class="secondary">Dismiss</button>
</section>
<script type="text/javascript">
(()=>{
  const box=document.getElementById("hostStoreNotice"),gate=document.getElementById("hostSettingsControls");
  const dash=document.getElementById("dashboard");
  if(!box||!gate)return;
  // Above the pane switcher, so every pane shows it (pane CSS hides other dashboard children).
  if(dash)dash.before(box);
  const KEY="sc_store_notice_dismissed";
  let asked=false;
  async function load(){
    if(asked||gate.hidden)return;asked=true;
    try{
      const d=await post("/api/update",{action:"store_notice"});
      const n=d.notice;if(!n||typeof n.message!=="string")return;
      const seen=n.code+"\n"+n.message;
      try{if(sessionStorage.getItem(KEY)===seen)return}catch(_){}
      document.getElementById("hostStoreNoticeMessage").textContent=n.message;
      document.getElementById("hostStoreNoticeSteps").replaceChildren(...(Array.isArray(n.steps)?n.steps:[]).map(s=>{const li=document.createElement("li");li.textContent=String(s);return li}));
      document.getElementById("hostStoreNoticeCode").textContent=String(n.code||"");
      box.dataset.seen=seen;box.hidden=false;
    }catch(_){asked=false}
  }
  document.getElementById("hostStoreNoticeDismiss").addEventListener("click",()=>{
    box.hidden=true;try{sessionStorage.setItem(KEY,box.dataset.seen||"")}catch(_){}
  });
  new MutationObserver(()=>{if(gate.hidden)box.hidden=true;else void load()}).observe(gate,{attributes:true,attributeFilter:["hidden"]});
  void load();
})();
</script>
"""


def notice() -> dict | None:
    """The catalogued set-aside banner as plain data, or None when nothing was set aside."""
    import error_banner
    import store_notice
    failure = store_notice.set_aside_failure()
    if failure is None:
        return None
    banner = error_banner.build(failure)
    return {"code": banner.code, "message": banner.message,
            "steps": list(banner.steps), "severity": banner.severity}


def store_notice_response(handler) -> None:
    """Answer ``POST /api/update {action: store_notice}`` for the host session only."""
    import portal_host_session
    if not portal_host_session.is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    handler._send(200, {"ok": True, "notice": notice()})
