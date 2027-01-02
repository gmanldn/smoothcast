"""Portal glue for the optional TMDB key (#7708, #8908): where to watch, film posters and
synopses, host-only key route, key panel.

The key is write-only over HTTP: responses carry ``configured`` (yes/no) and nothing else.
"""
from __future__ import annotations

from collections import OrderedDict
import threading
import time

import find_classify
import find_film_tmdb
import find_query
import find_watch

QUERY_MAX = 200
ART_PATH = "/api/external/artwork?token="
MAX_POSTERS = 32
MAX_ART_PER_KIND = 6  # open groups load at once: stay inside the read throttle
_POSTER_SLOTS = threading.BoundedSemaphore(2)  # leaves candidate_art capacity for identify
_CREATE = threading.Lock()


def _art_state(server):
    """``(receipts, poster bytes)`` held on the server."""
    with _CREATE:
        found = getattr(server, "find_art", None)
        if found is None:
            found = server.find_art = (find_film_tmdb.Receipts(), OrderedDict())
    return found


def _title_lookup_allowed(server) -> bool:
    """The owner's online title lookup switch; a host that cannot say means off."""
    allowed = getattr(server, "title_lookup_enabled", None)
    return callable(allowed) and allowed() is True


def catalogue_art(server, owner: str, works: list) -> list:
    """Swap catalogue art addresses for receipts; with title lookups off, drop them."""
    from portal_catalogue_art import image_url  # the same gate send_art fetches through

    allowed = _title_lookup_allowed(server)
    out, issued = [], {}
    for work in works:
        if "art_url" in work:
            url = image_url(work["art_url"])
            work = {key: value for key, value in work.items() if key != "art_url"}
            kind = work.get("kind")
            if allowed and url and issued.get(kind, 0) < MAX_ART_PER_KIND:
                issued[kind] = issued.get(kind, 0) + 1
                work["poster"] = ART_PATH + _art_state(server)[0].issue(owner, url)
        out.append(work)
    return out


def _mark_due(server, works: list, fetcher) -> list:
    """Films dated this year that are not out yet, by exact date (#10295)."""
    if fetcher is None or not any(work.get("wikidata_id") for work in works):
        return works
    provider = getattr(server, "link_readiness_provider", None)
    verified = getattr(provider, "_read_only_verified", None)
    if not callable(verified) or not verified("curl", getattr(provider, "search_curl", None)):
        return works
    import task_runtime  # first use: keep both off the start-up import path
    import wikimedia_duration
    with _CREATE:
        dates = getattr(server, "film_dates", None)
        if dates is None:
            dates = server.film_dates = wikimedia_duration.FilmDates()
    deadline = time.monotonic() + wikimedia_duration._DATES_BUDGET
    fetch = fetcher(provider, lambda: time.monotonic() >= deadline, deadline)
    return dates.mark(works, fetch, task_runtime.shared())


def enrich_works(server, owner: str, works: list, fetcher=None) -> list:
    """Films marked when not out yet, then listed last; TMDB adds a synopsis and an opaque poster address.

    ``fetcher(provider, cancelled, deadline)`` makes the catalogue transport for exact dates.
    """
    if not _title_lookup_allowed(server):
        return works
    return find_query.unreleased_last(_tmdb_details(server, owner, _mark_due(server, works, fetcher)))


def _tmdb_details(server, owner: str, works: list) -> list:
    """Film works with TMDB synopsis and an opaque poster address; never a remote URL."""
    if not available(server):
        return works
    out = []
    for work in service(server).film_details(works):
        url = work.get("poster_url")
        if url or (work.get("kind") == "film" and work.get("description")):
            work = {key: value for key, value in work.items() if key != "poster_url"}
            work["details_source"] = "TMDB"
            if url:
                work["poster"] = ART_PATH + _art_state(server)[0].issue(owner, url)
        out.append(work)
    return out


YOUTUBE_THUMB = "https://i.ytimg.com/vi/"


def _thumbnails(server, owner: str, rows: list) -> list:
    """Name each video's thumbnail by receipt: the page never contacts YouTube itself."""
    provider = getattr(server, "link_readiness_provider", None)
    if not getattr(provider, "launcher", None) or not getattr(provider, "search_curl", None):
        return rows
    issue = _art_state(server)[0].issue
    return [{**row, "thumb": ART_PATH + issue(owner, f"{YOUTUBE_THUMB}{row['id']}/hqdefault.jpg")}
            for row in rows]


