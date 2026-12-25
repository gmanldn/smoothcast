"""Live transcript of the casting film: route and panel (#8530). GTK-free."""
from __future__ import annotations

from portal_errors import PortalRequestError

OPS = {"status": "room:write", "start": "room:write", "stop": "room:write", "install": "room:host"}
ELSEWHERE = "Live transcripts need SmoothCast's background room, which is not running here."


def apply(w, payload: dict) -> dict:
    """One operation on the headless room owner."""
    engine = getattr(w, "speech", None)
    if engine is None:
        raise PortalRequestError(409, ELSEWHERE)
    op = payload.get("op")
    room = w.owner.room.snapshot()["playback"]
    item = room["item"] if room["owner"] == "core" and room["status"] != "idle" else None
    display = w.owner.playback_display(item) if item else None
    position = display[0] if display else None
    if op == "install":
        engine.install()
    elif op == "stop":
        engine.stop()
    elif op == "start":
        if item is None or position is None:
            raise PortalRequestError(409, "Start a film on the TV or speaker first.")
        reason = engine.start(item, position, w.owner.playback_duration(item), w.speech_ffmpeg())
        if reason:
            raise PortalRequestError(409, reason)
    return engine.view(item, position)


def respond(handler, body: dict) -> None:
    server = handler.server
    token = handler._cookie_token()
    if server.session_participant(token) is None:
        handler._error(401, "Session expired")
        return
    key = server._session_key(token or "")
    capability = OPS.get(body.get("op"))
    if capability is None:
        handler._error(400, "Unknown transcript action.")
        return
    if not server.session_key_has_capability(key, capability):
        handler._error(403, "Only the host computer can install speech recognition"
                       if capability == "room:host" else "This needs room control")
        return
    try:
        result = server.dispatch("transcript", {"op": body["op"], "_portal_auth_key": key})
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))
        return
    handler._send(200, {"ok": True, **result})


def panel_html() -> str:
    """Controls inside the Smart Subtitles dialog."""
    return _PANEL


def line_html() -> str:
    """The live line under Now Playing, outside the modal dialog."""
    return '<p id="transcriptLine" class="transcript-line" aria-live="polite" hidden></p>'


_PANEL = r"""<section id="transcriptPanel" aria-labelledby="transcriptHeading">
<h3 id="transcriptHeading">Live transcript</h3>
<p class="field-hint">Speech recognition runs on the host computer and shows its text on this page only. It is not sent to the TV yet. Recognition can be wrong or late.</p>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptInstall" hidden>Install speech engine</button>
<button type="button" data-entry-action="true" id="transcriptStart" disabled>Start transcript</button>
<button type="button" data-entry-action="true" id="transcriptStop" hidden>Stop transcript</button></div>
<p id="transcriptStatus" role="status"></p>
<script type="text/javascript">
(()=>{
const get=id=>document.getElementById(id);
let running=false,asking=false,follow=false,probed=false;
const words={missing:"The speech engine is not installed. Installing downloads it and a small model on the host computer (a few hundred MB).",
  unavailable:"Speech recognition cannot be installed into this copy of SmoothCast.",
  installing:"Installing the speech engine. This can take several minutes.",ready:"Ready.",
  running:"Transcribing from the current position.",finished:"Transcript complete."};
function show(d){
  running=d.state==="running";follow=!!d.follow;
  const line=get("transcriptLine");
  line.textContent=d.line||(running&&!d.cues?"Listening…":"");line.hidden=!line.textContent;
  get("transcriptInstall").hidden=d.state!=="missing";
  get("transcriptStart").hidden=running;
  get("transcriptStart").disabled=!(d.state==="ready"||d.state==="finished");
  get("transcriptStop").hidden=!running;
  get("transcriptStatus").textContent=d.error||words[d.state]||"";
}
async function ask(op){
  try{show(await post("/api/transcript",{op}))}
  catch(error){get("transcriptStatus").textContent=error.message||"The transcript request failed."}
}
for(const [id,op] of [["transcriptInstall","install"],["transcriptStart","start"],["transcriptStop","stop"]])
  get(id).addEventListener("click",()=>ask(op));
// Ask once after a (re)load, then only while the dialog is open or text is still ahead of playback.
setInterval(async()=>{
  if(asking||document.hidden||typeof csrf==="undefined"||!csrf||!(!probed||running||follow||get("subtitlesDialog").open))return;
  asking=true;try{await ask("status")}finally{asking=false;probed=true}
},1000);
})();
</script></section>"""
