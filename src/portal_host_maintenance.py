"""Host-only maintenance routes that the native Preferences window offered (#2094).

``POST /api/update {"action": "diagnostics"}`` writes the redacted diagnostics
bundle on the SmoothCast computer (same writer as the desktop "Save diagnostics
bundle" row); the host session only, guests get 403. ``GET /api/update`` carries
the "What's new" list from the local changelog as ``notes``. The response never carries
a host filesystem path, only the file name and a fixed description of where it
lands.
"""
from __future__ import annotations

import os
import pathlib
import threading

import portal_host_session

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_write_lock = threading.Lock()


def _is_host(handler) -> bool:
    return portal_host_session.is_host(handler)


def write_diagnostics() -> dict:
    """Write the bundle; one at a time so repeated clicks cannot pile up writers."""
    import diagnose_bundle
    import paths
    if not _write_lock.acquire(blocking=False):
        return {"ok": False, "status": 409, "error": "A diagnostics bundle is already being saved"}
    try:
        try:
            saved = diagnose_bundle.write_default(paths.cache_dir(), paths.home())
        except OSError as exc:
            return {"ok": False, "status": 500,
                    "error": f"Could not save: {exc.strerror or 'write failed'}"}
        return {"ok": True, "status": 200, "file": saved.name,
                "where": "the home folder on the SmoothCast computer",
                "note": "Media paths and tokens are removed. Nothing is sent anywhere."}
    finally:
        _write_lock.release()


def release_notes() -> list[str]:
    import update_release_notes
    return update_release_notes.load(_ROOT)


_link_lock = threading.Lock()
_link = {"state": "idle", "message": ""}


def link_setup_status() -> dict:
    """Progress of the isolation setup for the Settings pane; never includes host paths."""
    import link_auto
    import link_diagnostics
    import link_provision
    reason = link_provision.unsupported_reason()
    limit = _ubuntu_limit()
    auto = link_auto.status()
    with _link_lock:
        # What SmoothCast does by itself is newer than the result of an earlier press.
        newer = auto["message"] if _link["state"] != "running" and not limit else ""
        return {**_link, "supported": not reason, "peer_supported": not (reason or limit or link_provision.magnets_unsupported()),
                "message": newer or _link["message"] or (
                    "Not available here: " + reason + "." if reason else limit or link_diagnostics.download_tools_notice())}


def _ubuntu_limit() -> str:
    """A sentence for a computer where Ubuntu rules out the peer worker, else empty."""
    import link_ubuntu_limit
    text = link_ubuntu_limit.namespace_block_text(link_ubuntu_limit.namespace_block())
    return text + "." if text else ""


_READINESS_TEXT = {
    "ready": "Isolation qualified and this room can now download links.",
    "owner_off": "Isolation qualified, but link downloads are off in Settings. "
                 "Turn them on there; SmoothCast will not change it for you.",
    "deferred": "Isolation qualified. The new worker will be rechecked when current downloads finish; playback is not interrupted.",
    "restart_needed": "Isolation qualified, but this room is still running with the old worker. "
                      "Restart SmoothCast on the host at a quiet moment to use it.",
    "search_only": "Isolation qualified, but this room can search only; downloads are not ready. "
                   "Check the missing tools in Settings, then retry setup.",
    "unavailable": "Isolation qualified, but this room is stopping or unavailable. Restart SmoothCast on the host.",
}


def _peer_room_message(room) -> str:
    """Qualification is not proof the running room can admit a download."""
    provider = getattr(room, "link_readiness_provider", None)
    kinds = getattr(provider, "kinds", None)
    if kinds is not None and "magnet" not in kinds:
        return ("BitTorrent worker qualified. Owner permission is off in this room; "
                "review Shared room settings and restart the room when idle if enabled.")
    jobs = getattr(room, "link_jobs", None)
    if jobs is not None and jobs.capabilities().get("magnet") is True:
        return "BitTorrent worker qualified and available in this room."
    if "magnet" in getattr(room, "link_deferred_kinds", ()):
        return ("BitTorrent worker qualified. Current downloads are still using the existing worker. "
                "The new worker will be rechecked when they finish; no restart is needed while waiting.")
    if "magnet" in getattr(room, "link_restart_kinds", ()):
        return ("BitTorrent worker qualified, but downloads are not available in this room: it is still "
                "running with its earlier worker. Existing jobs were preserved. "
                "Restart SmoothCast on the host at a quiet moment.")
    if kinds is None:
        return ("BitTorrent worker qualified; live room readiness could not be confirmed. "
                "Check the room worker in Maintenance.")
    return ("BitTorrent worker qualified, but downloads are not available in this room yet. "
            "Existing jobs were preserved. Check worker diagnostics; restart the room when idle if needed.")


def start_link_setup(on_ready=None, *, peer=False, room=None) -> dict:
    """Install and attack-test the link-isolation launcher off the request thread."""
    import link_auto
    import link_setup
    if peer:
        reason = link_setup.link_provision.unsupported_reason(peer=True)
        if reason:
            return {"ok": False, "status": 409, "error": "BitTorrent setup unavailable: " + reason + "."}
    elif link_setup.link_provision.unsupported_reason():
        return {"ok": False, "status": 409, "error": link_setup_status()["message"]}
    with _link_lock:
        if _link["state"] == "running":
            return {"ok": False, "status": 409, "error": "Link isolation setup is already running"}
        _link.update(state="running", message="Testing isolation… this takes a few seconds.")

    def done(ok: bool, text: str) -> None:
        if ok:
            try:
                if peer:
                    if callable(on_ready):
                        on_ready()
                    text = _peer_room_message(room)
                elif callable(on_ready):
                    state = on_ready()
                    text = _READINESS_TEXT.get(state, text)
                    limit = _ubuntu_limit()
                    if limit:  # no retry or missing tool can add downloads here
                        text = ("Isolation qualified. " if state == "search_only" else text + " ") + limit
                else:
                    text = ("Isolation qualified, but this room cannot report download readiness. "
                            "Restart SmoothCast on the host, then check downloads.")
            except Exception:  # noqa: BLE001 - report failure without exposing paths
                ok, text = False, "Isolation qualified but room worker refresh failed. Retry setup."
        with _link_lock:
            _link.update(state="ok" if ok else "failed", message=link_auto.without_paths(text))

    if peer:
        link_setup.start_setup(done, peer=True)
    else:
        link_setup.start_setup(done)
    return {"ok": True, "status": 202, "state": "running"}


