"""Live transcript of the casting film: route and panel (#8530). GTK-free."""
from __future__ import annotations

import contextlib
import unicodedata

import error_log
import native_youtube
from portal_errors import PortalRequestError
import queue_metadata
import server_films

# Starting, stopping and TV captions reload the film: the host's alone. Guests read the text.
OPS = {"status": "room:read", "cues": "room:read", "whole": "room:host", "rename": "room:host", "start": "room:host", "start_full": "room:host", "stop": "room:host", "install": "room:host",
       "tv_on": "room:host", "tv_off": "room:host"}
READS = ("status", "cues")  # what a guest may ask
HOST_ONLY = "Only the SmoothCast computer can control the live transcript"
YOUTUBE_WAITS = "A YouTube video brings its own captions. Play it to read them here."
SERVER_FILM = "A transcript needs the film's file on this computer. The media server's own subtitles are in the player."
NO_TV = "YouTube captions are shown on this page only."
ELSEWHERE = "Live transcripts need SmoothCast's background room, which is not running here."


NAME_CHARS, SPEAKERS = 40, 100
BAD_NAME = f"A speaker name is plain text of up to {NAME_CHARS} characters."


def _speaker_name(speaker: object, name: object) -> str:
    """The name to keep for ``speaker``. No control or format characters and no markup:
    it goes into the page and into downloaded subtitle files."""
    if type(speaker) is not int or not 0 <= speaker < SPEAKERS or not isinstance(name, str):
        raise PortalRequestError(400, BAD_NAME)
    name = " ".join(name.split())
    if len(name) > NAME_CHARS or any(c in "<>{}\\" or unicodedata.category(c).startswith("C") for c in name):
        raise PortalRequestError(400, BAD_NAME)
    return name


@contextlib.contextmanager
def _owner_settled(owner, wait: float):
    """Hold the owner's lock if it comes free: a restart releases and re-claims the room
    inside it. The lock is not re-entrant and a publish may already hold it, so never block."""
    lock = getattr(owner, "_lock", None)
    held = lock is not None and lock.acquire(True, wait)
    try:
        yield lock is None or held
    finally:
        if held:
            lock.release()


def _current_item(w, engine) -> str | None:
    room = w.owner.room.snapshot()["playback"]
    item = room["item"] if room["owner"] == "core" and room["status"] != "idle" else None
    if item is None and engine.item and w.owner.loading():
        item = engine.item  # still preparing: keep the transcript
    return item


def watch(w) -> None:
    """Every status publish: a Stop, another film or a new cast ends the work for the old one."""
    engine, reader = w._speech, getattr(w, "_transcripts", None)
    if reader is not None:  # the engine's own film too: a restart looks idle for a moment
        reader.keep([*w.held_items(), *([engine.item] if engine is not None else [])])
    if engine is None:
        return
    engine.names(getattr(w.owner, "cast_session", 0))  # an ended cast forgets the speaker names
    if not engine.item:
        return
    try:
        with _owner_settled(w.owner, 0) as settled:
            if not settled:
                return  # the owner is mid-change: the next publish judges it
            item = _current_item(w, engine)
        if item != engine.item:
            engine.stop(discard=True)
            return
        engine.tv.expire(w.owner.cast_session)
        if not engine.tv.wanted:
            engine.read_ahead_only()
    except Exception:  # noqa: BLE001 - captions must never stop the status publish
        error_log.log("Checking the live transcript failed", exc_info=True, code="cast.backend_failure")


def _start(w, engine, payload: dict, item: str, position: float) -> str:
    """Read the soundtrack asked for, or the one the TV plays. What is already read stays."""
    import transcript_sound  # first use: not at daemon import (import budget)
    media = transcript_sound.casting(w.owner, item)
    rows, sound = transcript_sound.rows(media), payload.get("sound")
    if sound is None:
        sound = engine.sound if engine.holds(item, engine.sound) else transcript_sound.heard(media)
    elif sound not in [row["index"] for row in rows]:
        return transcript_sound.UNKNOWN
    if engine.holds(item, sound):
        return ""
    import transcript_track  # first use: not at daemon import (import budget)
    read = transcript_track.find(item, sound)
    if read is not None and read.finished:  # while the film was waiting in the queue
        engine.load(read)
        return ""
    return engine.start(item, position, w.owner.playback_duration(item), w.speech_ffmpeg(), sound=sound,
                        others=max(0, len(rows) - 1),
                        label=next((row["label"] for row in rows if row["index"] == sound), ""))


