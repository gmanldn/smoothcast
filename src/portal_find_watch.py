"""Portal glue for Find "Where to watch" (#7708): lookup route, host-only key route, key panel.

The key is write-only over HTTP: responses carry ``configured`` (yes/no) and nothing else.
"""
from __future__ import annotations

import find_classify
import find_watch

QUERY_MAX = 200


def service(server) -> find_watch.WatchService:
    found = getattr(server, "find_watch", None)
    if found is None:
        found = server.find_watch = find_watch.WatchService()
    return found


def available(server) -> bool:
    try:
        return service(server).configured()
    except Exception:  # noqa: BLE001 - a bad key file only means "off"
        return False


def lookup(handler, body: dict) -> None:
    q, kind = body.get("q"), body.get("kind")
    if not isinstance(q, str) or not 0 < len(q) <= QUERY_MAX:
        return handler._error(400, "Enter a title to look up.")
    svc = service(handler.server)
    if not svc.configured():
        return handler._send(200, {"ok": True, "configured": False, "providers": []})
    found = find_classify.classify(q, getattr(handler.server, "find_lookup", None), kind)
    try:
        rows = svc.providers(q, found.get("kind"))
    except Exception:  # noqa: BLE001 - never surface provider detail
        rows = []
    return handler._send(200, {"ok": True, "configured": True, "providers": rows})


def read_key(handler) -> None:
    return handler._send(200, {"ok": True, "configured": available(handler.server)})


def save_key(handler, body: dict) -> None:
    try:
        configured = service(handler.server).set_key(body.get("key"))
    except ValueError as exc:
        return handler._error(400, str(exc))
    except OSError:
        return handler._error(503, "Could not save the TMDB key.")
    return handler._send(200, {"ok": True, "configured": configured})


def panel_html() -> str:
    return _PANEL


_PANEL = r"""
<section id="tmdbPanel" class="preference-map" hidden aria-labelledby="tmdbHeading">
<h4 id="tmdbHeading">Where to watch</h4>
<p>Optional. Add a free TMDB API key to show streaming providers next to Find results. The key stays on this computer and is never shown again.</p>
<form id="tmdbForm" class="queue-actions">
<input id="tmdbKey" type="password" maxlength="64" autocomplete="off" spellcheck="false" aria-label="TMDB API key" placeholder="TMDB API key">
<button type="submit" id="tmdbSave">Save key</button>
<button type="button" class="secondary" id="tmdbClear">Remove key</button></form>
<p id="tmdbStatus" role="status" aria-live="polite">Configured: no</p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("tmdbPanel"),form=document.getElementById("tmdbForm");
const input=document.getElementById("tmdbKey"),status=document.getElementById("tmdbStatus");
if(!box||!form||!input||!status)return;
let loaded=false;
const show=d=>{status.textContent="Configured: "+(d&&d.configured===true?"yes":"no")};
async function load(){
  try{show(await (await fetch("/api/settings/tmdb",{credentials:"same-origin"})).json());loaded=true}catch(e){status.textContent="Could not read the setting."}
}
async function save(key){
  try{show(await post("/api/settings/tmdb",{key}));input.value=""}catch(e){status.textContent=e.message||"Could not save the key."}
}
form.addEventListener("submit",event=>{event.preventDefault();void save(input.value.trim())});
document.getElementById("tmdbClear").addEventListener("click",()=>{void save("")});
setInterval(()=>{
  const host=typeof lastRoom!=="undefined"&&lastRoom?.can_rename===true;
  if(box.hidden===host)box.hidden=!host;
  if(host&&!loaded){loaded=true;void load()}
  if(!host)loaded=false;
},1500);
})();
</script></section>"""