def link_setup_response(handler) -> None:
    """Answer ``POST /api/update {action: link_setup}`` for the host session only."""
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    peer = getattr(handler, "_body_cache", {}).get("peer", False)
    if type(peer) is not bool:
        handler._error(400, "Invalid link isolation setup mode")
        return
    result = start_link_setup(getattr(handler.server, "refresh_link_readiness", None),
                              peer=peer, room=handler.server)
    if result.pop("ok"):
        handler._send(result.pop("status"), {"ok": True, **result})
    else:
        handler._error(result["status"], result["error"])


def browse_response(handler) -> None:
    """Answer ``POST /api/update {action: browse, path}``: sub-folders, host session only."""
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    import portal_host_folders
    try:
        handler._send(200, {"ok": True, **portal_host_folders.browse(
            handler._body_cache.get("path"),
            files=handler._body_cache.get("files") if handler._body_cache.get("files") in (True, "playlist") else False)})
    except portal_host_folders.FolderError as exc:
        handler._error(400, str(exc))


def _owner_state(handler, operation: str, payload: dict) -> dict | None:
    """Run one owner operation, answering a civil error if it returns no mapping.

    The owner answers with the new state as a mapping. A differently wired host
    can return something else, and that must fail as one polite message rather
    than an unhandled ``TypeError`` raised while building the response body.
    """
    from portal_errors import PortalRequestError
    try:
        state = handler.server.dispatch(operation, payload)
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))
        return None
    if not isinstance(state, dict):
        handler._error(500, "SmoothCast could not read that setting just now.")
        return None
    return state


def folders_response(handler) -> None:
    """Answer ``POST /api/update {action: folders, op, ...}`` through the app owner."""
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    body = handler._body_cache
    if not isinstance(body.get("op"), str):
        handler._error(400, "Unknown folder action.")
        return
    payload = {k: body[k] for k in ("op", "id", "path", "label", "kind", "shared") if k in body}
    payload["_portal_auth_key"] = handler.server._session_key(handler._cookie_token() or "")
    state = _owner_state(handler, "host_folders", payload)
    if state is not None:
        handler._send(200, {"ok": True, **state})


_BENCHMARK_LOCK = threading.Lock()
_BOOKMARK_LOCK = threading.Lock()


def _run_benchmark(handler, payload: dict) -> dict | None:
    """Run the desktop's short 1080p encode probe off every UI thread, one at a time."""
    import benchmark
    if not _BENCHMARK_LOCK.acquire(blocking=False):
        handler._error(409, "A benchmark is already running.")
        return None
    try:
        fps = handler.server.dispatch("host_playback", {**payload, "op": "benchmark_input"})["fps"]
        rec = benchmark.recommend(benchmark.run_probe(), fps)
        return {"benchmark": {"tier": str(rec["tier"]), "reason": str(rec["reason"]),
                              "tradeoff": str(rec["tradeoff"])}}
    except Exception as exc:  # noqa: BLE001 - a failed probe is reported to the host, not raised
        handler._error(500, f"Benchmark failed: {exc}")
        return None
    finally:
        _BENCHMARK_LOCK.release()


def playback_response(handler) -> None:
    """Answer ``POST /api/update {action: playback, op, ...}`` through the app owner."""
    import portal_host_playback
    from portal_errors import PortalRequestError
    body = handler._body_cache
    op = body.get("op")
    if not _is_host(handler) and not (isinstance(op, str) and op in portal_host_playback.GUEST_OPS):
        handler._error(403, "Only the host computer can use this")
        return
    if not isinstance(body.get("op"), str):
        handler._error(400, "Unknown playback action.")
        return
    payload = {k: body[k] for k in ("op", "speed", "minutes", "index", "name", "path", "folder") if k in body}
    payload["_portal_auth_key"] = handler.server._session_key(handler._cookie_token() or "")
    try:
        if payload.get("op") == "benchmark":
            result = _run_benchmark(handler, payload)
            if result is None:
                return
            handler._send(200, {"ok": True, **result})
            return
        if payload.get("op") == "playlist_load":
            import playlist_control
            import portal_host_folders
            try:
                playlist = portal_host_folders.resolve_playlist_file(payload.pop("path", None))
                loaded, skipped = playlist_control.load_playlist(playlist)
            except (portal_host_folders.FolderError, playlist_control.PlaylistError) as exc:
                handler._error(400, str(exc))
                return
            roots = portal_host_folders.roots()
            inside = [p for p in loaded if any(portal_host_folders._inside(pathlib.Path(os.path.realpath(p)), r) for r in roots)]
            payload.update(items=inside, skipped=skipped + len(loaded) - len(inside))
        if payload.get("op") in {"bookmark_add", "bookmark_open"}:
            import bookmarks
            target = handler.server.dispatch("host_playback", {**payload, "op": "bookmark_target"})["target"]
            # Hashing reads the whole film, so it runs here and never on the app owner thread,
            # and for one bookmark at a time: guests can ask for it too.
            if not _BOOKMARK_LOCK.acquire(blocking=False):
                handler._error(409, "Another bookmark is still being worked on. Try again in a moment.")
                return
            try:
                digest = bookmarks.fingerprint(target["path"])
            except (bookmarks.BookmarkError, OSError):
                handler._error(400, "Could not read this media file. Check that it is still available.")
                return
            finally:
                _BOOKMARK_LOCK.release()
            payload.update(path=target["path"], position=target["position"], digest=digest)
        result = _owner_state(handler, "host_playback", payload)
        if result is None:
            return
        result.pop("target", None)
        handler._send(200, {"ok": True, **result})
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))


ACTIONS = {
    "playback": "playback_response",
    "link_setup": "link_setup_response",
    "diagnostics": "diagnostics_response",
    "diagnostics_preview": "diagnostics_preview_response",
    "browse": "browse_response",
    "folders": "folders_response",
    "console": "console_response",
    "signal": "signal_response",
    "music_order": "music_order_response",
    "threads": "threads_response",
    "failures": "failures_response",
    "store_notice": "store_notice_response",
    "plex_move": "plex_move_response",
}


