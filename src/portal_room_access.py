"""Host-only room access controls for the web Settings pane (#2156, #2094). GTK-free.

The desktop Room tab offers "Remove guest" and "Sign everyone out". This module
gives the host browser session the same two operations through
``POST /api/room/access``. Both call the portal server's own revocation methods,
so they need no window and keep working when the native surface retires (#2007).
Playback, the queue and the receiver are never touched.
"""
from __future__ import annotations

import json

MAX_ID = 64


def _policy(server):
    import participant_panel
    return participant_panel.Policy(server.guest_policy_path)


def _write_lock(server, locked: bool) -> None:
    """Persist the lock atomically via store.replace_bytes (#2882).

    Keeps the stored default guest role; a corrupt or unreadable policy is
    replaced by a valid document, so the host can always recover by unlocking.
    """
    import store
    role = _policy(server).default_role
    payload = json.dumps({"default_role": role, "locked": bool(locked)}, indent=2, sort_keys=True)
    store.replace_bytes(server.guest_policy_path, payload.encode("utf-8"))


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
    if op in ("lock", "unlock", "status"):
        if op != "status":
            try:
                _write_lock(server, op == "lock")
            except OSError:
                handler._error(500, "Could not save the room lock. Try again.")
                return
        handler._send(200, {"ok": True, "locked": bool(_policy(server).locked)})
        return
    if op == "remove":
        target = body.get("participant_id")
        if not isinstance(target, str) or not 0 < len(target) <= MAX_ID:
            handler._error(400, "Choose a guest from the list.")
            return
        if target == participant_id:
            handler._error(400, "You cannot remove yourself. Use Sign everyone out instead.")
            return
        handler._send(200, {"ok": True, "removed": server.revoke_participant(target) > 0})
        return
    if op == "sign_out_all":
        if body.get("confirmed") is not True:
            handler._error(400, "Confirm before signing everyone out.")
            return
        pin = server.revoke_all()
        rotated = getattr(server, "pin_rotated", None)
        if callable(rotated):
            rotated(pin)  # keep the host object's copy of the PIN in step
        # The reply never carries the new PIN: this session has just been signed out too.
        handler._send(200, {"ok": True, "signed_out": True})
        return
    handler._error(400, "Unknown room access action.")


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<section id="roomAccessPanel" class="preference-map" hidden aria-labelledby="roomAccessHeading">
<h4 id="roomAccessHeading">Room access</h4>
<p>Remove one guest, or sign everyone out and change the House PIN. The current film, Up Next and the receiver keep playing.</p>
<p><button type="button" class="secondary" id="roomLockToggle" aria-pressed="false">Lock room</button>
<span id="roomLockState">Room is open to new guests.</span></p>
<ul id="roomAccessList" class="host-folder-list"></ul>
<div class="queue-actions"><button type="button" class="secondary" id="roomAccessSignOutAll">Sign everyone out</button></div>
<p id="roomAccessStatus" role="status" aria-live="polite"></p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("roomAccessPanel"),list=document.getElementById("roomAccessList");
const status=document.getElementById("roomAccessStatus"),all=document.getElementById("roomAccessSignOutAll");
if(!box||!list||!all)return;
let shown="";
const lockBtn=document.getElementById("roomLockToggle"),lockState=document.getElementById("roomLockState");
let locked=false;
function showLock(v){
  locked=Boolean(v);if(!lockBtn||!lockState)return;
  lockBtn.textContent=locked?"Unlock room":"Lock room";lockBtn.setAttribute("aria-pressed",String(locked));
  lockState.textContent=locked?"Room is locked: new guests are refused. Guests already in the room stay.":"Room is open to new guests.";
}
async function syncLock(){try{showLock((await post("/api/room/access",{op:"status"})).locked)}catch(error){}}
if(lockBtn)lockBtn.addEventListener("click",async()=>{
  lockBtn.disabled=true;
  try{showLock((await post("/api/room/access",{op:locked?"unlock":"lock"})).locked);status.textContent=""}
  catch(error){status.textContent=error.message||"Could not change the room lock."}
  lockBtn.disabled=false;
});
syncLock();
async function remove(person,button){
  button.disabled=true;
  try{
    const d=await post("/api/room/access",{op:"remove",participant_id:person.id});
    status.textContent=d.removed?person.name+" was removed; playback continues.":"That guest has already left.";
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
    await post("/api/room/access",{op:"sign_out_all",confirmed:true});
    status.textContent="Everyone was signed out. Reloading…";setTimeout(()=>location.reload(),1200);
  }catch(error){status.textContent=error.message||"Could not sign everyone out.";all.disabled=false}
});
setInterval(render,2000);render();
})();
</script></section>"""
