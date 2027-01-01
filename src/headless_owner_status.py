"""Receiver-status half of ``HeadlessOwner`` (#3369, #2007). GTK-free.

The owner arms ``receiver_watch.ReceiverStatus`` when a play is accepted, subscribes
once the port connects (before the LOAD), and acts on outcomes here, on its worker:
finished follows the desktop finish plan (``cast_session._on_finished``: autonext,
loop, loop_all) or leaves the room idle with the receiver kept; failed and lost are
reported in ``last_error`` and release the receiver. The stream is retired without a
STOP, as the desktop never stops after a confirmed IDLE. A failed LOAD or a recoverable
failure / loss leaves one ``headless_recovery`` offer for the room page (#3579, #3062);
``recover`` runs it through the normal play path. Kept apart from ``headless_owner``
so the command seam stays small.
"""
from __future__ import annotations

import time
from dataclasses import replace

import error_log
import headless_recovery
import native_youtube
from headless_youtube_reattach import YouTubeReattachMixin
import web_recovery
from headless_takeover import PLAY_NOW, RETRY

OWNER_ID = "core"
SKIP_LIMIT = 3  # items in a row an auto-advance tries before it gives up


def _record_failure() -> None:
    """Count the failure as ``headless_owner._record`` does (#3330), without importing
    the owner: that module imports this one."""
    import install_store  # deferred: keeps the owner importable without the store
    install_store.record_event("cast_failed")

ADVANCE_GRACE = 3.0  # seconds: a page's status poll plus a person's reaction