def plex_move_response(handler) -> None:
    """``POST /api/update {action: plex_move, op}``: host-only move from a Plex database (#10591)."""
    import portal_plex_move
    portal_plex_move.respond(handler)


def store_notice_response(handler) -> None:
    """``POST /api/update {action: store_notice}``: host-only set-aside banner (#2094)."""
    import portal_host_store_notice
    portal_host_store_notice.store_notice_response(handler)


def failures_response(handler) -> None:
    """``POST /api/update {action: failures}``: host-only unexpected-failure notices (#3413)."""
    import portal_host_failures
    portal_host_failures.failures_response(handler)


def threads_response(handler) -> None:
    """``POST /api/update {action: threads}``: host-only thread liveness (#3187)."""
    import portal_host_threads
    portal_host_threads.threads_response(handler)


def music_order_response(handler) -> None:
    """``POST /api/update {action: music_order}``: pure ordering, any paired session (#3063)."""
    import portal_music_folder
    portal_music_folder.music_order_response(handler)


def console_response(handler) -> None:
    """Answer ``POST /api/update {action: console}``: the redacted live casting console.

    Host session only. Read-only, bounded to the newest 60 lines, no new polling:
    the page asks when the panel opens, on Refresh and when the activity log changes.
    """
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    import console_log
    since = handler._body_cache.get("since")
    since = since if isinstance(since, int) and not isinstance(since, bool) and since >= 0 else 0
    snap = console_log.shared().snapshot(since)
    handler._send(200, {"ok": True, "revision": snap["revision"],
                        "lines": [{"seq": r["seq"], "at": r["at"], "count": r["count"],
                                   "text": console_log.format_line(r)} for r in snap["lines"]]})


def signal_response(handler) -> None:
    """Answer ``POST /api/update {action: signal}``: the live audio-signal meter (#3064).

    Host session only and read-only. The page asks only while its panel is open.
    """
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    import signal_meter_log
    handler._send(200, {"ok": True, **signal_meter_log.shared().snapshot()})


def diagnostics_response(handler) -> None:
    """Answer ``POST /api/update {action: diagnostics}`` for the host session only."""
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    result = write_diagnostics()
    if result.pop("ok"):
        handler._send(result.pop("status"), {"ok": True, **result})
    else:
        handler._error(result["status"], result["error"])


def diagnostics_preview_response(handler) -> None:
    """``POST /api/update {action: diagnostics_preview}``: host-only, bounded, redacted, writes nothing (#5145)."""
    if not _is_host(handler):
        handler._error(403, "Only the host computer can use this")
        return
    import diagnostics_preview
    import paths
    try:
        preview = diagnostics_preview.preview_default(paths.cache_dir())
    except Exception:  # noqa: BLE001 - a diagnostics failure must never surface a path or break playback
        handler._error(500, "Could not prepare the diagnostics preview")
        return
    handler._send(200, {"ok": True, **preview,
                        "note": "Media paths and tokens are removed. Nothing is sent anywhere."})


def panel_html() -> str:
    """Host-only buttons for the Settings pane; revealed with the host controls."""
    return _PANEL