def _queued(w, payload: dict) -> dict:
    """A film of the queue, by its opaque id. Looking into the file is left to the request's own thread."""
    op, host = payload.get("op"), payload.get("_portal_host") is True
    if op not in ("cues", "start_full", "stop"):
        raise PortalRequestError(400, "Unknown transcript action.")
    if op != "cues" and not host:
        raise PortalRequestError(403, HOST_ONLY)
    film = next((path for path in w.queue if queue_metadata.portal_queue_id(path) == payload["film"]), None)
    if film is None:
        raise PortalRequestError(404, "That queue item is no longer here")
    if native_youtube.video_id(film) is not None:
        raise PortalRequestError(409, YOUTUBE_WAITS)
    if server_films.parts(film) is not None:
        raise PortalRequestError(409, SERVER_FILM)
    reader = w.transcripts

    def answer() -> dict:
        if op == "stop":
            reader.cancel(film)
        elif op == "start_full" and (reason := reader.start(film, payload.get("sound"))):
            raise PortalRequestError(409, reason)
        return {**reader.view(film, payload.get("token", 0), payload.get("since", 0), sounds=host),
                "can_control": host}
    return {"_answer": answer}


def apply(w, payload: dict) -> dict:
    """One operation on the headless room owner."""
    engine = getattr(w, "speech", None)
    if engine is None:
        raise PortalRequestError(409, ELSEWHERE)
    if "film" in payload:
        return _queued(w, payload)
    op, host = payload.get("op"), payload.get("_portal_host") is True
    if op not in READS and not host:
        raise PortalRequestError(403, HOST_ONLY)
    with _owner_settled(w.owner, 1.0) as settled:
        # Mid-change the room may look idle; a poll must not discard the job for that.
        item = _current_item(w, engine) if settled else engine.item or None
        cast_session = w.owner.cast_session if settled and item else None
    display = w.owner.playback_display(item) if item else None
    position = display[0] if display else None
    youtube = native_youtube.video_id(item) is not None
    if op == "install":
        engine.install()
    elif op == "whole":
        engine.keep_whole()
    elif op == "rename":
        engine.rename(w.owner.cast_session, payload.get("speaker"),
                      _speaker_name(payload.get("speaker"), payload.get("name")))
    elif op == "stop":
        engine.stop()
        engine.held = (item, w.owner.cast_session)
    elif op in ("start", "start_full"):
        if op == "start_full" and (not settled or type(payload.get("cast_session")) is not int
                or payload["cast_session"] != cast_session or cast_session != w.owner.cast_session):
            raise PortalRequestError(409, "Playback changed. Review the current recording before starting.")
        engine.held = None
        if item is None or position is None:
            raise PortalRequestError(409, "Start a film on the TV or speaker first.")
        if youtube:
            import youtube_transcript  # first use: not at daemon import (import budget)
            reason = youtube_transcript.start(w, engine, item)
        else:
            reason = _start(w, engine, payload, item, position)
        if reason:
            raise PortalRequestError(409, reason)
        if op == "start_full" and not youtube:
            engine.keep_whole()
    elif op == "tv_on":
        reason = NO_TV if youtube else engine.tv.request(w, engine, item, position)
        if reason:
            raise PortalRequestError(409, reason)
    elif op == "tv_off":
        engine.tv.cancel()
    # A YouTube advert or buffering reads as BUFFERING: the video's captions would not match.
    showing = not (youtube and display and display[2] == "BUFFERING")
    view = engine.view(item, position, showing)
    if op == "cues":  # a pure read: the status poll drives the TV captions
        stopped = engine.held is not None and engine.held == (item, w.owner.cast_session)
        duration = w.owner.playback_duration(item) if item and not youtube and settled else None
        duration = duration if type(duration) in (int, float) and 0 < duration <= 7 * 86400 else None
        import transcript_sound  # first use: not at daemon import (import budget)
        media = transcript_sound.casting(w.owner, item) if item and not youtube and settled else None
        sound = engine.sound if engine.item and engine.item == item else transcript_sound.heard(media)
        return {**view, **_page(w, engine, payload, position if showing else None), "stopped": stopped,
                "sounds": transcript_sound.rows(media), "sound": sound,
                "can_control": host, "source_duration": duration,
                "cast_session": cast_session if cast_session == w.owner.cast_session else None}
    tv = engine.tv.tick(w, engine, item, position, host)
    return {**view, **tv, "follow": view["follow"] or tv["tv_wanted"], "can_control": host}


