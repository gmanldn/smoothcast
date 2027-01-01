"""Headless receiver-owner seam for the windowless core (#1232, #2007). GTK-free.

``HeadlessOwner`` is the single authority that turns local-API commands into
queue and playback state (``RoomService``) and drives one ``ReceiverPort``.
The port is the only thing that touches a receiver: production adapters
(CASTV2/DLNA, future slices) implement it, tests use fakes. With no port
attached, receiver commands are refused honestly; the queue still works because
the core owns it.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from typing import Protocol

import error_log
from headless_audio_live import AudioLiveMixin
from headless_ab_repeat import ABRepeatMixin
import headless_external
import native_youtube
import server_films
from headless_owner_status import ReceiverStatusMixin
from headless_takeover import Caster, TakeoverMixin
from room_service import RoomService
import task_runtime
from headless_recovery import UNREACHABLE

OWNER_ID = "core"
# Longest a transport command waits for a pending LOAD when its caller sets no budget.
LOAD_WAIT = 60.0
EXIT_BUDGET = 5.0  # assumed until stop_for_shutdown names its own
EXIT_MARGIN = 1.0  # left of the exit budget for the last receiver read and STOP
EXTERNAL_COMMANDS = frozenset({"pause", "resume", "stop", "seek", "volume", "mute"})


class ReceiverPort(Protocol):
    """One bound receiver. Each call returns True only when the receiver accepted it."""

    name: str

    def load(self, media: str, start: float = 0.0) -> bool: ...
    def pause(self) -> bool: ...
    def resume(self) -> bool: ...
    def stop(self) -> bool: ...
    def seek(self, position: float) -> bool: ...
    def set_volume(self, level: float) -> bool: ...
    # Optional audio surface (#3764). A port that lacks ``has_volume_control`` is
    # treated as controllable; ``audio`` is a cached read, ``refresh_audio`` one
    # bounded receiver read.
    def set_muted(self, muted: bool) -> bool: ...
    def has_volume_control(self) -> bool: ...
    def audio(self) -> dict: ...
    def refresh_audio(self) -> dict: ...


def _refuse(reason: str, command: str) -> dict:
    if command == "play":  # every refused cast leaves its reason in the log (#10650)
        error_log.log(f"Cast refused: {reason}.")
    return {"accepted": False, "reason": reason, "command": command}


def _record(event_type: str) -> None:
    """Count a cast event in the activity store as the GTK app does (#3330); never raises."""
    import install_store  # deferred: keeps the owner importable without the store
    install_store.record_event(event_type)


def _load(port: ReceiverPort, media: str, start: float, settings=None, guard=None,
          films_elsewhere=None) -> bool:
    if films_elsewhere is not None and server_films.parts(media) is not None:
        films_elsewhere(port)  # whatever starts it: a person, autoplay, Try again, a restart
    if guard is not None:  # confirmed recovery: the port's guarded entry or a refusal, never a plain LOAD (#8142)
        guarded = getattr(port, "load_recovery", None)
        return bool(callable(guarded) and guarded(media, start, guard))
    if native_youtube.video_id(media) is not None and not getattr(port, "NATIVE_YOUTUBE", False):
        return False
    if server_films.refusal(media, port):
        return False
    bind = getattr(port, "bind_audio_settings", None)
    if settings is not None and callable(bind):
        bind(settings)
    return port.load(media, start=start) if start > 0 else port.load(media)


def _refused_message(media: str, port: ReceiverPort, guard: dict | None) -> str:
    if native_youtube.video_id(media):
        return "YouTube playback was not confirmed. Choose a compatible Cast TV or open it in YouTube."
    if refusal := server_films.refusal(media, port):
        return refusal
    # A guarded recovery is never re-offered (#8142), so it must not ask for Try again.
    if guard is None and getattr(port, "load_unreachable", False) is True:
        return UNREACHABLE
    if guard is None and (refusal := getattr(port, "load_refusal", "")):
        return refusal
    return "The receiver did not accept the media."


def run_in_thread(work: Callable[[], None]) -> bool:
    """Runtime-owned work; report refusal during shutdown."""
    runtime = task_runtime.shared()
    return runtime.spawn_daemon(
        "owner-load", runtime.scope(), lambda _scope: work(), thread_name="sc-owner-load") is not None


class HeadlessOwner(ABRepeatMixin, AudioLiveMixin, TakeoverMixin, ReceiverStatusMixin):
    """``spawn`` runs ``port.load`` off the caller: a slow LOAD (encoder start, HLS
    verification) must not hold the owner scheduler. Without it, play is synchronous."""

    _owner_id = OWNER_ID

    def __init__(self, room: RoomService | None = None, port: ReceiverPort | None = None,
                 spawn: Callable[[Callable[[], None]], bool | None] | None = None, *,
                 status: Callable[[Callable[[object], None]], object] | None = None,
                 settings: Callable[[], dict] | None = None,
                 clock: Callable[[], float] = time.monotonic, schedule=None) -> None:
        self._init_takeover(clock, schedule)
        self._init_ab_repeat()
        self.room = room if room is not None else RoomService()
        self._port = port
        self._spawn = spawn
        self.on_attached: Callable[[], object] | None = None  # after a receiver binds
        self.films_elsewhere: Callable[[object], None] | None = None  # lets a port read the home's server films
        self.last_error = ""
        self._lock = threading.Lock()
        self._load_generation = 0
        self._load_origin: tuple[int, str, float] | None = None
        self._load_idle = threading.Event()
        self._load_idle.set()
        self._queued_load: tuple[ReceiverPort, str, int, float, dict | None] | None = None
        self._pending_status = None
        self._detaching = False
        self._closing = False
        self._exit_by: float | None = None  # set once closing
        self._load_dispatched = False
        # Stop while a LOAD is pending: the receiver is stopped by the load worker, once it settles.
        self._owed_stop: ReceiverPort | None = None
        self._withdrawn = False
        self._on_tv = False  # a LOAD of ours was accepted and nothing has ended it since
        # Told, off the owner lock, when the receiver refused a LOAD that was still ours (#5510).
        self.on_load_failed: Callable[[str], None] | None = None
        self._init_status(status, settings)  # receiver status watch (#3369)
        # Another app's cast on the bound receiver (#3920): fed by the hosted room's
        # ``headless_external.ExternalWatch``; transport commands act on it when we own nothing.
        self.external = headless_external.ExternalPlayback()
        self.external_poke: Callable[[], None] | None = None  # re-observe soon after a command
        # With no receiver bound, the observer port of the discovered receiver showing
        # external media (``ExternalWatch.port_for``), so its transport still works.
        self.external_port: Callable[[str | None], object] | None = None

    @property
    def has_receiver(self) -> bool:
        return self._port is not None

    def attach(self, port: ReceiverPort) -> bool:
        """Bind a receiver; refused while another is bound (never two owners)."""
        with self._lock:
            if self._closing or self._port is not None or self._detaching or not self._load_idle.is_set():
                return False
            self._port = port
        if self.on_attached is not None and self._spawn is not None:
            self._spawn(self.on_attached)  # off the caller's thread: it may start playback
        return True

    def spawn_resume(self, resume: Callable[[], object]) -> None:
        if self._spawn is not None:
            self._spawn(resume)

    def detach(self) -> None:
        """Drop the receiver and release ownership; the queue is kept."""
        with self._lock:
            if self._detaching:
                self._load_generation += 1  # cancel any reserved replacement
                return
            self._detaching = True
            self._new_cast_session()
            port, self._port = self._port, None
            self._ab_clear()
            self._cancel_preparing_load(port)
            self._load_dispatched = self._on_tv = False
            self._load_generation += 1
            self._queued_load = self._pending_status = None
            self._drop_held_audio_locked()
            self._disarm()
            self._clear_takeover_locked()
            if port is not None and self.room.snapshot()["playback"]["owner"] == OWNER_ID:
                self._send("release")
        try:
            self._close_status()
        finally:
            with self._lock:
                self._detaching = False

    def switch_idle(self, port: ReceiverPort, retire: Callable[[ReceiverPort], None]) -> bool:
        """Reserve the owner during idle receiver replacement, including old-port cleanup."""
        with self._lock:
            state = self.room.snapshot()["playback"]
            if self._closing or self._detaching or not self._load_idle.is_set() or state["status"] != "idle":
                return False
            self._detaching = True
            previous, self._port = self._port, None
            self._load_dispatched = False
            self._load_generation += 1
            generation = self._load_generation
            self._pending_status = None
            self._drop_held_audio_locked()
            self._disarm()
            self._clear_takeover_locked()
            if state["owner"] == OWNER_ID:
                self._send("release")
        installed = False
        try:
            self._close_status()
            if previous is not None:
                retire(previous)
            with self._lock:
                if generation == self._load_generation:
                    self._port = port
                    installed = True
        finally:
            with self._lock:
                self._detaching = False
        return installed

    def update_busy(self) -> bool:
        """Treat an in-flight load or receiver replacement as busy, even before playback."""
        with self._lock:
            return self._update_busy_locked()

    def _update_busy_locked(self) -> bool:
        return (self._closing or self._detaching or not self._load_idle.is_set()
                or self.room.snapshot()["playback"]["status"] != "idle")

    def reserve_idle_update_shutdown(self) -> bool:
        """Atomically fence new commands before the verified update helper requests exit."""
        with self._lock:
            if self._update_busy_locked():
                return False
            self._closing = True
            return True

    def _cancel_preparing_load(self, port) -> None:
        """Signal cancellation only; the serial LOAD worker owns all cleanup."""
        if not self._load_idle.is_set():
            cancel = getattr(port, "cancel_load", None)
            if cancel is not None:
                cancel()

    def begin_shutdown(self) -> None:
        """Close admission and invalidate undispatched LOADs before saving state."""
        with self._lock:
            if self._closing:
                return
            self._closing = True
            self._exit_by = time.monotonic() + EXIT_BUDGET - EXIT_MARGIN
            self._load_generation += 1
            self._queued_load = self._pending_status = None
            self._disarm()
            self._disarm_audio_locked()
            self._ab_clear()
            self._clear_takeover_locked()
            self._cancel_preparing_load(self._port)
            if not self._load_dispatched and self.room.snapshot()["playback"]["owner"] == OWNER_ID:
                self._send("release")

    def stop_for_shutdown(self, timeout: float) -> bool:
        """Stop only after LOAD settles; never issue STOP for an unstarted play."""
        self._exit_by = time.monotonic() + timeout - EXIT_MARGIN
        if not self._load_idle.wait(timeout):
            return False
        with self._lock:
            if self.room.snapshot()["playback"]["owner"] != OWNER_ID:
                return True
            if not self._load_dispatched:
                self._send("release")
                return True
            if self._port is not None:
                self._port.stop_cutoff = self._stop_cutoff
            return bool(self._port is not None and
                        self._receiver_command(self._port, "stop", {})["accepted"])

    def snapshot(self) -> dict:
        snap = self.room.snapshot()
        snap["receiver"] = getattr(self._port, "name", None)
        snap["last_error"] = self.last_error
        return snap

    def loading(self) -> bool:
        """True while a LOAD is still preparing (probe, encoder, receiver handshake)."""
        return not self._load_idle.is_set()

    def note_length(self, media: str, seconds: float) -> None:
        """A catalogue length, so an advert's cannot stand in for the video's."""
        for target in (self._port, self._status):
            note = getattr(target, "note_length", None)
            if note is not None and seconds:
                note(media, seconds)

    def playback_duration(self, media: str) -> float:
        """Read the current LOAD's duration without waiting on the receiver."""
        generation = self._load_generation
        duration_for = getattr(self._port, "duration_for", None)
        if duration_for is None or not self._load_idle.is_set():
            return 0.0
        duration = duration_for(media)
        return duration if generation == self._load_generation else 0.0

    def playback_display(self, media: str):
        """Read only the current LOAD's cached source clock, fenced against handoff."""
        port, generation = self._port, self._load_generation
        read = getattr(port, "playback_display", None)
        if read is None or not self._load_idle.is_set():
            return None
        display = read(media)
        if port is not self._port or generation != self._load_generation or not self._load_idle.is_set():
            return None
        state = self.room.snapshot()["playback"]
        if state["owner"] != OWNER_ID or state["item"] != media or state["status"] == "idle":
            return None
        return display

    def playback_levels(self, media: str) -> dict | None:
        """Output levels of the settled current LOAD; None when nothing is measured."""
        read = getattr(self._port, "playback_levels", None)
        if read is None or not self._load_idle.is_set() or not self.own_playback():
            return None
        return read(media)

    def levels_note(self, media: str) -> str | None:
        """Why the settled current LOAD cannot be metered; None when it can be."""
        read = getattr(self._port, "levels_note", None)
        if read is None or not self._load_idle.is_set() or not self.own_playback():
            return None
        return read(media)

    def source_start(self, media: str) -> float | None:
        """Requested source anchor for the current LOAD, not receiver confirmation."""
        origin = self._load_origin
        if origin is None or origin[:2] != (self._load_generation, media):
            return None
        state = self.room.snapshot()["playback"]
        if (origin is not self._load_origin or origin[0] != self._load_generation
                or state["owner"] != OWNER_ID or state["status"] == "idle" or state["item"] != media):
            return None
        return origin[2]

    def preview_media(self, media: str):
        """Generation-fenced cached metadata; never probe or dial a receiver here."""
        port, generation = self._port, self._load_generation
        state = self.room.snapshot()["playback"]
        if (not self._load_idle.is_set() or state["owner"] != OWNER_ID
                or state["status"] == "idle" or state["item"] != media):
            return None
        read = getattr(port, "preview_media", None)
        info = read(media) if read is not None else None
        if (info is None or port is not self._port or generation != self._load_generation
                or not self._load_idle.is_set()):
            return None
        current = self.room.snapshot()["playback"]
        return (str(generation), info) if (current["owner"] == OWNER_ID
                and current["status"] != "idle" and current["item"] == media) else None

    def receiver_view(self) -> dict:
        """Host, state, has_info and active of the bound receiver (an offline stub if none)."""
        view = getattr(self._port, "view", None)
        if self._port is None or view is None:
            return {"host": "", "state": "OFFLINE", "has_info": False, "active": False}
        return view()

    def receiver_audio(self) -> dict:
        """Last acknowledged volume (whole percent) and mute of the bound receiver, from
        the port's cache; ``None`` values mean unknown or no control. Never does I/O."""
        audio = getattr(self._port, "audio", None)
        raw = audio() if audio is not None else {}
        volume, muted = raw.get("volume"), raw.get("muted")
        return {"volume": volume if type(volume) is int else None,
                "muted": muted if type(muted) is bool else None}

    # -- commands -----------------------------------------------------------
    def handle(self, command: str, args: dict, *, load_wait: float = LOAD_WAIT,
               expected_port: ReceiverPort | None = None, caster: Caster | None = None) -> dict:
        """Run one command. A transport command waits at most ``load_wait`` seconds in
        total for a pending LOAD to settle, then is refused as ``loading`` and never runs
        late. A ``play`` with a ``caster`` may wait as next up (#8818). Callers on the room
        owner thread pass a wait shorter than their own
        request budget, so a slow LOAD cannot freeze every other room operation (#5502)."""
        if self._closing:
            return _refuse("closing", command)
        if command == "queue.add":
            with self._lock:
                return _refuse("closing", command) if self._closing else self._queue_add(args["media"])
        if command == "stop" and self._port is not None and not self._load_idle.is_set():
            reply = self._withdraw_load(expected_port)
            if reply is not None:
                return reply
        if command in ("volume", "mute") and self._port is not None and not self._load_idle.is_set():
            held = self._hold_audio(command, args, expected_port)
            if held is not None:
                return held
        observed = self._port
        generation = self._load_generation
        deadline = time.monotonic() + max(0.0, load_wait)
        if command != "play" and not self._load_idle.wait(max(0.0, load_wait)):
            return _refuse("loading", command)
        wait_loaded = getattr(observed, "wait_loaded", None) if command != "play" else None
        # Wait outside the owner lock, and never execute after an expired wait. Both
        # waits share one budget: the second gets only what the first left.
        if wait_loaded is not None and not wait_loaded(max(0.0, deadline - time.monotonic())):
            return _refuse("loading", command)
        with self._lock:
            if self._closing:
                return _refuse("closing", command)
            port = self._port
            if expected_port is not None and port is not expected_port:
                return _refuse("receiver_changed", command)
            # Fence before either route: a command for a detached owned
            # receiver must never fall through to the external observer.
            if command != "play" and (port is not observed or not self._load_idle.is_set()
                                      or generation != self._load_generation
                                      or (wait_loaded is not None and not wait_loaded(0))):
                return _refuse("loading", command)
            if port is None:
                observer = self._unbound_external_port() if command in EXTERNAL_COMMANDS else None
                if observer is not None:
                    return self._external_command(observer, command, args)
                return _refuse("no_receiver_owner", command)
            if command == "play":
                self.room.forget_successor(args["media"])  # casters skip _receiver_command (#9835)
            if command == "play" and caster is not None:
                return self._cast_locked(port, args["media"], args.get("start", 0.0), caster)
            reply = self._receiver_command(port, command, args)
            if reply["accepted"] and command in ("seek", "pause", "resume"):
                self._stop_asked = None  # watching on after a refused Stop (#9835)
            if command == "stop" and reply.get("reason") == "not_playing":
                self._clear_takeover_locked()  # Stop leaves no card behind
            return reply

    def _withdraw_load(self, expected_port: ReceiverPort | None) -> dict | None:
        """Stop always works: withdraw our pending LOAD instead of waiting for it. Nothing
        is sent to the receiver while it prepares; the load worker stops it afterwards.
        None means this is not ours to withdraw."""
        with self._lock:
            port = self._port
            if self._closing or port is None or self._load_idle.is_set():
                return None
            if expected_port is not None and port is not expected_port:
                return _refuse("receiver_changed", "stop")
            state = self.room.snapshot()["playback"]
            if state["owner"] == OWNER_ID and state["status"] != "idle":
                self._load_generation += 1
                self._new_cast_session()
                self._queued_load = self._pending_status = None
                self._drop_held_audio_locked()
                self._cancel_preparing_load(port)
                if self._load_dispatched:  # something of ours was sent: it may be on the TV
                    self._owed_stop = port
                self._load_dispatched = False
                self._withdrawn = True
                self._disarm()
                self.recovery.clear()
                self._clear_takeover_locked()
                _record("cast_stop")
                self._send("stop")
                self._send("release")
            elif state["owner"] is not None or not self._withdrawn:
                return None
            return {"accepted": True, "command": "stop"}

    def _stop_cutoff(self) -> float | None:
        """When a Stop still watching for a withdrawn LOAD must give up: now once a newer
        LOAD waits for the worker (it replaces that stream), else by the exit budget."""
        return 0.0 if self._queued_load is not None else self._exit_by

    def _send_owed_stop(self, port: ReceiverPort) -> None:
        """On the load worker, after a withdrawn LOAD settled."""
        try:
            port.stop_cutoff = self._stop_cutoff
            port.stop_unconfirmed = self._report_unconfirmed_stop
            # A user's Stop also closes our video the TV was still buffering (#9699).
            ok = port.stop() or getattr(port, "stop_buffering_youtube", lambda: False)()
        except Exception:  # noqa: BLE001 - report an unconfirmed Stop instead of losing the worker
            error_log.log("Stop after a withdrawn load failed", exc_info=True)
            ok = False
        with self._lock:
            if not ok and self._on_tv and self._queued_load is None:  # a refused STOP is not proof that playback ended
                self._report_unconfirmed_stop()
            self._on_tv = False

    def _report_unconfirmed_stop(self) -> None:
        """Lock-free: the port's late watch calls this from its own thread."""
        self.last_error = "The TV or speaker did not confirm Stop. Check the TV."

    def step(self, delta: int) -> dict:
        """Play the queue neighbour ``delta`` places from the current item (next/previous)."""
        command = "next" if delta > 0 else "previous"
        with self._lock:
            if self._closing:
                return _refuse("closing", command)
            port = self._port
            if port is None:
                return _refuse("no_receiver_owner", command)
            snap = self.room.snapshot()
            state = snap["playback"]
            if state["owner"] != OWNER_ID or state["status"] == "idle":
                return _refuse("not_playing", command)
            if delta > 0 and self.just_advanced():
                return {"accepted": True, "command": command}  # it has moved on already
            items = [entry["item"] for entry in snap["queue"]["items"]]
            index = items.index(state["item"]) + delta if state["item"] in items else -1
            if delta > 0 and state["item"] not in items:  # removed while playing (#5990)
                following = self.room.successors.after(state["item"], items)
                index = items.index(following) if following else -1
            if not 0 <= index < len(items):
                return _refuse("no_such_item", command)
            wait_loaded = getattr(port, "wait_loaded", None)
            buffering = getattr(port, "youtube_buffering", None)
            if ((not self._load_idle.is_set() or (wait_loaded is not None and not wait_loaded(0)))
                    and not (buffering is not None and buffering())):  # a long wait never traps Next
                return _refuse("loading", command)
            # Same async LOAD, ownership and failure/recovery path as play.
            return {**self._play(port, items[index]), "command": command}

    def _send(self, kind: str, **fields) -> dict:
        if kind == "stop":
            self._ab_clear()
        return self.room.command({"kind": kind, "key": secrets.token_hex(8),
                                  "owner": OWNER_ID, **fields})

    def _queue_add(self, media: str) -> dict:
        result = self.room.command({"kind": "add", "key": secrets.token_hex(8), "item": media})
        return ({"accepted": True, "command": "queue.add"} if result["ok"]
                else _refuse(result["reason"] or "rejected", "queue.add"))

    def bound_port(self) -> ReceiverPort | None:
        return self._port

    def youtube_captions(self) -> bool | None:
        """Captions state of our playing YouTube video; None when there is none."""
        read = getattr(self._port, "youtube_captions", None)
        return read() if read is not None and self.own_playback() else None

    def subtitle_view(self, media: str) -> dict | None:
        """The loaded film's subtitle choices; None when there are none to offer."""
        read = getattr(self._port, "subtitle_view", None)
        return read(media) if read is not None and self.own_playback() else None

    def subtitle_summary(self, media: str) -> dict | None:
        """Whether the loaded film has subtitles; None when that is not known."""
        read = getattr(self._port, "subtitle_summary", None)
        return read(media) if read is not None and self.own_playback() else None

    def offer_generated_subtitles(self, media: str, path) -> bool:
        """Offer a generated subtitle file to the loaded film; False when it cannot take one."""
        offer = getattr(self._port, "offer_generated", None)
        return bool(offer is not None and self.own_playback() and offer(media, path))

    def offer_opened_subtitles(self, media: str, path, name: str) -> bool:
        """Offer a file opened from the room page to the loaded film; False when it cannot take one."""
        offer = getattr(self._port, "offer_opened", None)
        return bool(offer is not None and self.own_playback() and offer(media, path, name))

    cast_session = 0  # one per cast: kept by restarts of it, ended by a Stop or another cast

    def _new_cast_session(self) -> None:
        self.cast_session += 1
        forget = getattr(self._port, "forget_generated", None)
        if forget is not None:
            forget()

    def own_playback(self) -> bool:
        """The core holds the receiver: our media plays, pauses or is still loading."""
        state = self.room.snapshot()["playback"]
        return (state["owner"] == OWNER_ID and state["status"] != "idle") or self.loading()

    def _receiver_command(self, port: ReceiverPort, command: str, args: dict) -> dict:
        state = self.room.snapshot()["playback"]
        mine = state["owner"] == OWNER_ID
        if command == "play":
            self._ab_clear()  # a new cast, even of the same file, starts unmarked
            return self._play(port, args["media"], start=args.get("start", 0.0))
        if command in ("volume", "mute"):
            return self._audio_command(port, command, args)
        if command == "ab_repeat":
            return self._ab_command(port, args["op"])
        if command == "captions":
            send = getattr(port, "set_youtube_captions", None)
            outcome = (send(args["on"]) if mine and state["status"] != "idle" and send is not None
                       else None)
            if outcome in ("sent", "unconfirmed"):
                return {"accepted": True, "command": command, "captions": args["on"],
                        "confirmed": outcome == "sent"}
            return _refuse("captions_busy" if outcome == "busy" else "captions_unavailable", command)
        if command == "subtitles":
            choose = getattr(port, "choose_subtitle", None)
            position = getattr(port, "position", lambda: None)()
            if position is not None:  # the last report may be as old as the LOAD
                position = self._playhead(port, state["item"])
            # Never restart at 0: without a confirmed position nothing is changed.
            if (not mine or state["status"] == "idle" or choose is None or position is None
                    or not (chosen := choose(state["item"], **args))):
                return _refuse("subtitles_unavailable", command)
            if chosen == "kept":  # dlna_subtitles.KEPT: the film goes on, at least until another is prepared
                return {"accepted": True, "command": command, "kept": True}
            self._keep_paused(port, state)
            return {**self._restart_play(port, state["item"], position), "command": command}
        # Our finished item leaves the room core-owned but idle: that is not our playback.
        if (not (mine and state["status"] != "idle") and command in ("pause", "resume", "stop", "seek")
                and self.external.active(getattr(port, "name", "") or "")):
            return self._external_command(port, command, args)
        # A bound receiver can be idle after FINISHED. A delayed seek must
        # not restart the old item or send a transport command to that receiver.
        if not mine or state["status"] == "idle":
            return _refuse("not_playing", command)
        if command == "seek":
            if args["position"] < 0:
                return _refuse("bad_arguments", command)
            reload_at_seek = getattr(port, "reload_at_seek", None)
            if reload_at_seek is not None and reload_at_seek(args["position"]):
                self._keep_paused(port, state)
                return {**self._restart_play(port, state["item"], args["position"]), "command": command}
            ok = port.seek(args["position"])
            return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)
        if command == "pause" and state["status"] == "paused":
            return {"accepted": True, "command": command}
        if command == "resume" and state["status"] == "playing":
            return {"accepted": True, "command": command}
        if command == "resume" and self._audio_stale(port, state["item"]):  # edited while paused
            position = getattr(port, "position", lambda: None)()
            if position is not None:
                return {**self._restart_play(port, state["item"], position), "command": command}
        if command == "stop":
            self._stop_asked = self._load_generation
            self._ab_clear()  # even a refused Stop must not be followed by a loop
            self._clear_takeover_locked()  # acknowledged or not, nothing returns after Stop
            # A refused STOP is not proof that playback ended. Preserve the
            # armed generation and its evidence until acknowledgement.
            ok = port.stop()
            if ok:
                self._disarm()
                self._load_dispatched = self._on_tv = False
                self._load_generation += 1
                self._new_cast_session()
                _record("cast_stop")
                self._send("stop")
                self._send("release")
        elif command == "pause":
            ok = port.pause()
            if ok:
                self._send("pause")
        elif command == "resume":
            ok = port.resume()
            if ok:
                self._send("play", item=state["item"] or "")
        else:
            return _refuse("unknown_command", command)
        return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)

    _stay_paused = False  # set for the next _play only
    _paused_load: int | None = None  # generation of a restart that must land paused

    def _keep_paused(self, port, state: dict) -> None:
        """A seek or subtitle restart of a paused film stays paused, TV-remote pauses included."""
        read = getattr(port, "playback_display", None)
        display = read(state["item"]) if read is not None else None
        self._stay_paused = state["status"] == "paused" or (display is not None and display[2] == "PAUSED")

    def _pause_restarted(self, port: ReceiverPort, generation: int) -> None:
        """The receiver autoplays every LOAD: pause the one that restarted a paused film."""
        if generation == self._paused_load:
            self._paused_load = None
            if port.pause():
                self._send("pause")

    def _unbound_external_port(self):
        receiver = self.external.receiver()
        if receiver is None or self.external_port is None:
            return None
        return self.external_port(receiver)

    def _external_command(self, port: ReceiverPort, command: str, args: dict) -> dict:
        """Transport for another app's media (#3920): straight to the receiver. No room
        claim, release, activity record or LOAD generation: that playback is not ours."""
        control = getattr(port, "control_external", None)
        if control is None:
            return _refuse("not_playing", command)
        if command == "volume":
            ok = control("volume", args.get("level"))
        elif command == "mute":
            muted = args.get("muted")
            if muted is None:
                muted = self.external.muted()
                if muted is None:
                    return _refuse("mute_state_unknown", command)
                muted = not muted
            ok = control("mute", bool(muted))
        elif command == "seek":
            position = args.get("position")
            if isinstance(position, bool) or not isinstance(position, (int, float)) or not 0 <= position < 1e12:
                return _refuse("bad_arguments", command)
            snapshot = self.external.snapshot() or {}
            if not snapshot.get("can_seek"):
                return _refuse("not_seekable", command)
            ok = control("seek", float(position))
        else:
            ok = control(command)
        if ok:
            if self.external_poke is not None:
                self.external_poke()
        return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)

    def _audio_command(self, port: ReceiverPort, command: str, args: dict) -> dict:
        """volume / mute: refused with ``no_volume_control`` when the receiver offers none,
        accepted only when the receiver acknowledged it. ``mute`` without ``muted`` toggles
        from a fresh receiver read, never from a guess."""
        has_control = getattr(port, "has_volume_control", None)
        if has_control is not None and not has_control():
            return _refuse("no_volume_control", command)
        if command == "volume":
            ok = port.set_volume(args["level"])
        else:
            set_muted = getattr(port, "set_muted", None)
            if set_muted is None:
                return _refuse("no_volume_control", command)
            muted = args.get("muted")
            if muted is None:
                refresh = getattr(port, "refresh_audio", None)
                current = (refresh() if refresh is not None else {}).get("muted")
                if type(current) is not bool:
                    return _refuse("mute_state_unknown", command)
                muted = not current
            ok = set_muted(bool(muted))
        return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)

    def _play(self, port: ReceiverPort, media: str, start: float = 0.0, *,
              expected_revision: int | None = None, recovery_guard: dict | None = None,
              cast=None) -> dict:
        stay_paused, self._stay_paused = self._stay_paused, False
        if self._closing:
            return _refuse("closing", "play")
        if cast is None:
            self._ab_on_play(port, media)
        else:
            self._ab_clear()  # someone's new cast, not a restart of the looped one
        _record("cast_start")
        if expected_revision is None:
            if self.room.snapshot()["playback"]["owner"] == OWNER_ID:
                self._send("release")  # explicit switch: we already own the receiver
            claim = self._send("claim", receiver=getattr(port, "name", ""))
        else:
            # Recovery is conditional, unlike an explicit new cast. Compare and
            # claim atomically in RoomService; never release another owner first.
            claim = self._send("claim", receiver=getattr(port, "name", ""),
                               base_revision=expected_revision)
        if not claim["ok"]:
            _record("cast_failed")
            return _refuse(claim["reason"] or "receiver_busy", "play")
        self.last_error = ""
        self._drop_held_audio_locked(keep_item=media)  # a restream keeps them
        if not self._restarting:
            self._new_cast_session()
        self._load_generation += 1
        self._paused_load = self._load_generation if stay_paused else None
        self._load_origin = ((self._load_generation, media, float(start))
                             if type(start) in (int, float) and 0 <= start < 1e12 else None)
        self._track_locked(media, cast)
        if self._spawn is not None:
            self._disarm()
            # Supersede old preparation promptly, but let the single worker
            # settle/clean it up before the replacement reaches the receiver.
            self._cancel_preparing_load(port)
            self.recovery.clear()
            self._pending_status = None
            self._send("play", item=media)
            self._queued_load = (port, media, self._load_generation, start, recovery_guard)
            if self._load_idle.is_set():
                self._load_idle.clear()
                if self._spawn(self._drain_loads) is False:
                    self._queued_load = None
                    self._load_idle.set()
                    self._send("release")
                    _record("cast_failed")
                    return _refuse("closing", "play")
            return {"accepted": True, "command": "play"}
        self._arm(media, port)
        self._start_status(port)
        self._load_dispatched = True
        if _load(port, media, start, self.settings, recovery_guard, self.films_elsewhere):
            self._on_tv = True
            self._send("play", item=media)
            self._pause_restarted(port, self._load_generation)
            self._confirmed_locked(port)
            return {"accepted": True, "command": "play"}
        self._send("release")  # never leave ownership held for media that did not start
        _record("cast_failed")
        message = _refused_message(media, port, recovery_guard)
        if (self._outcome_locked(port, "failed", message, start, retry=recovery_guard is None)
                or self._skip_failed_locked(port, media)):
            return _refuse("receiver_rejected", "play")
        self.last_error = message
        if recovery_guard is None:  # a failed guarded recovery is never re-offered (#8142)
            self._offer_recovery(port, media, start)
        return _refuse("receiver_rejected", "play")

    def _drain_loads(self) -> None:
        """One worker per owner, one replaceable pending intent; no concurrent LOADs."""
        while True:
            audio = None
            with self._lock:
                owed, self._owed_stop = self._owed_stop, None  # before any newer LOAD
                if owed is None:
                    request, self._queued_load = self._queued_load, None
                    if request is None:
                        audio = self._take_held_audio_locked()
                        if audio is None:
                            event, self._pending_status = self._pending_status, None
                            self._withdrawn = False
                            self._load_idle.set()
                            break
            if owed is not None:
                self._send_owed_stop(owed)
            elif audio is not None:
                self._apply_held_audio(*audio)
            else:
                self._finish_load(*request)
        if event is not None:
            self._apply_status(*event)
        elif self.on_change is not None and not self._closing:
            self.on_change()  # publish media capabilities only after LOAD settles

    def _finish_load(self, port: ReceiverPort, media: str, generation: int, start: float,
                     guard: dict | None = None) -> None:
        # Connect outside the scheduler; newer requests can supersede this
        # preparation before the actual LOAD is dispatched.
        try:
            with self._lock:
                if port is not self._port or generation != self._load_generation:
                    return
            self._start_status(port)
            with self._lock:
                if port is not self._port or generation != self._load_generation:
                    return
                self._arm(media, port)
                getattr(port, "begin_load", lambda: None)()
                self._load_dispatched = True
            ok = _load(port, media, start, self.settings, guard, self.films_elsewhere)
        except Exception:  # noqa: BLE001 - report a refused LOAD instead of losing the worker
            ok = False
        with self._lock:
            if ok:
                self._on_tv = True  # even when withdrawn: it landed
            if port is not self._port or generation != self._load_generation:
                return
            if not ok:
                _record("cast_failed")
                self._drop_held_audio_locked()
            state = self.room.snapshot()["playback"]
            if ok:
                if state["owner"] == OWNER_ID and state["item"] == media:
                    self._pause_restarted(port, generation)
                self._confirmed_locked(port)
            if ok or state["owner"] != OWNER_ID or state["item"] != media:
                return
            message = _refused_message(media, port, guard)
            back = self._returning  # a refused automatic return: the other caster keeps the card
            # Else a waiting or remembered cast has the TV now.
            if not (self._outcome_locked(port, "failed", message, start, retry=guard is None)
                    or self._skip_failed_locked(port, media)):
                self._disarm()
                self._pending_status = None
                self.last_error = self._notice if back else message
                self._send("release")
                if guard is None and not back:  # a failed guarded recovery is never re-offered (#8142)
                    self._offer_recovery(port, media, start)
        if self.on_load_failed is not None and not self._closing:
            try:
                self.on_load_failed(media)
            except Exception:  # noqa: BLE001 - a listener must never cost the load worker
                error_log.log("Refused-load listener failed", exc_info=True)