_PANEL = r"""<section id="roomPlayback" class="preference-map" hidden aria-labelledby="roomPlaybackHeading">
<h4 id="roomPlaybackHeading">Playback for everyone</h4></section>
<section id="hostMaintenance" class="preference-map" hidden aria-labelledby="hostMaintenanceHeading">
<h4 id="hostMaintenanceHeading">Maintenance</h4>
<div class="host-setting"><strong>Current version</strong>
<span id="hostUpdateStatus" class="field-hint" role="status">Not checked yet.</span>
<span><button id="hostUpdateCheck" type="button" class="secondary">Check now</button>
<button id="hostUpdateApply" type="button" hidden>Update and restart</button></span></div>
<div class="host-setting" data-shared><strong>Playback speed</strong>
<span class="field-hint">Changing speed during a cast restarts it at the same position.</span>
<select id="hostSpeed" aria-label="Playback speed"></select></div>
<div class="host-setting" data-shared><strong>Bookmarks</strong>
<span id="hostBookmarkStatus" class="field-hint" role="status"></span>
<ul id="hostBookmarkList" class="host-folder-list"></ul>
<span><input id="hostBookmarkName" type="text" maxlength="100" aria-label="Bookmark name" placeholder="Bookmark name">
<button id="hostBookmarkAdd" type="button" class="secondary">Add bookmark here</button>
<button id="hostBookmarkClear" type="button" class="secondary">Clear bookmarks</button></span></div>
<div class="host-setting"><strong>Favourites</strong>
<span id="hostFavouriteList" class="field-hint"></span>
<span><button id="hostFavouriteToggle" type="button" class="secondary">Pin or unpin current film</button>
<button id="hostFavouriteClear" type="button" class="secondary">Clear favourites</button></span></div>
<div class="host-setting"><strong>Open recent</strong>
<ul id="hostRecentList" class="host-folder-list"></ul></div>
<div class="host-setting"><strong>Report a problem</strong>
<span class="field-hint">Opens a prefilled GitHub form. Nothing is sent from this computer; attach the diagnostics bundle yourself.</span>
<a id="hostReportLink" target="_blank" rel="noopener noreferrer" hidden>Open the report form</a>
<button id="hostReportPrepare" type="button" class="secondary">Prepare report link</button></div>
<div class="host-setting"><strong>Playback-quality benchmark</strong>
<span id="hostBenchmarkResult" class="field-hint" role="status">Measures this computer's 1080p encode speed and recommends a quality tier. Takes a few seconds.</span>
<button id="hostBenchmarkRun" type="button" class="secondary">Run benchmark</button></div>
<div class="host-setting"><strong>Screenshot</strong>
<span class="field-hint">Saves the current frame in the host's Pictures folder. Nothing is sent to this browser.</span>
<button id="hostScreenshot" type="button" class="secondary">Take screenshot</button></div>
<div class="host-setting" data-shared><strong>Shuffle Up Next</strong>
<span id="hostShuffleStatus" class="field-hint" role="status"></span>
<span><button id="hostQueueShuffle" type="button" class="secondary">Shuffle queue</button></span></div>
<div class="host-setting"><strong>Queue and history</strong>
<span id="hostHousekeepStatus" class="field-hint" role="status">Clearing never deletes files.</span>
<span><button id="hostReceiverPin" type="button" class="secondary">Pin or unpin receiver</button>
<button id="hostRecentsClear" type="button" class="secondary">Clear recent files</button>
<button id="hostHistoryClear" type="button" class="secondary">Clear watch history</button></span></div>
<div class="host-setting" data-shared><strong>Sleep timer</strong>
<span id="hostSleepStatus" class="field-hint" role="status"></span>
<select id="hostSleep" aria-label="Sleep timer"></select></div>
<div class="host-setting"><strong>Set up link isolation</strong>
<span id="hostLinkLiveStatus" class="field-hint" role="status">Local downloads: checking…</span>
<span class="field-hint">Last setup: <span id="hostLinkSetupStatus" role="status">SmoothCast sets this up by itself. Check again repeats the safety check.</span></span>
<span><button id="hostLinkSetup" type="button" class="secondary">Set up</button>
<button id="hostPeerSetup" type="button" class="secondary">Check again</button></span></div>
<div class="host-setting"><strong>Save diagnostics bundle</strong>
<span><button id="hostDiagnosticsPreview" type="button" class="secondary">Preview</button>
<button id="hostDiagnosticsSave" type="button" class="secondary">Save</button></span>
<span id="hostDiagnosticsPreviewNote" class="field-hint" role="status"></span>
<pre id="hostDiagnosticsPreviewText" hidden tabindex="0" aria-label="Diagnostics preview" style="max-height:16em;overflow:auto;white-space:pre-wrap"></pre>
<span class="field-hint">Writes recent cast attempts and timings to the home folder on the SmoothCast computer with media paths and tokens removed. Nothing is sent anywhere.</span></div>
<details id="hostConsole" class="host-setting"><summary><strong>Casting console</strong> <span class="field-hint">Recent casting events, newest last</span></summary>
<p id="hostConsoleEmpty" class="field-hint" role="status">No casting activity yet.</p>
<ol id="hostConsoleLog" aria-label="Casting console" aria-live="off" tabindex="0" style="list-style:none;margin:6px 0;padding:6px 10px;max-height:12em;overflow-y:auto;font:12px/1.5 ui-monospace,monospace"></ol>
<button id="hostConsoleRefresh" type="button" class="secondary">Refresh</button>
<span class="field-hint">Paths, links, addresses and tokens are hidden. Use Clear activity to empty it.</span></details>
<details id="hostSignal" class="host-setting"><summary><strong>Audio signal</strong> <span class="field-hint">Real-time input, processed output and headroom</span></summary>
<p id="hostSignalHint" class="field-hint" role="status">Meter becomes active while analysing audio.</p>
<div id="hostSignalBars" role="group" aria-label="Audio signal levels" style="display:grid;grid-template-columns:7em 1fr 5em;gap:4px 8px;align-items:center;margin:6px 0"></div></details>
__THREADS_PANEL__<details id="hostReleaseNotes" class="host-setting"><summary><strong>What's new</strong> <span class="field-hint">Recent changes in this build</span></summary>
<ul id="hostReleaseNotesList"><li class="empty">Loading…</li></ul></details>
<p id="hostMaintenanceStatus" class="field-hint" role="status" aria-live="polite"></p>
<script type="text/javascript">
(()=>{
const box=document.getElementById("hostMaintenance"),gate=document.getElementById("hostSettingsControls");
if(!box||!gate)return;
const status=document.getElementById("hostMaintenanceStatus"),list=document.getElementById("hostReleaseNotesList");
const upStatus=document.getElementById("hostUpdateStatus"),upCheck=document.getElementById("hostUpdateCheck"),upApply=document.getElementById("hostUpdateApply");
const linkStatus=document.getElementById("hostLinkSetupStatus"),linkButton=document.getElementById("hostLinkSetup"),peerButton=document.getElementById("hostPeerSetup");
let loaded=false;
function showUpdate(d){
  const h=d.home,words=h?h.headline+(h.detail?" - "+h.detail:""):(d.message||"Not checked yet.");
  upStatus.textContent=words+(d.channel?" Channel: "+d.channel+".":"");
  upApply.hidden=!(d.state==="available"&&d.can_start);
  upCheck.disabled=d.state==="updating"||d.state==="restarting";
  upCheck.hidden=d.state==="unavailable";
}
async function loadUpdate(shared=false){
  try{
    let d=null;
    // Opening Settings reuses the room's own update read when it is in flight or fresh,
    // instead of a second GET /api/update for the same facts (#3478).
    if(shared){
      if(window.scUpdateInflight)await window.scUpdateInflight;
      const snap=window.scUpdateSnapshot;
      if(snap&&Date.now()-snap.at<10000)d=snap.d;
    }
    if(!d){
      const r=await fetch("/api/update",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
      d=await r.json();if(!r.ok)throw Error(d.error||"Update status is unavailable");
    }
    showUpdate(d);
    if(d.link_setup){linkStatus.textContent=d.link_setup.message||linkStatus.textContent;linkButton.disabled=!d.link_setup.supported||d.link_setup.state==="running";if(peerButton)peerButton.disabled=linkButton.disabled||d.link_setup.peer_supported===false}
    if(!loaded){loaded=true;list.replaceChildren(...(d.notes&&d.notes.length?d.notes:["No release notes in this build."]).map(text=>{const li=document.createElement("li");li.textContent=text;return li}))}
    return d;
  }catch(error){upStatus.textContent=error.message||"Update status is unavailable"}
}
var playbackStarted=false;
// Not at parse time: the room script that defines post() runs after this panel.
function startPlayback(){if(playbackStarted)return;playbackStarted=true;void loadPlayback()}
// A guest gets the shared rows in their own section; the host keeps them under Maintenance.
const shared=document.getElementById("roomPlayback");
const sharedRows=[...box.querySelectorAll("[data-shared]")].map(row=>{const home=document.createComment("shared");row.before(home);return{row,home}});
function place(guest){
  if(shared.hidden!==guest)return;
  shared.hidden=!guest;
  for(const {row,home} of sharedRows){if(guest)shared.append(row);else home.after(row)}
  document.getElementById("hostBookmarkClear").hidden=guest;
}
function sync(){
  box.hidden=gate.hidden;
  const guest=gate.hidden&&typeof lastRoom!=="undefined"&&lastRoom?.can_rename===false;
  place(guest);
  if(!gate.hidden){void loadUpdate(true);startPlayback()}
  else if(guest)startPlayback();
}
new MutationObserver(sync).observe(gate,{attributes:true,attributeFilter:["hidden"]});sync();
upCheck.addEventListener("click",async()=>{
  upCheck.disabled=true;upStatus.textContent="Checking for updates… playback is not interrupted.";
  try{
    await post("/api/update",{action:"check"});
    for(let n=0;n<30;n++){await new Promise(done=>setTimeout(done,2000));const d=await loadUpdate();if(d&&d.state!=="checking")break}
  }catch(error){upStatus.textContent=error.message||"Could not check for updates."}
  finally{upCheck.disabled=false}
});
upApply.addEventListener("click",async()=>{
  upApply.disabled=true;
  try{
    let d=await post("/api/update",{});
    if(d.needs_confirmation){if(!confirm(d.message+" Update anyway?")){return}d=await post("/api/update",{confirmed:true})}
    upStatus.textContent=d?.message||"Checking update status…";
    if(d?.ok===true&&d.restarted===true)void scReloadWhenBack(()=>{void loadUpdate()});
    else await loadUpdate();
  }catch(error){upStatus.textContent=error.message||"Could not update."}
  finally{upApply.disabled=false}
});
function addPictureReset(){
  const dialog=document.getElementById("pictureDialog");
  if(!dialog||document.getElementById("pictureReset"))return;
  const reset=document.createElement("button");
  reset.id="pictureReset";reset.type="button";reset.className="secondary";reset.disabled=true;
  reset.textContent="Restore original colours";
  dialog.insertBefore(reset,document.getElementById("pictureFeedback"));
  const can=()=>Boolean(shortcutState&&shortcutState.can_adjust_picture);
  document.getElementById("pictureOpen")?.addEventListener("click",()=>{reset.disabled=!can()});
  reset.addEventListener("click",()=>{
    const state=shortcutState;
    if(busy||stalePage||!csrf||!can()||typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
    void act("picture",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
      expected_session_id:state.session_id,expected_revision:state.revision,payload:{reset:true}});
  });
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",addPictureReset);else addPictureReset();
async function loadPlayback(){
  const speed=document.getElementById("hostSpeed"),sleep=document.getElementById("hostSleep"),note=document.getElementById("hostSleepStatus");
  if(!speed||!sleep)return;
  const apply=d=>{
    speed.replaceChildren(...d.speeds.map(v=>{const o=document.createElement("option");o.value=String(v);o.textContent=v+"x";o.selected=v===d.speed;return o}));
    if(!d.speeds.includes(d.speed)){const o=document.createElement("option");o.value=String(d.speed);o.textContent=d.speed+"x";o.selected=true;speed.append(o)}
    sleep.replaceChildren(...d.sleep_choices.map(m=>{const o=document.createElement("option");o.value=String(m);o.textContent=m?m+" min":"Off";o.selected=m===0?d.sleep_minutes_left===0:m===d.sleep_minutes_left;return o}));
    if(d.sleep_minutes_left&&!d.sleep_choices.includes(d.sleep_minutes_left)){const o=document.createElement("option");o.value="";o.textContent=d.sleep_minutes_left+" min left";o.selected=true;o.disabled=true;sleep.append(o)}
    note.textContent=d.sleep_minutes_left?"Stops playback in about "+d.sleep_minutes_left+" min.":"Off.";
  };
  const marks=document.getElementById("hostBookmarkList"),mnote=document.getElementById("hostBookmarkStatus");
  const fmt=t=>{t=Math.floor(t);const h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=t%60;return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s).padStart(2,"0")};
  const drawMarks=d=>{
    marks.replaceChildren(...d.bookmarks.map(b=>{const li=document.createElement("li");const go=document.createElement("button");go.type="button";go.className="secondary";
      go.textContent=b.name+" — "+b.media+" ("+fmt(b.position)+")";go.addEventListener("click",()=>run({op:"bookmark_open",index:b.index},"Jumping to the bookmark…"));li.append(go);return li}));
    if(!d.bookmarks.length){const li=document.createElement("li");li.className="empty";li.textContent="No bookmarks yet.";marks.append(li)}
  };
  const run=async(body,done)=>{mnote.textContent=done||"";try{const d=await post("/api/update",{action:"playback",...body});apply(d);drawMarks(d);drawFavs(d);drawRecents(d);note2(done);if(d.speed_note)mnote.textContent=d.speed_note;return true}catch(error){note.textContent=error.message||"Could not change that.";mnote.textContent=error.message||"Could not change that.";return false}};
  const note2=done=>{if(done)mnote.textContent=done.replace("…",".")};
  const favs=document.getElementById("hostFavouriteList"),hk=document.getElementById("hostHousekeepStatus");
  const recents=document.getElementById("hostRecentList");
  const drawRecents=d=>{
    recents.replaceChildren(...d.recents.map((name,index)=>{const li=document.createElement("li");const b=document.createElement("button");b.type="button";b.className="secondary";
      b.textContent=name;b.addEventListener("click",()=>housekeep2({op:"recent_open",index},"Casting "+name+"…"));li.append(b);return li}));
    if(!d.recents.length){const li=document.createElement("li");li.className="empty";li.textContent="No recent files.";recents.append(li)}
  };
  const housekeep2=async(body,done)=>{
    try{const d=await post("/api/update",{action:"playback",...body});apply(d);drawRecents(d);drawFavs(d);hk.textContent=done}
    catch(error){hk.textContent=error.message||"Could not do that."}
  };
  document.getElementById("hostScreenshot").addEventListener("click",()=>housekeep("screenshot","Screenshot requested; it is saved on the host computer."));
  const bench=document.getElementById("hostBenchmarkRun"),benchOut=document.getElementById("hostBenchmarkResult");
  bench.addEventListener("click",async()=>{
    bench.disabled=true;benchOut.textContent="Running a short 1080p encode test…";
    try{const d=await post("/api/update",{action:"playback",op:"benchmark"});const r=d.benchmark;benchOut.textContent="Recommend "+r.tier+". "+r.reason+" Trade-off: "+r.tradeoff}
    catch(error){benchOut.textContent=error.message||"Benchmark failed."}
    finally{bench.disabled=false}
  });
  document.getElementById("hostReportPrepare").addEventListener("click",async()=>{
    try{const d=await post("/api/update",{action:"playback",op:"report_link"});const a=document.getElementById("hostReportLink");
      if(/^https:\/\/github\.com\//.test(d.report_url)){a.href=d.report_url;a.hidden=false;hk.textContent="Report link ready."}}
    catch(error){hk.textContent=error.message||"Could not prepare the report link."}
  });
  const drawFavs=d=>{favs.textContent=d.favourites.length?d.favourites.join(", "):"No favourites pinned."};
  const housekeep=async(op,done,ask)=>{
    if(ask&&!confirm(ask))return;
    try{const d=await post("/api/update",{action:"playback",op});apply(d);drawMarks(d);drawFavs(d);drawRecents(d);hk.textContent=done}
    catch(error){hk.textContent=error.message||"Could not do that."}
  };
  document.getElementById("hostFavouriteToggle").addEventListener("click",()=>housekeep("favourite_toggle","Favourites updated."));
  document.getElementById("hostFavouriteClear").addEventListener("click",()=>housekeep("favourites_clear","Favourites cleared.","Clear all favourites?"));
  document.getElementById("hostReceiverPin").addEventListener("click",()=>housekeep("receiver_pin_toggle","Receiver pin updated."));
  document.getElementById("hostQueueShuffle").addEventListener("click",()=>run({op:"queue_shuffle"}).then(ok=>{document.getElementById("hostShuffleStatus").textContent=ok?"Queue shuffled.":"Could not shuffle the queue."}));
  document.getElementById("hostRecentsClear").addEventListener("click",()=>housekeep("recents_clear","Recent files cleared.","Clear the recent files list?"));
  document.getElementById("hostHistoryClear").addEventListener("click",()=>housekeep("history_clear","Watch history cleared.","Clear watch history?"));
  document.getElementById("hostBookmarkAdd").addEventListener("click",()=>{const name=document.getElementById("hostBookmarkName");run({op:"bookmark_add",name:name.value||"Bookmark"},"Saving bookmark…").then(()=>{name.value=""})});
  document.getElementById("hostBookmarkClear").addEventListener("click",()=>{if(confirm("Clear all bookmarks?"))run({op:"bookmark_clear"},"Bookmarks cleared.")});
  speed.addEventListener("change",()=>run({op:"speed_set",speed:Number(speed.value)}));
  sleep.addEventListener("change",()=>{if(sleep.value!=="")run({op:"sleep_set",minutes:Number(sleep.value)})});
  await run({op:"state"});
}
function addDesktopShortcuts(){
  if(window.__scDesktopKeys)return;window.__scDesktopKeys=true;
  const click=sel=>{const b=document.querySelector(sel);if(b&&!b.disabled)b.click()};
  const seekBy=(delta,absolute,fraction)=>{
    const state=shortcutState;
    if(busy||stalePage||!csrf||!state||!state.active||!state.can_seek||!Number.isFinite(state.duration)||state.duration<=0||
      typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
    if(fraction!==undefined)absolute=state.duration*fraction;  // digits 1-9: that tenth of the film, as on the desktop
    const at=Math.max(0,Math.min(state.duration,absolute===undefined?Number(document.getElementById("seek").value)+delta:absolute));
    if(!Number.isFinite(at))return;
    void act("seek",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
      expected_session_id:state.session_id,expected_revision:state.revision,payload:{value:at}});
  };
  window.addEventListener("keydown",event=>{
    if(event.defaultPrevented||event.repeat||event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
    if(event.target instanceof Element&&event.target.closest("input,textarea,select,button,summary,[contenteditable],[role=textbox],[role=slider]"))return;
    // Keys pressed inside a local player belong to that player, never to the room's TV (#5586).
    if(event.target instanceof Element&&event.target.closest("#openLocal,#localPreview"))return;
    if(document.querySelector("dialog[open]"))return;
    const key=event.key.length===1?event.key.toLowerCase():event.key,shift=event.shiftKey;
    let handled=true;
    if(shift&&key==="ArrowLeft")seekBy(-30);
    else if(shift&&key==="ArrowRight")seekBy(30);
    else if(shift&&key==="g")click("#audioDelayEarlier");
    else if(shift&&key==="h")click("#audioDelayLater");
    else if(shift)handled=false;
    else if(key==="k")click('[data-action="play_pause"]');
    else if(key==="s")click('[data-action="stop"]');
    else if(key==="j")click("#seekBackTen");
    else if(key==="l")click("#seekForwardTen");
    else if(key===",")seekBy(-1);
    else if(key===".")seekBy(1);
    else if(key==="Home")seekBy(0,0);
    else if(/^[1-9]$/.test(key))seekBy(0,undefined,Number(key)/10);
    else if(key==="g")click('[data-subtitle-delay="-1"]');
    else if(key==="h")click('[data-subtitle-delay="1"]');
    else if(key==="/"){const box=document.getElementById("findInput");if(box&&!box.closest("[hidden]"))box.focus();else handled=false}
    else handled=false;
    if(handled){event.preventDefault();event.stopImmediatePropagation()}
  },true);
}
addDesktopShortcuts();
function addAudioSync(){
  const row=document.getElementById("audioTrackRow");
  if(!row||document.getElementById("audioDelayRow"))return;
  const box=document.createElement("div");box.id="audioDelayRow";box.setAttribute("role","group");box.setAttribute("aria-label","Lip-sync timing");
  const mk=(id,text,value,hint)=>{const b=document.createElement("button");b.id=id;b.type="button";b.className="secondary";b.disabled=true;b.textContent=text;b.title=hint;
    b.addEventListener("click",()=>{
      const state=shortcutState;
      if(busy||stalePage||!csrf||!state||!state.can_adjust_audio_delay||typeof state.session_id!=="string"||!Number.isSafeInteger(state.revision))return;
      void act("audio_delay",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
        expected_session_id:state.session_id,expected_revision:state.revision,payload:{value}});
    });return b};
  box.append(mk("audioDelayEarlier","Audio earlier",-1,"Move the sound 50 ms earlier"),mk("audioDelayLater","Audio later",1,"Move the sound 50 ms later"),mk("audioDelayReset","Reset audio timing",0,"Remove the lip-sync correction for this film"));
  row.after(box);
  const sync=()=>{const ok=Boolean(shortcutState&&shortcutState.can_adjust_audio_delay)&&!busy;box.hidden=!shortcutState||!shortcutState.can_adjust_audio_delay;box.querySelectorAll("button").forEach(b=>{b.disabled=!ok})};
  setInterval(sync,1000);sync();
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",addAudioSync);else addAudioSync();
function addAbRepeat(){
  const row=document.getElementById("audioTrackRow");
  if(!row||document.getElementById("abRepeatRow"))return;
  const box=document.createElement("div");box.id="abRepeatRow";box.setAttribute("role","group");box.setAttribute("aria-label","A–B loop");
  const abButton=(label,title)=>{const b=document.createElement("button");b.type="button";b.className="secondary";b.disabled=true;b.title=title;b.textContent=label;return b};
  const markA=abButton("Mark A","Set the loop start at the current position"),
    markB=abButton("Mark B","Set the loop end at the current position"),
    clear=abButton("Clear A–B","Stop looping and forget both marks");
  // Literal ids, so the parity ratchet can see them in the served page.
  markA.id="abMarkA";markB.id="abMarkB";clear.id="abClear";
  box.append(markA,markB,clear);
  const note=document.createElement("p");note.id="abNote";note.className="field-hint";note.hidden=true;box.append(note);
  // One rule for offering a button and for sending it: an offered mark is never dropped silently.
  const canSend=state=>Boolean(!busy&&!stalePage&&csrf&&state&&state.active&&typeof state.session_id==="string"&&Number.isSafeInteger(state.revision));
  const send=op=>{
    const state=shortcutState;
    if(!canSend(state))return;
    void act("ab_repeat",undefined,{client_id:extraTransportClient,command_id:"control-"+(++extraTransportSequence),
      expected_session_id:state.session_id,expected_revision:state.revision,payload:{op}});
  };
  markA.addEventListener("click",()=>send("mark_a"));markB.addEventListener("click",()=>send("mark_b"));clear.addEventListener("click",()=>send("clear"));
  row.after(box);
  // Writing text, even the same text, makes the browser restyle the whole page: only write a change (#9370).
  const put=(el,text)=>{if(el.textContent!==text)el.textContent=text};
  // A host with no A-B state (the headless room, #9600) refuses every mark: offer none.
  const sync=()=>{const ab=shortcutState&&shortcutState.ab_repeat,ok=Boolean(shortcutState&&shortcutState.active&&ab)&&!busy;
    box.hidden=!shortcutState||!shortcutState.active;box.title=ab?"":"A–B loop is not available for this room";
    put(markA,ab&&ab.a_label?ab.a_label:"Mark A");put(markB,ab&&ab.b_label?ab.b_label:"Mark B");
    // The room refuses both marks until the TV or speaker is playing or paused: say so.
    const wait=ok&&(shortcutState.starting||shortcutState.state==="BUFFERING")?"Still buffering. Mark A and B once it is playing or paused.":"";
    if(note.textContent!==wait){note.textContent=wait;note.hidden=!wait;}
    markA.disabled=markB.disabled=!ok||!canSend(shortcutState)||Boolean(wait);clear.disabled=!ok||!canSend(shortcutState)||!ab||(ab.a===null&&ab.b===null)};
  setInterval(sync,1000);sync();
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",addAbRepeat);else addAbRepeat();
function addSettingsSearch(){
  const heading=document.getElementById("hostSettingsHeading");
  if(!heading||document.getElementById("hostSettingsSearch"))return;
  const label=document.createElement("label");label.htmlFor="hostSettingsSearch";label.textContent="Search settings";
  const box=document.createElement("input");box.id="hostSettingsSearch";box.type="search";box.autocomplete="off";box.maxLength=80;
  box.placeholder="Quality, subtitles, theme, update…";
  const empty=document.createElement("p");empty.id="hostSettingsSearchEmpty";empty.className="field-hint";empty.hidden=true;empty.setAttribute("role","status");
  empty.textContent="No settings match that search.";
  heading.after(label,box,empty);
  box.addEventListener("input",()=>{
    const words=box.value.toLowerCase().split(/\s+/).filter(Boolean);
    const rows=document.querySelectorAll("#hostSettingsControls .host-setting,#hostMaintenance .host-setting");
    let shown=0;
    rows.forEach(row=>{const text=row.textContent.toLowerCase();const hit=words.every(w=>text.includes(w));row.hidden=!hit;if(hit)shown++});
    document.querySelectorAll("#hostSettingsControls section[aria-label]").forEach(section=>{
      const any=section.querySelector(".host-setting:not([hidden])");section.hidden=words.length>0&&!any;
    });
    empty.hidden=!(words.length&&!shown);
  });
}
addSettingsSearch();
async function setupLinkWorker(peer=false){
  linkButton.disabled=true;if(peerButton)peerButton.disabled=true;linkStatus.textContent="Testing isolation… this takes a few seconds.";
  try{
    await post("/api/update",peer?{action:"link_setup",peer:true}:{action:"link_setup"});
    for(let n=0;n<40;n++){await new Promise(done=>setTimeout(done,2000));const d=await loadUpdate();if(d&&d.link_setup&&d.link_setup.state!=="running")break}
  }catch(error){linkStatus.textContent=error.message||"Could not start link isolation setup."}
  finally{loadUpdate()}
}
linkButton.addEventListener("click",()=>setupLinkWorker());
if(peerButton)peerButton.addEventListener("click",()=>setupLinkWorker(true));
(()=>{
  const box=document.getElementById("hostConsole"),log=document.getElementById("hostConsoleLog"),empty=document.getElementById("hostConsoleEmpty");
  const refresh=document.getElementById("hostConsoleRefresh");
  if(!box||!log||!empty||!refresh)return;
  let revision=-1,timer=0,busy=false;
  async function load(){
    if(busy||!box.open)return;busy=true;
    try{
      const d=await post("/api/update",{action:"console"});
      if(d.revision!==revision){
        revision=d.revision;const stick=log.scrollTop+log.clientHeight>=log.scrollHeight-4;
        log.replaceChildren(...d.lines.map(l=>{const li=document.createElement("li");li.textContent=l.text;return li}));
        empty.textContent="No casting activity yet.";empty.hidden=d.lines.length>0;if(stick)log.scrollTop=log.scrollHeight;
      }
    }catch(error){empty.hidden=false;empty.textContent=error.message||"The casting console is unavailable."}
    finally{busy=false}
  }
  const soon=()=>{clearTimeout(timer);timer=setTimeout(load,1000)};
  box.addEventListener("toggle",()=>{if(box.open)void load()});
  refresh.addEventListener("click",()=>void load());
  const feed=document.getElementById("activityLog");
  if(feed)new MutationObserver(()=>{if(box.open)soon()}).observe(feed,{childList:true});
  document.getElementById("hostActivityClear")?.addEventListener("click",()=>{revision=-1;setTimeout(load,300)});
})();
(()=>{
  const box=document.getElementById("hostSignal"),bars=document.getElementById("hostSignalBars"),hint=document.getElementById("hostSignalHint");
  if(!box||!bars||!hint)return;
  const rows=[["in_l","Input L"],["in_r","Input R"],["out_l","Output L"],["out_r","Output R"],["master","Master / 0 dBFS"]];
  const fills={},texts={};
  for(const [key,label] of rows){
    const name=document.createElement("span");name.textContent=label;
    const track=document.createElement("div");track.setAttribute("role","meter");track.setAttribute("aria-label",label);
    track.setAttribute("aria-valuemin","-60");track.setAttribute("aria-valuemax","6");
    track.style.cssText="height:10px;background:rgba(127,127,127,.25);border-radius:5px;overflow:hidden";
    const fill=document.createElement("div");fill.style.cssText="height:100%;width:0;background:#3dc75c";track.append(fill);
    const text=document.createElement("span");text.className="field-hint";text.textContent="\u2212\u221e";
    fills[key]=[fill,track];texts[key]=text;bars.append(name,track,text);
  }
  let timer=0,busy=false;
  function paint(d){
    for(const [key] of rows){
      const v=d.levels?d.levels[key]:null,[fill,track]=fills[key];
      const pct=v===null?0:Math.max(0,Math.min(100,(v+60)/66*100));
      fill.style.width=pct+"%";fill.style.background=v!==null&&v>-1?"#ed473d":v!==null&&v>-12?"#facc29":"#3dc75c";
      track.setAttribute("aria-valuenow",v===null?"-60":String(v));
      texts[key].textContent=v===null?"\u2212\u221e":v.toFixed(1)+" dB";
    }
    hint.textContent=d.active?(d.hint||"Analysing audio."):"Meter becomes active while analysing audio.";
  }
  async function tick(){
    clearTimeout(timer);if(!box.open||document.hidden)return;
    if(!busy){busy=true;try{paint(await post("/api/update",{action:"signal"}))}catch(error){hint.textContent=error.message||"The meter is unavailable."}finally{busy=false}}
    timer=setTimeout(tick,500);
  }
  box.addEventListener("toggle",()=>{if(box.open)void tick();else clearTimeout(timer)});
  document.addEventListener("visibilitychange",()=>{if(box.open&&!document.hidden)void tick()});
})();
const save=document.getElementById("hostDiagnosticsSave");
save.addEventListener("click",async()=>{
  save.disabled=true;status.textContent="Saving diagnostics bundle…";
  try{
    const d=await post("/api/update",{action:"diagnostics"});
    status.textContent="Saved "+d.file+" in "+d.where+". "+d.note;
  }catch(error){status.textContent=error.message||"Could not save the diagnostics bundle."}
  finally{save.disabled=false}
});
__PREVIEW_SCRIPT__
})();
__THREADS_SCRIPT__</script></section>"""