def decorate(server, owner: str, handler_name: str, payload: dict, fetcher=None) -> None:
    """Add catalogue artwork and what the TMDB key provides to one finished Find reply."""
    if handler_name == "search_youtube":
        payload["results"] = _thumbnails(server, owner, payload["results"])
    if handler_name not in {"search_magnets", "search_magnets_stream"}:
        return
    if payload.get("works"):
        payload["works"] = enrich_works(server, owner, catalogue_art(server, owner, payload["works"]), fetcher)
    if available(server):
        payload["watch_available"] = True


def send_art(handler, owner: str, token: str):
    """One TMDB or catalogue picture for a receipt issued to this session."""
    server = handler.server
    receipts, held = _art_state(server)
    url = receipts.url_for(owner, token)
    art = None
    video = url is not None and url.startswith(YOUTUBE_THUMB)  # issued by an allowed video search
    if url is not None and (video or _title_lookup_allowed(server)) and _POSTER_SLOTS.acquire(timeout=5):
        try:
            art = held.get(url)
            if art is None:
                if video:
                    from portal_cover_external import ExternalCover, fetch_external as fetch
                    wanted = ExternalCover(url, "", None, "")
                else:
                    from portal_catalogue_art import candidate_art as fetch
                    wanted = url
                art = fetch(wanted, getattr(server, "link_readiness_provider", None),
                            lambda: not server.session_key_active(owner))
                if art is not None:
                    held[url] = art
                    while len(held) > MAX_POSTERS:
                        held.popitem(last=False)
        finally:
            _POSTER_SLOTS.release()
    if art is None:
        return handler._error(404, "Artwork is no longer available.")
    return handler._send(200, art.data, content_type=art.mime)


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
    import portal_media_servers_js
    return _PANEL + portal_media_servers_js.PANEL


_PANEL = r"""
<section id="tmdbPanel" class="preference-map" hidden aria-labelledby="tmdbHeading">
<h4 id="tmdbHeading">Movie discovery, where to watch, posters and synopses</h4>
<p>Optional. Add a free TMDB API key for an additional independent movie search source, streaming providers, film posters and synopses with Find results. Searched titles are sent to TMDB; turning off online title lookup stops movie discovery, posters and synopses. The key stays on this computer and is never shown again.</p>
<form id="tmdbForm" class="queue-actions">
<input id="tmdbKey" type="password" maxlength="64" autocomplete="off" spellcheck="false" aria-label="TMDB API key" title="Why use it: enable additional film discovery, artwork and viewing-provider metadata. Your searches are sent to TMDB." placeholder="TMDB API key">
<button type="submit" id="tmdbSave" title="Why use it: enable TMDB with this key without displaying the stored secret.">Save key</button>
<button type="button" class="secondary" id="tmdbClear" title="Why use it: disable TMDB requests and remove the saved key from this computer.">Remove key</button></form>
<p id="tmdbStatus" role="status" aria-live="polite">Checking the saved key…</p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("tmdbPanel"),form=document.getElementById("tmdbForm");
const input=document.getElementById("tmdbKey"),status=document.getElementById("tmdbStatus");
if(!box||!form||!input||!status)return;
let loaded=false,retryAt=0;
const show=d=>{status.textContent="Configured: "+(d&&d.configured===true?"yes":"no")};
async function load(){
  try{
    const response=await fetch("/api/settings/tmdb",{credentials:"same-origin"});
    if(!response.ok)throw new Error("unavailable");
    show(await response.json());
  }catch(e){status.textContent="Could not read the setting. Retrying.";loaded=false;retryAt=Date.now()+15000}
}
async function save(key){
  try{show(await post("/api/settings/tmdb",{key}));input.value=""}catch(e){status.textContent=e.message||"Could not save the key."}
}
form.addEventListener("submit",event=>{event.preventDefault();void save(input.value.trim())});
document.getElementById("tmdbClear").addEventListener("click",()=>{void save("")});
setInterval(()=>{
  const host=typeof lastRoom!=="undefined"&&lastRoom?.can_rename===true;
  if(box.hidden===host)box.hidden=!host;
  if(host&&!loaded&&Date.now()>=retryAt){loaded=true;void load()}
  if(!host)loaded=false;
},1500);
})();
</script></section>"""
