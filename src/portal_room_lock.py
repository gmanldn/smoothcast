"""Host-only lock/unlock of the room for new guests (#2882, #2840, #2094). GTK-free.

Reached through ``POST /api/room/access`` (ops ``lock``, ``unlock``, ``status``);
the host check lives in ``portal_room_access.respond``. Join enforcement is
``participant_panel.Policy`` read per guest join, so a change applies to the next
join without a restart and never evicts guests already in the room.
"""
from __future__ import annotations

import json

OPS = ("lock", "unlock", "status")


def _policy(server):
    import participant_panel
    return participant_panel.Policy(server.guest_policy_path)


def write_lock(server, locked: bool) -> None:
    """Persist atomically via store.replace_bytes, keeping the stored default role.

    A corrupt or unreadable policy is replaced by a valid document, so the host
    can always recover by unlocking.
    """
    import store
    doc = {"default_role": _policy(server).default_role, "locked": bool(locked)}
    store.replace_bytes(server.guest_policy_path, json.dumps(doc, indent=2, sort_keys=True).encode("utf-8"))


def is_locked(server) -> bool:
    """Current lock state, read from the same policy the join check uses."""
    return bool(_policy(server).locked)


def toggle(server) -> bool:
    """Flip the lock and return the new state (desktop host control, #2887; no HTTP)."""
    target = not is_locked(server)
    write_lock(server, target)
    return target


def respond(handler, op: str) -> None:
    server = handler.server
    if op != "status":
        try:
            write_lock(server, op == "lock")
        except OSError:
            handler._error(500, "Could not save the room lock. Try again.")
            return
    handler._send(200, {"ok": True, "locked": bool(_policy(server).locked)})


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<section id="roomLockPanel" class="preference-map" hidden aria-labelledby="roomLockHeading">
<h4 id="roomLockHeading">Lock room</h4>
<p>A locked room refuses new guests. Guests already in the room stay, and playback continues.</p>
<p><button type="button" class="secondary" id="roomLockToggle" aria-pressed="false" disabled>Lock room</button>
<span id="roomLockState">Checking the room lock…</span></p>
<p id="roomLockStatus" role="status" aria-live="polite"></p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("roomLockPanel"),btn=document.getElementById("roomLockToggle");
const state=document.getElementById("roomLockState"),status=document.getElementById("roomLockStatus");
if(!box||!btn)return;
// Load once; while the host cannot answer, back off (2 s doubling to 60 s), one request
// at a time and never from a hidden tab (#3478). Until it has read the lock it claims
// no state and the toggle stays disabled; a failed read is shown (#3587).
let locked=false,loaded=false,inflight=false,failures=0,retryAt=0;
function show(v){
  locked=Boolean(v);btn.textContent=locked?"Unlock room":"Lock room";btn.setAttribute("aria-pressed",String(locked));
  state.textContent=locked?"Room is locked: new guests are refused.":"Room is open to new guests.";
}
function isHost(){const room=typeof lastRoom==="undefined"?null:lastRoom;return Boolean(room&&room.can_rename===true)}
async function sync(){
  box.hidden=!isHost();
  // An expired session has no token: asking would only be refused until the host rejoins.
  const signedOut=typeof csrf!=="undefined"&&!csrf;
  if(box.hidden||loaded||inflight||document.hidden||signedOut||Date.now()<retryAt)return;
  inflight=true;
  try{show((await post("/api/room/access",{op:"status"})).locked);loaded=true;failures=0;btn.disabled=false;status.textContent=""}
  catch(error){
    failures=Math.min(failures+1,5);retryAt=Date.now()+Math.min(60000,2000*2**failures);
    state.textContent="Lock state unknown.";status.textContent=(error.message||"Could not read the room lock.")+" Retrying…";
  }
  finally{inflight=false}
}
btn.addEventListener("click",async()=>{
  btn.disabled=true;
  try{show((await post("/api/room/access",{op:locked?"unlock":"lock"})).locked);status.textContent=""}
  catch(error){status.textContent=error.message||"Could not change the room lock."}
  btn.disabled=false;
});
setInterval(sync,2000);sync();
})();
</script></section>"""