def _page(w, engine, payload: dict, position: float | None) -> dict:
    page = engine.page(payload.get("token", 0), payload.get("since", 0))
    return {**page, "position": position if page["token"] else None,
            "names": engine.names(getattr(w.owner, "cast_session", 0))}


def follow(w, payload: dict) -> dict:
    """A guest's poll, answered on its own thread so it never queues ahead of the host's
    Pause or Stop. Takes no owner lock and never ends the running transcript."""
    if "film" in payload:
        return _queued(w, payload)
    engine = w.speech
    item = engine.item or None
    display = w.owner.playback_display(item) if item else None
    showing = not (display and display[2] == "BUFFERING" and native_youtube.video_id(item) is not None)
    view = engine.view(item, display[0] if display else None, showing, discard=False)
    if payload.get("op") == "cues":
        position = display[0] if display and showing else None
        return {**view, **_page(w, engine, payload, position), "can_control": False}
    tv = engine.tv.report()
    return {**view, **tv, "follow": view["follow"] or tv["tv_wanted"], "can_control": False}


def respond(handler, body: dict) -> None:
    server = handler.server
    token = handler._cookie_token()
    if server.session_participant(token) is None:
        handler._error(401, "Session expired")
        return
    key = server._session_key(token or "")
    op = body.get("op")
    capability = OPS.get(op) if isinstance(op, str) else None
    if capability is None:
        handler._error(400, "Unknown transcript action.")
        return
    if not server.session_key_has_capability(key, capability):
        handler._error(403, "Only the SmoothCast computer can install speech recognition"
                       if body.get("op") == "install" else
                       HOST_ONLY if capability == "room:host" else "This needs room control")
        return
    try:
        where = {name: body[name] for name in ("token", "since")
                 if op == "cues" and type(body.get(name)) is int and body[name] >= 0}
        if op == "start_full":
            where = {"cast_session": body.get("cast_session")}
            if type(body.get("sound")) is int:
                where["sound"] = body["sound"]
        if op == "rename":
            where = {"speaker": body.get("speaker"), "name": body.get("name")}
        if isinstance(body.get("film"), str) and len(body["film"]) <= 64:
            where["film"] = body["film"]
        result = server.dispatch("transcript", {
            "op": body["op"], **where, "_portal_auth_key": key,
            "_portal_host": bool(server.session_key_has_capability(key, "room:host"))})
        if "_answer" in result:
            result = result["_answer"]()
    except PortalRequestError as exc:
        handler._error(exc.status, str(exc))
        return
    handler._send(200, {"ok": True, **result})


def panel_html() -> str:
    """Controls inside the Smart Subtitles dialog."""
    import speech_models  # with the page, not at daemon import (import budget)
    return (_PANEL.replace("__SC_SPEECH_ABOUT__", speech_models.about_html("transcriptAbout"))
            .replace("__SC_SPEECH_SIZE__", speech_models.SUMMARY).replace("__SC_SPEECH_UPGRADE__", speech_models.UPGRADE))


def line_html() -> str:
    """The live line under Now Playing, outside the modal dialog."""
    return ('<p id="transcriptLine" class="transcript-line" aria-live="polite" style="grid-column:1/-1;text-align:center;overflow-wrap:anywhere;margin:0" hidden></p>'
            '<p id="transcriptProgress" class="field-hint" style="grid-column:1/-1;text-align:center;margin:0" hidden></p>')


