"""Host-only web notice for unexpected background failures (#3413, #2007).

Web counterpart of the GTK ``error_banner_ui.present`` path that
``DesktopFailureBridge`` drives: an exception that escapes a thread or the
main loop becomes one civil, catalogued message (``failure_boundary.describe``),
rate limited by ``failure_boundary.Notifier``. The headless daemon has no
window, so without this the failure reached only the private error log.

Only the host session reads the notices (they describe the host process);
nothing technical is published: no traceback, exception text or path.
The page asks for new notices when the host controls appear and then at most
once a minute while the page is visible.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import deque

from failure_boundary import UserFailure

MAX_NOTICES = 10
_GENERIC_CODE = "internal.unexpected"
# The catalogue's generic steps name the GTK Help menu; the room has it in Settings.
WEB_STEPS = ("Retry the action.",
             "If it keeps happening, use Report a problem in Settings, under Maintenance.")


class FailureNotices:
    """Bounded, thread-safe record of presented failures with a monotonic sequence."""

    def __init__(self, clock=time.time, limit: int = MAX_NOTICES) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._items: deque[dict] = deque(maxlen=limit)
        self._seq = 0

    def present(self, failure: UserFailure) -> None:
        steps = WEB_STEPS if failure.code == _GENERIC_CODE and not failure.reviewed else failure.steps
        with self._lock:
            self._seq += 1
            self._items.append({"seq": self._seq, "at": self._clock(), "code": failure.code,
                                "message": failure.message,
                                "steps": [str(step) for step in steps][:4]})

    def since(self, seq: int = 0) -> list[dict]:
        with self._lock:
            return [dict(item, steps=list(item["steps"])) for item in self._items if item["seq"] > seq]


_SHARED = FailureNotices()
# Sequences restart with the process; the page keys what it has seen by this epoch.
EPOCH = secrets.token_hex(6)
_install_lock = threading.Lock()
_bridge = None


def shared() -> FailureNotices:
    return _SHARED


def install(notices: FailureNotices | None = None):
    """Chain the uncaught-exception hooks into ``notices`` once per process; returns the bridge."""
    global _bridge
    import desktop_failure_notice
    import error_log
    with _install_lock:
        if _bridge is not None:
            return _bridge
        target = notices or _SHARED

        def log(message: str, exc_info=None) -> None:
            # DesktopFailureBridge already guards every log call, so a failing
            # logger never masks the original failure.
            error_log.log(message, exc_info=exc_info or False)

        _bridge = desktop_failure_notice.DesktopFailureBridge(
            schedule=lambda deliver: deliver(), present=target.present,
            alive=lambda: True, log_glib=log)
        _bridge.install_hooks()
        return _bridge


def failures_response(handler) -> None:
    """Answer ``POST /api/update {action: failures, since: N}`` for the host session only."""
    import portal_host_session
    if not portal_host_session.is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    body = getattr(handler, "_body_cache", None) or {}
    since = body.get("since")
    since = since if isinstance(since, int) and not isinstance(since, bool) and since >= 0 else 0
    handler._send(200, {"ok": True, "epoch": EPOCH, "failures": _SHARED.since(since)})


PANEL = r"""<section id="hostFailureNotice" class="host-notice" role="alert" hidden aria-labelledby="hostFailureNoticeHeading">
<h3 id="hostFailureNoticeHeading">SmoothCast hit a problem</h3>
<p id="hostFailureNoticeMessage"></p>
<ol id="hostFailureNoticeSteps"></ol>
<p class="field-hint">Code: <code id="hostFailureNoticeCode"></code> <span id="hostFailureNoticeMore"></span></p>
<button id="hostFailureNoticeDismiss" type="button" class="secondary">Dismiss</button>
</section>
<script type="text/javascript">
(()=>{
  const box=document.getElementById("hostFailureNotice"),gate=document.getElementById("hostSettingsControls");
  const dash=document.getElementById("dashboard");
  if(!box||!gate)return;
  if(dash)dash.before(box);
  const KEY="sc_failure_notice_seen";
  let seen=0,epoch="",busy=false,timer=0;
  try{const v=String(sessionStorage.getItem(KEY)||"").split(":");epoch=v[0]||"";seen=Number(v[1])||0}catch(_){}
  function show(list){
    const fresh=list.filter(n=>n&&Number.isSafeInteger(n.seq)&&n.seq>seen&&typeof n.message==="string");
    if(!fresh.length)return;
    const n=fresh[fresh.length-1];
    document.getElementById("hostFailureNoticeMessage").textContent=n.message;
    document.getElementById("hostFailureNoticeSteps").replaceChildren(...(Array.isArray(n.steps)?n.steps:[]).map(s=>{const li=document.createElement("li");li.textContent=String(s);return li}));
    document.getElementById("hostFailureNoticeCode").textContent=String(n.code||"");
    document.getElementById("hostFailureNoticeMore").textContent=fresh.length>1?"("+(fresh.length-1)+" earlier problem"+(fresh.length>2?"s":"")+" since you last looked)":"";
    box.dataset.seq=String(n.seq);box.hidden=false;
  }
  async function load(){
    clearTimeout(timer);
    if(gate.hidden||document.hidden)return;
    if(!busy){
      busy=true;
      try{
        let d=await post("/api/update",{action:"failures",since:seen});
        if(typeof d.epoch==="string"&&d.epoch!==epoch){const restarted=seen>0;epoch=d.epoch;seen=0;if(restarted)d=await post("/api/update",{action:"failures",since:0})}
        show(Array.isArray(d.failures)?d.failures:[]);
      }
      catch(_){}finally{busy=false}
    }
    timer=setTimeout(load,60000);
  }
  document.getElementById("hostFailureNoticeDismiss").addEventListener("click",()=>{
    box.hidden=true;seen=Math.max(seen,Number(box.dataset.seq)||0);
    try{sessionStorage.setItem(KEY,epoch+":"+seen)}catch(_){}
  });
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)void load()});
  new MutationObserver(()=>{if(gate.hidden){box.hidden=true;clearTimeout(timer)}else void load()}).observe(gate,{attributes:true,attributeFilter:["hidden"]});
  void load();
})();
</script>
"""
