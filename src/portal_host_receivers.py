"""Shared receiver selection and host maintenance (#2175, #7640). GTK-free.

The desktop Devices tab offers "Add IP" (a Google Cast receiver that mDNS did
not find) and "Scan again". Room sessions can select and scan; the host can add manual addresses through
``POST /api/receivers``. Validation and the saved-target rule live here; the
change itself runs on the app owner, with the desktop's own safety rule that a
receiver is never switched while SmoothCast owns a cast.
"""
from __future__ import annotations

import portal_receiver_diagnostics as diagnostics

MAX_TARGETS = 32
MAX_ADDRESS = 64
_INVALID_ADDRESS = "Enter a valid private IPv4 address for a Google Cast receiver."


def remember_manual_target(cfg: dict, address: object) -> str:
    """Validate *address* and make it the selected saved Cast target; returns it.

    Raises ``ValueError`` for anything but a private unicast IPv4 address.
    """
    import cast_contract
    from settings import TargetSettings
    if not isinstance(address, str) or len(address) > MAX_ADDRESS:
        raise ValueError(_INVALID_ADDRESS)
    try:
        target = cast_contract.validate_manual_target(address)
    except ValueError as exc:
        raise ValueError(_INVALID_ADDRESS) from exc
    targets = list(TargetSettings.from_config(cfg).cast_targets)
    if target not in targets:
        targets.append(target)
    cfg["cast_targets"] = targets[-MAX_TARGETS:]
    cfg["device"] = target
    cfg["device_uuid"] = ""  # A manual address does not claim a discovered identity.
    return target


def _owns_playback(w) -> bool:
    return bool(getattr(w, "session", None) is not None or getattr(w, "busy", False)
                or getattr(w, "_cast_starting", False) or getattr(w, "external", None))


def operation_capability(op: object) -> str:
    """Only existing receiver selection and discovery are shared-room controls."""
    return "room:write" if op in ("list", "select", "scan") else "room:host"


def apply(w, payload: dict) -> dict:
    """Run one receiver operation on the app owner."""
    from portal_errors import PortalRequestError
    current = getattr(w, "_portal", None)
    key = payload.get("_portal_auth_key")
    op = payload.get("op")
    if current is None or not current.server.session_key_has_capability(key, operation_capability(op)):
        raise PortalRequestError(403, "Receiver action requires room control or host access")
    selector = getattr(w, "receivers", None)
    if selector is not None and isinstance(op, str) and op in selector.OPS:  # headless daemon: list / select
        return selector.apply(op, payload)
    if op == "scan":
        w.scan_devices()
        return {"scanning": True}
    if op in diagnostics.OPS:
        return diagnostics.run(w, current.server, op)
    if op == "add":
        if _owns_playback(w):
            raise PortalRequestError(409, "Stop this cast before switching receivers.")
        try:
            target = remember_manual_target(w.cfg, payload.get("address"))
        except ValueError:
            raise PortalRequestError(400, _INVALID_ADDRESS) from None
        import config_persistence
        config_persistence.save_config(w.cfg)
        w._scan_done(w.devices)
        w._poll_device()
        return {"added": target}
    raise PortalRequestError(400, "Unknown receiver action.")


class _Owner:
    """Lets the shared owner dispatcher run ``apply`` without a new dispatch branch."""

    def __init__(self, w) -> None:
        self._w = w

    def __getattr__(self, name: str):
        return getattr(self._w, name)

    def _portal_handle(self, _operation: str, payload: dict) -> dict:
        return apply(self._w, payload)


def dispatch(w, payload: dict) -> object:
    """Serialise onto the app owner through the one portal dispatcher."""
    import portal_dispatch
    return portal_dispatch.dispatch(_Owner(w), "host_receivers", payload)


def respond(handler, body: dict) -> None:
    """Answer authenticated receiver operations with operation-level authorization."""
    from portal_errors import PortalRequestError
    server = handler.server
    token = handler._cookie_token()
    if server.session_participant(token) is None:
        handler._error(401, "Session expired")
        return
    key = server._session_key(token or "")
    if not server.session_key_has_capability(key, operation_capability(body.get("op"))):
        handler._error(403, "Receiver action requires room control or host access")
        return
    payload = {key: body[key] for key in ("op", "address", "id") if key in body}
    payload["_portal_auth_key"] = key
    try:
        result = server.dispatch("host_receivers", payload)
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))
        return
    except OSError:
        handler._error(500, "Could not save the receiver.")
        return
    try:
        result = diagnostics.finish(result if isinstance(result, dict) else {})
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))
        return
    except OSError:
        handler._error(502, "The connection check could not run.")
        return
    handler._send(200, {"ok": True, **result})