_PANEL = r"""<section id="transcriptPanel" aria-labelledby="transcriptHeading">
<h3 id="transcriptHeading">Live transcript</h3>
<p class="field-hint">For a film file, speech recognition runs on the SmoothCast computer and shows its text on this page; only whoever runs SmoothCast can start it or put it on the TV. Recognition can be wrong or late. <strong>Show on TV</strong> burns the captions into the picture for everyone watching: it first transcribes further ahead, then restarts the picture at the current point. Captions on the TV start where the transcript started, and the picture may restart again later if they run out. The part of the film before that is read after the rest, for the transcript. Keep this page open so that can happen. For a YouTube video, Start fetches YouTube's own caption text instead (no audio or video download) when external video lookup is on in Settings; it is shown on this page only, is unofficial and may stop working.</p>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptInstall" hidden>Install speech engine</button>
<button type="button" data-entry-action="true" id="transcriptStart" hidden disabled>Start transcript</button>
<button type="button" data-entry-action="true" id="transcriptStop" hidden>Stop transcript</button>
<button type="button" data-entry-action="true" id="transcriptTvOn" hidden>Show on TV</button>
<button type="button" data-entry-action="true" id="transcriptTvOff" hidden>Stop updating TV captions</button></div>
<p id="transcriptStatus" role="status"></p>
__SC_SPEECH_ABOUT__
<p id="transcriptTvStatus" role="status"></p>
<script type="text/javascript">
(()=>{
const get=id=>document.getElementById(id);
let running=false,asking=false,follow=false,probed=false,refusal="",state="",idle=0,told=false;
const words={missing:"The speech engine is not installed. __SC_SPEECH_SIZE__",
  unavailable:"Speech recognition cannot be installed into this copy of SmoothCast.",
  installing:"Installing the speech engine. This can take several minutes.",ready:"Ready.",
  running:"Transcribing from the current position.",finished:"Transcript complete.",
  upgrade:"__SC_SPEECH_UPGRADE__"};
function analysisText(a){
  if(!a||!Number.isFinite(a.processed_seconds)||a.processed_seconds<0)return "";
  const elapsed=Math.floor(a.processed_seconds);
  const clock=s=>Math.floor(s/60)+":"+String(Math.floor(s%60)).padStart(2,"0");
  let text="Audio analysed: "+clock(elapsed);
  if(Number.isFinite(a.fraction)&&a.fraction>=0&&a.fraction<=1)text+=" · "+Math.floor(a.fraction*100)+"%";
  const eta=a.eta_seconds;
  if(Array.isArray(eta)&&eta.length===2&&eta.every(n=>Number.isFinite(n)&&n>=0)&&eta[1]>=eta[0])
    text+=" · transcription ETA "+clock(eta[0])+"–"+clock(eta[1]);
  return text;
}
function show(d){
  running=d.state==="running";follow=!!d.follow;
  if(d.state!==state)refusal="";  // a refusal holds until the state moves or another press
  state=d.state;
  const line=get("transcriptLine");
  const yt=!!d.youtube;
  line.textContent=d.line||(running&&!d.cues?"Listening…":"");line.hidden=!line.textContent;
  const progress=get("transcriptProgress");
  if(progress){const text=running?analysisText(d.analysis):"";if(progress.textContent!==text)progress.textContent=text;progress.hidden=!text;}
  const host=!!d.can_control,offer=host&&!!d.upgrade;
  get("transcriptInstall").hidden=!(offer||host&&d.state==="missing");
  get("transcriptInstall").textContent=offer?"Install better speech models":"Install speech engine";
  get("transcriptAbout").hidden=!host||d.state==="unavailable"||yt;
  if(!told&&!get("transcriptInstall").hidden)told=get("transcriptAbout").open=true;  // read before the press, not after it
  get("transcriptStart").hidden=!host||running||(d.state==="finished"&&!yt);  // all of it has been read
  get("transcriptStart").disabled=!(d.state==="ready"||d.state==="finished");
  get("transcriptStop").hidden=!host||!(running||(yt&&d.state!=="ready"));
  get("transcriptStatus").textContent=refusal||d.error||(d.state==="fetching"?"Fetching YouTube captions.":d.label||d.ending)||(words[d.state]||"")+(offer?" "+words.upgrade:"")+(d.installing&&d.state!=="installing"?" "+words.installing:"");
  get("transcriptTvOn").hidden=!host||yt||!!d.tv_wanted||!(running||d.state==="finished");
  get("transcriptTvOff").hidden=!host||!d.tv_wanted;
  get("transcriptTvStatus").textContent=d.tv_note||"";
}
async function ask(op){
  try{show(await post("/api/transcript",{op}))}
  catch(error){
    const text=error.message||"The transcript request failed.";
    if(op!=="status")refusal=text;
    get("transcriptStatus").textContent=text;
  }
}
for(const [id,op] of [["transcriptInstall","install"],["transcriptStart","start"],["transcriptStop","stop"],["transcriptTvOn","tv_on"],["transcriptTvOff","tv_off"]])
  get(id).addEventListener("click",()=>{refusal="";return ask(op)});
// Every second while the dialog is open or text is ahead of playback. Otherwise every fifth
// while the room casts or a line is up, so someone already here sees a transcript start and end.
setInterval(async()=>{
  if(asking||document.hidden||typeof csrf==="undefined"||!csrf)return;
  if(!(!probed||running||follow||get("subtitlesDialog").open)){
    const s=typeof shortcutState==="undefined"?null:shortcutState;  // the page's last status
    if(!(!get("transcriptLine").hidden||s&&s.active&&!s.external_view)||++idle<5)return;
  }
  idle=0;asking=true;try{await ask("status")}finally{asking=false;probed=true}
},1000);
})();
</script></section>"""
