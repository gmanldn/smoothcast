"""Live transcript of the casting film: route and panel (#8530). GTK-free."""
from __future__ import annotations

import contextlib

import error_log
import native_youtube
from portal_errors import PortalRequestError
from settings import PlaybackSettings

# Starting, stopping and TV captions reload the film: the host's alone. Guests read the text.
OPS = {"status": "room:read", "cues": "room:read", "whole": "room:host", "rename": "room:host", "correct": "room:host", "forget": "room:host", "kept": "room:host", "forget_all": "room:host", "model": "room:host", "model_get": "room:host", "start": "room:host", "start_full": "room:host", "stop": "room:host", "install": "room:host", "install_cancel": "room:host",
       "tv_on": "room:host", "tv_off": "room:host"}
READS = ("status", "cues")  # what a guest may ask
HOST_ONLY = "Only the SmoothCast computer can control the live transcript"
NO_TV = "YouTube captions are shown on this page only."
ELSEWHERE = "Live transcripts need SmoothCast's background room, which is not running here."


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
    if reader is None and getattr(w, "transcripts_wanted", bool)():
        reader = w.transcripts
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


def apply(w, payload: dict) -> dict:
    """One operation on the headless room owner."""
    engine = getattr(w, "speech", None)
    if engine is None:
        raise PortalRequestError(409, ELSEWHERE)
    op, host = payload.get("op"), payload.get("_portal_host") is True
    if op not in READS and not host:
        raise PortalRequestError(403, HOST_ONLY)
    if op in ("kept", "forget_all", "model", "model_get"):  # what the settings page shows beside its switches
        import portal_speech_model  # first use: not at daemon import (import budget)
        import portal_transcript_kept
        return (portal_transcript_kept if op in ("kept", "forget_all") else portal_speech_model).answer(w, engine, op)
    if "film" in payload:
        import transcript_queue  # first use: not at daemon import (import budget)
        return transcript_queue.asked(w, payload)
    with _owner_settled(w.owner, 1.0) as settled:
        # Mid-change the room may look idle; a poll must not discard the job for that.
        item = _current_item(w, engine) if settled else engine.item or None
        cast_session = w.owner.cast_session if settled and item else None
    display = w.owner.playback_display(item) if item else None
    position = display[0] if display else None
    youtube = native_youtube.video_id(item) is not None
    if op == "install":
        engine.install()
    elif op == "install_cancel":
        engine.cancel_install()
    elif op == "whole":
        engine.keep_whole()
    elif op == "rename":
        import transcript_words  # first use: not at daemon import (import budget)
        engine.rename(w.owner.cast_session, payload.get("speaker"),
                      transcript_words.speaker_name(payload.get("speaker"), payload.get("name")))
    elif op == "correct":
        import transcript_words  # first use: not at daemon import (import budget)
        if not engine.correct(*transcript_words.corrected(payload)):
            raise PortalRequestError(409, transcript_words.GONE)
    elif op in ("stop", "forget"):
        if op == "forget" and engine.item:
            w.transcripts.forget(engine.item)
        engine.held = (item, w.owner.cast_session)  # first: an automatic start checks it
        engine.stop(discard=op == "forget")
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
            import transcript_sound  # first use: not at daemon import (import budget)
            reason = transcript_sound.start(w, engine, payload, item, position)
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
    auto = PlaybackSettings.from_config(getattr(w, "cfg", None) or {}).auto_transcript
    return {**view, **tv, "follow": view["follow"] or tv["tv_wanted"], "can_control": host, "auto": auto}


def _page(w, engine, payload: dict, position: float | None) -> dict:
    page = engine.page(payload.get("token", 0), payload.get("since", 0), payload.get("fixes", 0))
    kept = getattr(getattr(w, "_transcripts", None), "kept", None)  # the reader is there whenever texts are kept
    keeps = kept is not None and kept.on() and native_youtube.video_id(engine.item) is None
    return {**page, "keeps": keeps, "unkept": keeps and kept.failed, "position": position if page["token"] else None,
            "names": engine.names(getattr(w.owner, "cast_session", 0))}


def follow(w, payload: dict) -> dict:
    """A guest's poll, answered on its own thread so it never queues ahead of the host's
    Pause or Stop. Takes no owner lock and never ends the running transcript."""
    if "film" in payload:
        import transcript_queue  # first use: not at daemon import (import budget)
        return transcript_queue.asked(w, payload)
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
        where = {name: body[name] for name in ("token", "since", "fixes")
                 if op == "cues" and type(body.get(name)) is int and body[name] >= 0}
        if op == "start_full":
            where = {"cast_session": body.get("cast_session")}
            where.update({name: body[name] for name, kind in (("sound", int), ("language", str), ("again", bool)) if type(body.get(name)) is kind})
        if op in ("rename", "correct"):
            where = {name: body.get(name) for name in (("speaker", "name") if op == "rename" else ("token", "line", "text"))}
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
    import portal_transcript_panel  # with the page, not at daemon import (import budget)
    return portal_transcript_panel.panel_html()


def line_html() -> str:
    """The live line under Now Playing, outside the modal dialog."""
    import portal_transcript_panel  # with the page, not at daemon import (import budget)
    return portal_transcript_panel.line_html()
