"""Host-only receiver diagnostics for the web Settings pane (#2156). GTK-free.

"Check connection" and "Clear activity" from the desktop Devices tab. The route
probe is opt-in, Cast-only, one at a time and runs off the owner thread.
"""
from __future__ import annotations

import threading

from portal_errors import PortalRequestError

OPS = ("check", "clear_activity")
_CHECK = threading.Lock()


def run(w, server, op: str) -> dict:
    """Owner-thread half: clear the feeds, or resolve the selected Cast host."""
    if op == "clear_activity":
        feed = getattr(server, "activity_feed", None)
        if feed is not None:
            feed.clear()
        clear = getattr(w, "_clear_console", None)
        if callable(clear):
            clear()
        return {"cleared": True}
    device = w._device()
    if w._dlna_renderer(device) is not None:
        raise PortalRequestError(400, "Connection check supports Google Cast receivers, not DLNA.")
    host = w._device_host(device)
    if not host:
        raise PortalRequestError(400, "Select a discovered or manual Cast receiver first.")
    return {"check_host": host}


def check_route(host: str) -> str:
    import network_route_ui
    import network_routes
    if not _CHECK.acquire(blocking=False):
        raise PortalRequestError(429, "A connection check is already running.")
    try:
        return network_route_ui.summary(network_routes.report(host))
    finally:
        _CHECK.release()


def finish(result: dict) -> dict:
    """Request-thread half: run the probe for a resolved host."""
    host = result.pop("check_host", None)
    if host:
        result["detail"] = check_route(host)
    return result


BUTTONS = ('<button type="button" class="secondary" id="hostReceiverCheck">Check connection</button>\n'
           '<button type="button" class="secondary" id="hostActivityClear">Clear activity</button>')
DETAIL = '<pre id="hostReceiverDetail" class="field-hint" hidden></pre>'
SCRIPT = r"""
(()=>{
const check=document.getElementById("hostReceiverCheck"),clear=document.getElementById("hostActivityClear");
const detail=document.getElementById("hostReceiverDetail"),status=document.getElementById("hostReceiverStatus");
if(!check||!clear||!detail||!status)return;
check.addEventListener("click",async()=>{
  check.disabled=true;detail.hidden=true;status.textContent="Checking the route to the selected receiver…";
  try{const d=await post("/api/receivers",{op:"check"});detail.textContent=d.detail||"";detail.hidden=!d.detail;status.textContent="Connection check finished."}
  catch(error){status.textContent=error.message||"Could not check the connection."}
  finally{check.disabled=false}
});
clear.addEventListener("click",async()=>{
  clear.disabled=true;
  try{await post("/api/receivers",{op:"clear_activity"});status.textContent="Activity cleared."}
  catch(error){status.textContent=error.message||"Could not clear activity."}
  finally{clear.disabled=false}
});
})();
"""