def panel_html() -> str:
    panel = _PANEL.replace("</form>", diagnostics.BUTTONS + "</form>\n" + diagnostics.DETAIL, 1)
    return panel.replace("</section>", "<script type=\"text/javascript\">" + diagnostics.SCRIPT + "</script></section>")


_PANEL = r"""
<section id="hostReceiversPanel" class="preference-map" hidden aria-labelledby="hostReceiversHeading">
<h4 id="hostReceiversHeading">Receivers</h4>
<p>Select a shared receiver or scan again when a TV or speaker is missing. The host can add a private IPv4 address and run maintenance.</p>
<form id="hostReceiverForm" class="queue-actions">
<input id="hostReceiverAddress" type="text" inputmode="decimal" maxlength="15" autocomplete="off" aria-label="Google Cast receiver IPv4 address" placeholder="192.168.1.40" required hidden>
<button type="submit" id="hostReceiverAdd" hidden>Add receiver</button>
<button type="button" class="secondary" id="hostReceiverScan">Scan again</button></form>
<ul id="hostReceiverList" class="queue-actions" hidden></ul>
<p id="hostReceiverStatus" role="status" aria-live="polite"></p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("hostReceiversPanel"),form=document.getElementById("hostReceiverForm");
const input=document.getElementById("hostReceiverAddress"),add=document.getElementById("hostReceiverAdd");
const scan=document.getElementById("hostReceiverScan"),status=document.getElementById("hostReceiverStatus");
if(!box||!form||!input||!scan)return;
function gate(){
  const room=typeof lastRoom==="undefined"?null:lastRoom,host=room?.can_rename===true;
  const hide=!(host||room?.can_manage_receivers===true);
  if(box.hidden!==hide)box.hidden=hide;
  for(const el of [input,add,...["hostReceiverCheck","hostActivityClear","hostFilmCheck"].map(id=>document.getElementById(id))]){
    if(el&&el.hidden===host)el.hidden=!host;
  }
}
form.addEventListener("submit",async event=>{
  event.preventDefault();add.disabled=true;
  try{
    const d=await post("/api/receivers",{op:"add",address:input.value.trim()});
    status.textContent="Added "+d.added+" and selected it; checking the receiver.";input.value="";
  }catch(error){status.textContent=error.message||"Could not add that receiver."}
  finally{add.disabled=false}
});
scan.addEventListener("click",async()=>{
  scan.disabled=true;
  try{await post("/api/receivers",{op:"scan"});status.textContent="Scanning for receivers…"}
  catch(error){status.textContent=error.message||"Could not start a scan."}
  finally{setTimeout(()=>{scan.disabled=false},3000)}
});
const list=document.getElementById("hostReceiverList");
let busy=false,wait=4000;
// Poll only while this panel is on screen in a visible tab; back off while the host is unreachable.
function shown(){return !box.hidden&&!document.hidden&&box.offsetParent!==null}
async function receivers(){
  if(busy||!list||!shown())return true;
  busy=true;
  try{
    const d=await post("/api/receivers",{op:"list"});
    list.replaceChildren(...(d.receivers||[]).map(r=>{
      const li=document.createElement("li"),b=document.createElement("button");
      b.type="button";b.className="secondary";b.disabled=!r.selectable||r.selected;
      b.textContent=r.selected?r.name+" (in use)":r.name+(r.selectable?"":" (not available yet)");
      if(r.note)b.title=r.note;
      b.addEventListener("click",async()=>{
        try{await post("/api/receivers",{op:"select",id:r.id});status.textContent="Using "+r.name+".";receivers()}
        catch(error){status.textContent=error.message||"Could not switch receivers."}
      });
      li.append(b);return li}));
    list.hidden=!(d.receivers||[]).length;
    return true;
  }catch(_){list.hidden=true;return false}
  finally{busy=false}
}
async function tick(){gate();wait=await receivers()?4000:Math.min(wait*2,60000);setTimeout(tick,wait)}
tick();
setInterval(gate,2000);
})();
</script></section>"""