class ReceiverStatusMixin(YouTubeReattachMixin):
    """Needs the owner's ``_port``, ``_lock``, ``_spawn``, ``room``, ``last_error``,
    ``_send`` and ``_play``; sets ``_status``, ``settings``, ``on_change``, ``recovery``. The takeover mixin keeps
    a displaced caster's offer beside this one (#8818)."""

    def _init_status(self, status, settings) -> None:
        """``status(on_event)`` builds the watcher (``receiver_watch.ReceiverStatus`` in
        the daemon); ``settings()`` is the user's live config (autonext, loop)."""
        self._status = status(self._on_status_event) if status is not None else None
        observe = getattr(self._status, "observe_samples", None)
        if observe is not None:  # our stream's samples reach the *current* port (#3631)
            observe(lambda info, active: getattr(self._port, "observe", _ignore)(info, active))
        self.settings = settings or dict
        # Called after an outcome changed the room, as the local API's on_change is
        # after a command: the portal republishes and the queue is saved.
        self.on_change = None
        self.recovery = headless_recovery.Recovery()
        self._recovery_revision: int | None = None
        self._recovery_evidence = None  # private; never part of room status
        self._auto_load = (0, 0)  # (LOAD generation the queue chose, failures before it)
        self._ran_out = False  # the last outcome's ``WatchEvent.ran_out``
        self._advanced_at = float("-inf")  # when the queue last moved on by itself
        self._advanced_load = 0  # the LOAD generation that move made
        self._stop_asked: int | None = None  # LOAD a person stopped, acknowledged or not (#9806)

    def _close_status(self) -> None:
        if self._status is not None:
            self._status.close()

    def _arm(self, item: str, port) -> None:
        self.recovery.clear()  # a new play supersedes the failed one
        self._recovery_evidence = None
        generation = self._load_generation
        bind = getattr(port, "bind_hls_identity", None)
        status = self._status
        exact = (bind is not None and callable(getattr(status, "bind_content", None))
                 and native_youtube.video_id(item) is None)
        if status is not None:
            if exact:
                status.arm(item, generation=generation, require_content_identity=True)
            else:
                status.arm(item, generation=generation)
        if bind is not None:
            bind((lambda url: status.bind_content(url, generation=generation)) if exact else None)

    def _disarm(self) -> None:
        self._recovery_evidence = None
        if self._status is not None:
            self._status.disarm()

    def _start_status(self, port) -> None:
        """Subscribe once the receiver is connected, before the LOAD goes out."""
        if getattr(port, "pace", None) is not None:  # #5549: it reports, the owner decides
            port.pace.on_slow = lambda media: self._on_slow_encode(port, media)
        load = self._load_generation  # the LOAD these hooks speak for; #9947: a feedless port's end
        for hook, ran_out in (("on_encoder_death", False), ("on_media_end", True)):
            if hasattr(port, hook):
                setattr(port, hook, lambda media, ran_out=ran_out: self._port_ended(port, media, load, ran_out))
        if hasattr(port, "on_tv_seek"):
            port.on_tv_seek = lambda media, position: self._on_tv_seek(port, media, position, load)
        if hasattr(port, "on_subtitles_ready"):  # a TV that is sent whole films: this one is prepared now
            port.on_subtitles_ready = lambda media, index: self._subtitles_ready(port, load, index)
        if hasattr(port, "on_source_lost"):
            port.on_source_lost = lambda media, why: self._port_ended(port, media, load, False, why)
        connect = getattr(port, "connect", None)
        if self._status is None or connect is None:
            return
        try:
            device = connect()
        except Exception:  # noqa: BLE001 - the LOAD that follows refuses and reports it
            error_log.log("Receiver status watch could not connect", exc_info=True,
                          code="cast.backend_failure")
            return
        self._status.start(device)

    def _subtitles_ready(self, port, generation: int, index: int) -> None:
        if generation == self._load_generation:
            self.handle("subtitles", {"index": index}, expected_port=port)

    _restarting = False

    def _restart_play(self, port, media: str, start: float) -> dict:
        """LOAD the same cast again (seek, subtitles, lighter picture); hold ``_lock``."""
        self._restarting = True
        try:
            return self._play(port, media, start=start)
        finally:
            self._restarting = False

    def _on_status_event(self, event) -> None:
        """Called on the status feed's thread: act on the owner's worker, never there."""
        generation = getattr(event, "generation", None)
        if generation is None:
            generation = self._load_generation
        (self._spawn or (lambda work: work()))(lambda: self._apply_status(event, generation))

    def _port_ended(self, port, media: str, generation: int, ran_out: bool,
                    why: str = "The media converter stopped unexpectedly.") -> None:
        """The item ran out (#9947), or our converter (#8904) or its source (#9319) died mid-play."""
        import receiver_watch  # deferred, as in _apply_status
        if port is self._port:
            self._on_status_event(receiver_watch.WatchEvent(
                receiver_watch.FINISHED if ran_out else receiver_watch.FAILED, media,
                "" if ran_out else why, generation))

    def _apply_status(self, event, generation: int) -> None:
        """finished: the desktop's finish plan (next item, repeat) or idle with the
        receiver kept; failed / lost: report, release, retire the stream."""
        import receiver_watch  # deferred: engine imports stay out of a receiver-less daemon
        with self._lock:
            if self._closing or generation != self._load_generation:
                return
            if not self._load_idle.is_set():
                self._pending_status = (event, generation)
                return  # retire/advance only after the current LOAD has settled
            port = self._port
            snap = self.room.snapshot()
            state = snap["playback"]
            if (port is None or state["owner"] != OWNER_ID or state["item"] != event.item
                    or state["status"] == "idle"):
                return  # superseded: the user stopped, switched or the receiver went away
            cut = (getattr(port, "stopped_short", lambda _item: None)(event.item)
                   if event.kind == receiver_watch.FINISHED else None)
            if cut is not None:  # the stream ended before its source did (#8953): not a finish
                event = replace(event, kind=receiver_watch.FAILED,
                                detail="Playback ended early: the rest of this item was not converted.")
            self._ran_out = event.ran_out
            how = ("failed" if event.kind == receiver_watch.FAILED and not event.tv_away
                   else "stopped" if event.stopped_at_receiver else "ended")
            failure = ("" if event.kind == receiver_watch.FINISHED
                       else event.detail or "The receiver stopped playing.")
            if self._outcome_locked(port, how, failure, getattr(port, "position", lambda: None)() if cut is None else cut,
                                    retry=event.allow_recovery):
                port = None  # a waiting cast owns the stream now: nothing to retire
                if event.kind == receiver_watch.FAILED:
                    _record_failure()
            elif event.kind == receiver_watch.FINISHED and self._ab_replay_finished(
                    port, event.item, event.stopped_at_receiver):
                port = None  # the replay from A owns the stream now
            elif event.kind == receiver_watch.FINISHED:
                items = [entry["item"] for entry in snap["queue"]["items"]]
                youtube = native_youtube.video_id(event.item) is not None
                # The TV's YouTube app autoplays its own pick, so a finished video always hands on.
                config = {**self.settings(), "autonext": True} if youtube else self.settings()
                successor = self.room.successors.after(event.item, items)
                if successor is None and items and config.get("loop_all") and self.room.successors.removed(event.item):
                    successor = items[0]  # the removed item was last: repeat all wraps
                following, self._youtube_closed = receiver_watch.next_item(  # a new chain
                    event.item, items, config, successor=successor), False
                if following and self._stop_asked != generation:  # Stop means nothing follows
                    if youtube and native_youtube.video_id(following) is None:
                        self._end_youtube(port)  # or it autoplays meanwhile
                    self._advance_locked(port, following, 0)
                    port = None  # the next item owns the stream now: nothing to retire
                else:
                    if youtube:
                        self._end_youtube(port)  # or it autoplays
                    self._send("stop")  # nothing plays now; the receiver stays ours
            else:
                self.last_error = event.detail or "The receiver stopped playing."
                if event.kind == receiver_watch.FAILED:
                    _record_failure()
                self._send("stop")
                self._send("release")
                if event.allow_recovery:
                    self._offer_recovery(port, event.item, cut, evidence=event.recovery)
                else:
                    # The receiver's explicit relinquishment is authoritative,
                    # even before external playback observation catches up.
                    self.recovery.clear()
                    self._recovery_evidence = None
            # Keep cleanup ordered with the next LOAD: Session.stop clears
            # shared HLS state, so retiring outside this fence could erase it.
            if port is not None:
                self._on_tv = False
            retire = getattr(port, "retire", None)
            if retire is not None:
                retire()
            if port is not None:
                self._load_dispatched = False
        if self.on_change is not None:
            self.on_change()

    def _advance_locked(self, port, media: str, failures: int) -> None:
        self._auto_load = (self._load_generation + 1, failures)
        self._advanced_load = self._load_generation + 1
        if media != self.room.snapshot()["playback"]["item"]:  # repeat-one moves nowhere
            self._advanced_at = time.monotonic()  # before the room names the new item
        self._play(port, media)

    def just_advanced(self) -> bool:
        """A Next now was aimed at the item the queue has only just left."""
        return time.monotonic() - self._advanced_at < ADVANCE_GRACE and self._load_generation <= self._advanced_load

    def _skip_failed_locked(self, port, media: str) -> bool:
        """A LOAD the queue chose was refused: play what follows it, bounded. True when
        another item was tried; otherwise the YouTube app is closed so it cannot autoplay."""
        import receiver_watch  # deferred, as in _apply_status
        generation, failures = self._auto_load
        if generation != self._load_generation:
            return False  # a person's own play: report it, choose nothing for them
        self._auto_load = (0, 0)
        if self.external.active() or getattr(port, "taken_over", lambda: False)():
            return False
        items = [entry["item"] for entry in self.room.snapshot()["queue"]["items"]]
        following = receiver_watch.next_item(
            media, items, {**self.settings(), "autonext": True, "loop": False},
            successor=self.room.successors.after(media, items))
        last = not following or following == media or failures + 1 >= SKIP_LIMIT
        if last or native_youtube.video_id(following) is None:  # as after a finished video
            self._end_youtube(port, native_youtube.video_id(media) is None)  # a file opened no app
        if last:
            return False
        self._advance_locked(port, following, failures + 1)
        self.last_error = "Skipped an item that did not start."
        return True

    # -- a seek on the TV's own bar, outside what is encoded (#10670) --------------
    def _on_tv_seek(self, port, media: str, position: float, generation: int) -> None:
        def follow() -> None:  # the status feed's thread only reports
            with self._lock:
                state = self.room.snapshot()["playback"]
                if (self._closing or port is not self._port or generation != self._load_generation
                        or not self._load_idle.is_set() or state["owner"] != OWNER_ID
                        or state["item"] != media or state["status"] == "idle" or self.external.active()):
                    return
                self._restart_play(port, media, position)
            if self.on_change is not None:
                self.on_change()
        (self._spawn or (lambda work: work()))(follow)

    # -- slower-than-playback encode (#5549) --------------------------------------
    def _on_slow_encode(self, port, media: str) -> None:
        generation = self._load_generation  # on the pace thread: act on the owner's worker
        if (self._closing or port is not self._port or not self._load_idle.is_set()
                or self.room.snapshot()["playback"]["status"] != "playing"):
            return  # asked again on the next sample; no worker for a refusal known here
        (self._spawn or (lambda work: work()))(lambda: self._step_down(port, media, generation))

    def _step_down(self, port, media: str, generation: int) -> None:
        """Restart our settled, playing ``media`` once, where it was, with the lighter picture:
        never a paused item, a newer play, a stop, another app's cast or a well-fed receiver."""
        with self._lock:
            state = self.room.snapshot()["playback"]
            if (self._closing or port is not self._port or generation != self._load_generation
                    or not self._load_idle.is_set() or state["owner"] != OWNER_ID
                    or state["item"] != media or state["status"] != "playing"
                    or self.external.active() or not getattr(port, "starving", lambda: True)()):
                return
            position = getattr(port, "position", lambda: None)()
            # Unknown source time is not permission to restart from zero.
            if type(position) not in (int, float) or not 0 <= position < 1e12:
                return
            # A TV playing steadily reports nothing: the last report can be many minutes old.
            display = getattr(port, "playback_display", lambda _media: None)(media)
            if display is not None and display[0] is not None:
                position = display[0]
            if not port.pace.step_down(media, require_slow=True):
                return
            self._restart_play(port, media, position)
        if self.on_change is not None:
            self.on_change()

    def encode_pace(self, media: str) -> dict | None:
        """The current LOAD's encode pace for the room status (cached; no I/O), or None."""
        port, generation = self._port, self._load_generation
        read = getattr(port, "pace_view", None)
        view = read(media) if read is not None else None  # the port fences its own LOAD
        return view if port is self._port and generation == self._load_generation else None

    # -- one-click recovery (#3579, #3062) --------------------------------------
    def _offer_recovery(self, port, media: str, position: float | None = None, *, evidence=None) -> None:
        """After a failure was reported in ``last_error``: plan the room page's one offer,
        at ``position`` or else the stream's last confirmed second (the desktop's tracker)."""
        self._recovery_evidence = None
        self._forget_failure_locked()  # one unlabelled offer at a time
        if evidence is not None:
            resolve = getattr(port, "recovery_position", None)
            confirmed = resolve(media, evidence) if callable(resolve) else None
            if confirmed is not None:
                position = confirmed
                self._recovery_evidence = evidence
        if position is None:
            position = getattr(port, "position", lambda: None)()
        self._recovery_revision = self.room.snapshot()["playback"]["revision"]
        self.recovery.failed(media, getattr(port, "name", "") or "", _identity(port, self._load_generation),
                             self.last_error, position=position,
                             duration=getattr(port, "duration", lambda: None)())
        if self.recovery.pending is None:
            self._recovery_evidence = None

    def _recovery_facts(self, closing: bool) -> dict:
        """What ``web_recovery.refusal`` reads, from the daemon's room and port."""
        state = self.room.snapshot()["playback"]
        owner, status = state["owner"], state["status"]
        port = self._port
        external = getattr(self, "external", None)  # another app's cast (#3920): never reclaim it
        return {"closing": closing or self._closing,
                "external": (bool(owner) and owner != OWNER_ID)
                or bool(external is not None and external.active()),
                "session_active": ((owner == OWNER_ID and status != "idle")
                                   or (self.recovery.pending is not None
                                       and state["revision"] != self._recovery_revision)),
                "current_selection": getattr(port, "name", "") or "",
                "current_identity": _identity(port, self._load_generation)}

    def recovery_offer(self, *, closing: bool = False) -> dict | None:
        """``status.cast_recovery`` for the room page; None when stale or unsafe."""
        return (self.recovery.offer(self._recovery_facts(closing))
                or self.takeover_retry_offer(closing=closing))

    def recover(self, token: object, *, closing: bool = False) -> str | None:
        """Run the offered recovery for ``token`` once; a refusal message, or None.
        The remembered cast's Play now (#8818) shares this action with its own token range."""
        if type(token) is int and token >= RETRY:
            return self.takeover_retry(token - RETRY)
        if type(token) is int and token >= PLAY_NOW:
            return self.takeover_play_now(token - PLAY_NOW)
        with self._lock:
            pending, refused = self.recovery.take(token, self._recovery_facts(closing))
            if refused is not None:
                return refused
            # A confirmed offer carries its private guard to the one guarded LOAD;
            # an unconfirmed (legacy/startup) failure keeps the plain manual retry.
            evidence, self._recovery_evidence = self._recovery_evidence, None
            reply = self._play(self._port, pending.path, start=pending.position,
                               expected_revision=self._recovery_revision,
                               recovery_guard=evidence.guard() if evidence is not None else None)
        if reply.get("accepted"):
            return None
        if reply.get("reason") in {"stale_revision", "receiver_busy"}:
            return web_recovery.PLAYBACK_CHANGED
        return "The receiver did not accept this media. Check the TV and try again."


def _ignore(*_args) -> None:
    pass


def _identity(port, generation: int) -> tuple[str, str, int] | None:
    """A retry belongs to this attachment/LOAD epoch, not just a receiver name."""
    name = getattr(port, "name", "") if port is not None else ""
    return (name, str(getattr(port, "host", "") or ""), generation) if name else None