# Read-only on-screen preview (#5145): text only, no copy or download control, never innerHTML.
PREVIEW_SCRIPT = r"""(()=>{
const button=document.getElementById("hostDiagnosticsPreview"),shown=document.getElementById("hostDiagnosticsPreviewText"),
  hint=document.getElementById("hostDiagnosticsPreviewNote");
if(!button||!shown||!hint)return;
button.addEventListener("click",async()=>{
  if(button.disabled)return;
  button.disabled=true;hint.textContent="Preparing preview\u2026";
  try{
    const d=await post("/api/update",{action:"diagnostics_preview"});
    shown.textContent=String(d.text||"");shown.hidden=false;
    hint.textContent=(d.truncated?"Shortened here; the saved bundle holds more. ":"")+(d.note||"");
  }catch(error){shown.textContent="";shown.hidden=true;hint.textContent="Could not prepare the diagnostics preview."}
  finally{button.disabled=false}
});
})();"""


def _with_threads(html: str) -> str:
    import portal_host_threads
    return (html.replace("__THREADS_PANEL__", portal_host_threads.PANEL)
                .replace("__THREADS_SCRIPT__", portal_host_threads.SCRIPT))


_PANEL = _with_threads(_PANEL).replace("__PREVIEW_SCRIPT__", PREVIEW_SCRIPT)


def _with_store_notice(html: str) -> str:
    import portal_host_store_notice
    return html + portal_host_store_notice.PANEL


_PANEL = _with_store_notice(_PANEL)


def _with_failure_notice(html: str) -> str:
    import portal_host_failures
    return html + portal_host_failures.PANEL


_PANEL = _with_failure_notice(_PANEL)
