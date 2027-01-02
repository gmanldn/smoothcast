"""Host-only room access controls for the web Settings pane (#2156, #2094). GTK-free.

The desktop Room tab offers "Remove guest" and "Sign everyone out". This module
gives the host browser session the same two operations through
``POST /api/room/access``. Both call the portal server's own revocation methods,
so they need no window and keep working when the native surface retires (#2007).
Playback, the queue and the receiver are never touched.
"""
from __future__ import annotations
import portal_room_lock

MAX_ID = 64


def _unsaved(server) -> dict:
    from portal_sign_ins import unsaved_notice  # first use: keep it off the start-up import path
    return unsaved_notice(server)


def respond(handler, body: dict) -> None:
    """Answer ``POST /api/room/access`` for the host session; guests get 403."""
    server = handler.server
    token = handler._cookie_token()
    participant_id = server.session_participant(token)
    if participant_id is None:
        handler._error(401, "Session expired")
        return
    if not server.session_is_host(token):
        handler._error(403, "Only the host computer can change who is in this room")
        return
    op = body.get("op")
    if op in portal_room_lock.OPS:
        return portal_room_lock.respond(handler, op)
    if op == "remove":
        target = body.get("participant_id")
        if not isinstance(target, str) or not 0 < len(target) <= MAX_ID:
            handler._error(400, "Choose a guest from the list.")
            return
        if target == participant_id:
            handler._error(400, "You cannot remove yourself. Use Sign everyone out instead.")
            return
        return handler._send(200, {"ok": True, "removed": server.revoke_participant(target) > 0,
                                   **_unsaved(server)})
    if op == "sign_out_all":
        if body.get("confirmed") is not True:
            handler._error(400, "Confirm before signing everyone out.")
            return
        try:
            pin = server.revoke_all()
        except OSError:
            handler._error(503, "Could not clear the previous room's saved matches. Retry sign-out.")
            return
        rotated = getattr(server, "pin_rotated", None)
        if callable(rotated):
            rotated(pin)  # keep the host object's copy of the PIN in step
        # The reply never carries the new PIN: this session has just been signed out too.
        return handler._send(200, {"ok": True, "signed_out": True, **_unsaved(server)})
    handler._error(400, "Unknown room access action.")


def panel_html() -> str:
    return _PANEL + portal_room_lock.panel_html()


def people_html() -> str:
    """The same host-only controls under People (#3554): own ids, same route and confirm."""
    return _TEMPLATE.replace("__ID__", "peopleAccess")


_TEMPLATE = r"""
<section id="__ID__Panel" class="preference-map" hidden aria-labelledby="__ID__Heading">
<h4 id="__ID__Heading">Room access</h4>
<p>Remove one guest, or sign everyone out and change the House PIN. What's playing and Up Next keep going on the TV or speaker.</p>
<ul id="__ID__List" class="host-folder-list"></ul>
<div class="queue-actions"><button type="button" class="secondary" id="__ID__SignOutAll">Sign everyone out</button></div>
<p id="__ID__Status" role="status" aria-live="polite"></p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("__ID__Panel"),list=document.getElementById("__ID__List");
const status=document.getElementById("__ID__Status"),all=document.getElementById("__ID__SignOutAll");
if(!box||!list||!all)return;
let shown="";
async function remove(person,button){
  button.disabled=true;
  try{
    const d=await post("/api/room/access",{op:"remove",participant_id:person.id});
    status.textContent=d.removed?person.name+" was removed; playback continues.":"That guest has already left.";if(d.unsaved)status.textContent+=" "+d.unsaved;
  }catch(error){status.textContent=error.message||"Could not remove that guest.";button.disabled=false}
}
function render(){
  const room=typeof lastRoom==="undefined"?null:lastRoom;
  const host=Boolean(room&&room.can_rename===true);
  box.hidden=!host;
  if(!host)return;
  const me=room.me&&room.me.id,people=(Array.isArray(room.participants)?room.participants:[]).filter(p=>p.id!==me);
  const key=people.map(p=>p.id+":"+p.name).join("|");
  if(key===shown&&list.childElementCount)return;
  shown=key;
  if(!people.length){const li=document.createElement("li");li.textContent="No guests are connected.";list.replaceChildren(li);return}
  list.replaceChildren(...people.map(person=>{
    const li=document.createElement("li"),name=document.createElement("span"),button=document.createElement("button");
    name.textContent=person.name+" ";button.type="button";button.className="secondary";button.textContent="Remove guest";
    button.setAttribute("aria-label","Remove guest "+person.name);
    button.addEventListener("click",()=>void remove(person,button));
    li.append(name,button);return li}));
}
all.addEventListener("click",async()=>{
  if(!confirm("Sign everyone out? Every connected browser, including this one, is signed out and the House PIN changes. Playback continues."))return;
  all.disabled=true;
  try{
    const d=await post("/api/room/access",{op:"sign_out_all",confirmed:true});
    if(d.unsaved){status.textContent="Everyone was signed out. "+d.unsaved+" Then reload this page.";return}
    status.textContent="Everyone was signed out. Reloading…";setTimeout(()=>location.reload(),1200);
  }catch(error){status.textContent=error.message||"Could not sign everyone out.";all.disabled=false}
});
setInterval(render,2000);render();
})();
</script></section>"""
_PANEL = _TEMPLATE.replace("__ID__", "roomAccess")  # Settings keeps its ids
