"""The room page's subtitle controls for a film on the headless cast (#8526)."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import media_tools
import paths
import portal_server_films
from portal_errors import PortalRequestError
import subtitle_delay
import task_runtime
import track_choices

if TYPE_CHECKING:
    import subtitle_engine
    import transcript_queue

SUBTITLE_OPERATIONS = frozenset({"subtitle_track", "subtitle_delay"})
RESTARTING = "The picture restarts at this point with the new subtitle setting."
PREPARING = "The film is being prepared with these subtitles. It goes on meanwhile."
UNAVAILABLE = "Subtitles cannot be changed on this stream right now."


class HeadlessSubtitlesMixin:
    """Picker status and the commands that restart the cast with another choice."""

    _speech: subtitle_engine.SpeechEngine | None = None
    _auto_tried: tuple[str, int] | None = None  # the last cast offered an automatic transcript

    @property
    def speech(self) -> subtitle_engine.SpeechEngine:
        """The optional local speech engine; constructing it loads and installs nothing."""
        if self._speech is None:
            import subtitle_engine  # first use: not at daemon import (import budget)
            self._speech = subtitle_engine.SpeechEngine(wanted=self._larger_model)
        return self._speech

    _transcripts: transcript_queue.Reader | None = None

    @property
    def transcripts(self) -> transcript_queue.Reader:
        """Transcripts of films in the queue; made on first use, it installs and starts nothing."""
        if self._transcripts is None:
            import transcript_kept  # first use: not at daemon import (import budget)
            import subtitle_engine
            import transcript_queue
            self._transcripts = transcript_queue.Reader(self._before_transcripts, self.speech_ffmpeg,
                                                          installer=self.speech, engine=subtitle_engine.SpeechEngine(keep=True, wanted=self._larger_model), waiting=self._transcripts_waiting, unasked=self._transcribe_unasked,
                                                          kept=transcript_kept.Kept(self._keep_transcripts, self._upload_folder))
        return self._transcripts

    _transcripts_waiting: Path | None = None  # set while this room saves its queue

    def _keep_transcripts(self) -> bool:
        import settings
        return settings.TranscriptSettings.from_config(self.cfg).keep

    def _transcribe_unasked(self) -> bool:
        import settings
        return settings.TranscriptSettings.from_config(self.cfg).unasked

    def _larger_model(self) -> str:
        """The larger speech model the host chose, or ""; whether it is here is not asked."""
        import settings
        import speech_models
        name = settings.TranscriptSettings.from_config(self.cfg).model
        return name if name in speech_models.LARGER else ""

    def _upload_folder(self) -> Path | None:
        return getattr(getattr(getattr(self._portal, "server", None), "uploads", None), "root", None)

    def restore_transcripts(self, beside: Path) -> None:
        """Once the saved queue ``beside`` is back: go on with what was being read, and tidy what is kept."""
        self._transcripts_waiting = waiting = beside.with_name("room-transcripts.json")  # transcript_waiting.NAME
        if self.transcripts_wanted() or waiting.exists() or (paths.data_dir() / "transcripts").exists():
            films, reader = self.held_items(), self.transcripts
            runtime = task_runtime.shared()  # it looks into each film
            runtime.spawn_daemon("transcript-restore", runtime.scope(), lambda _scope: reader.restore(films),
                                 thread_name="sc-transcript-restore")

    def transcripts_wanted(self) -> bool:
        """Whether the reader is needed before anybody asks for a transcript."""
        return self._keep_transcripts() or self._transcribe_unasked()

    def _before_transcripts(self) -> str:
        """What a queued film's transcript has to wait for. Asked off the owner thread; changes nothing."""
        import transcript_queue
        if self.owner.loading():
            return transcript_queue.CASTING
        return transcript_queue.LIVE if self._speech is not None and self._speech.reading else ""

    def speech_ffmpeg(self) -> str:
        return str(media_tools.resolve_media_tool("ffmpeg"))

    _subtitle_shown: tuple[str, dict] | None = None  # item, last published picker

    def _subtitle_choices(self, item: str | None) -> tuple[dict, list[dict]] | None:
        """The port's cached view and its opaque picker rows, bound to this LOAD."""
        view = self.owner.subtitle_view(item) if item else None
        if view is None:
            return None
        rows = [{"kind": "subtitle", "index": row["index"], "language": row["label"],
                 "codec": row.get("codec", ""), "forced": row.get("forced", False),
                 "reason": row.get("reason", "")}
                for row in view["rows"]]
        return view, rows

    _subtitle_facts: tuple[str, dict] | None = None  # item, last published summary

    def _subtitle_info(self, item: str | None) -> dict:
        """The Live card's subtitle facts; a restart of the same film keeps the last ones."""
        read = getattr(self.owner, "subtitle_summary", None)
        info = read(item) if item and read is not None else None
        if info is None and item:
            info = portal_server_films.cast_subtitles(self, item)
        kept = self._subtitle_facts
        if info is None and kept is not None and kept[0] == item and self.owner.loading():
            info = kept[1]
        self._subtitle_facts = (item, info) if item and info is not None else None
        return {} if info is None else {"subtitle_info": info}

    def _subtitle_status(self, item: str | None) -> dict:
        return {**self._subtitle_info(item), **self._subtitle_picker(item)}

    def _subtitle_picker(self, item: str | None) -> dict:
        locked = {"can_select_subtitle_track": False, "can_delay_subtitles": False,
                  "can_toggle_subtitles": False}
        shown = self._subtitle_shown
        loading = self.owner.loading()
        if loading and shown is not None and shown[0] == item:
            # A restart of the same film: the picker stays, locked until it settles.
            return {**shown[1], **locked}
        choices = self._subtitle_choices(item)
        if choices is None:
            self._subtitle_shown = None
            return {}
        view, rows = choices
        generation = getattr(self.owner, "_load_generation", 0)
        selected = track_choices.track_id(item, generation, "subtitle", view["selected"])
        published = track_choices.describe(item, generation, rows,
                                           selected={"subtitle": selected})["subtitle"]
        from cast_receiver_subtitles import GENERATED, OFF  # first use: it loads the whole streamer
        showing = view["selected"] != OFF
        status = {"subtitle_tracks": published, "selected_subtitle_track": selected,
                  "subtitle_explicit_off": True, "can_select_subtitle_track": True,
                  "can_delay_subtitles": showing and view["selected"] != GENERATED, "can_toggle_subtitles": len(rows) > 1}
        if not view.get("changes_live", True):
            status.update(can_delay_subtitles=False, can_toggle_subtitles=False)
        if view.get("note"):
            status["subtitle_note"] = view["note"]
        self._subtitle_shown = (item, status)
        return {**status, **locked} if loading else status

    def _subtitle_command(self, operation: str, payload: dict) -> str:
        item = self.owner.room.snapshot()["playback"]["item"]
        choices = self._subtitle_choices(item)
        if choices is None:
            raise PortalRequestError(409, UNAVAILABLE)
        view, rows = choices
        args: dict = {"toggle": True}
        delay = None
        if operation == "subtitle_track":
            generation = getattr(self.owner, "_load_generation", 0)
            index, reason = track_choices.resolve(item, generation, rows, "subtitle",
                                                  payload.get("track_id"), True)
            if index is None and payload.get("track_id") == "off":
                from cast_receiver_subtitles import OFF
                if view["selected"] == OFF:
                    return "Subtitles are already off."
                index = OFF
            if index is None or index == -1:
                raise PortalRequestError(409, reason or "Choose a subtitle track from the list.")
            args = {"index": index}
        elif operation == "subtitle_delay":
            direction = payload.get("value")
            if type(direction) is not int or abs(direction) > subtitle_delay.MOST_STEPS:
                raise PortalRequestError(400, "Subtitle timing requires earlier, later or reset")
            delay = 0 if direction == 0 else subtitle_delay.step(view["delay_ms"], direction)
            if delay == view["delay_ms"]:
                return f"Subtitle delay is already {subtitle_delay.label(delay)}."
            args = {"delay_ms": delay}
        from cast_receiver_subtitles import HIDDEN, SIDECAR
        shown = self._subtitle_shown
        reply = self.owner.handle("subtitles", args, load_wait=2.5)
        if reply.get("accepted") and "index" in args and shown is not None:
            # While it restarts, the locked picker shows the new choice, not the old one.
            chosen = next(at for at, row in enumerate(rows) if row["index"] == args["index"])
            shown[1]["selected_subtitle_track"] = shown[1]["subtitle_tracks"][chosen]["id"]
            self._subtitle_shown = shown
        self._publish_portal_status()
        if reply.get("accepted") and "index" in args:
            # Only a track inside the film can be told apart for good; anything else goes back to the room's setting.
            import recency_map  # first use: keep it off the start-up import path
            inside = args["index"] < min(SIDECAR, HIDDEN)
            recency_map.remember(self.cfg, "subtitle_track_by_file", item, args["index"] if inside else -1)
            self._save(self.cfg)
        if reply.get("kept"):
            return "The film goes on as it is." if args["index"] == view["rows"][0]["index"] else PREPARING
        if not reply.get("accepted"):
            raise PortalRequestError(409, "The TV or speaker is still starting this. Try again in a moment."
                                     if reply.get("reason") == "loading" else UNAVAILABLE)
        if delay is not None:
            subtitle_delay.put(self.cfg, item, delay)
            self._save(self.cfg)
            return f"Subtitle delay {subtitle_delay.label(delay)}. {RESTARTING}"
        return RESTARTING
