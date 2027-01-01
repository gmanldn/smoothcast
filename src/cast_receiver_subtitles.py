"""Subtitles for the headless cast port (#8526).

The headless LOAD helper sends no receiver-side text track, so every subtitle is
burned into the picture and a change restarts the stream at the current position.
Sidecar files follow the ``subs`` setting on the first LOAD; embedded tracks are
chosen on the room page (or by ``subs: embedded``), because burning one in costs
a software encode nobody asked for.
"""
from __future__ import annotations

import pathlib
from collections.abc import Callable

from cast_closed_captions import HiddenCaptions
from cast_subtitle_beside import file_label, find_sidecar, other_files, stageable
import closed_captions
import error_log
from settings import SubtitleSettings, TrackSettings
import streamer
import subtitle_delay
import subtitle_encoding
import subtitle_style

SIDECAR = 4096  # picker index of the sidecar file; embedded tracks keep their own index
OFF = 8191      # picker index of "Subtitles off"
GENERATED = 8190  # picker index of speech-recognised captions, offered only on request (#8530)
HIDDEN = 7000         # and up: closed captions inside the picture, by service
KEPT = "kept"         # the film goes on as it is, for now or for good
PICTURE_FILE = "a file of subtitle pictures can be shown in the browser, not on this TV"
UNREADABLE = "SmoothCast cannot read this kind of captions"
TAKING_OUT = "Getting the captions out of the film. {} It goes on without them until then."
NOT_TAKEN_OUT = "The captions could not be taken out of this film. It goes on without them."
GENERATED_LABEL = "Generated (may be wrong)"  # the picker keeps 24 characters
FAILED_LABEL = "Off: could not burn in"  # the OFF row after a cast lost its captions
# A full or unreadable disk also surfaces as a staging or encoder error.
_DISK_FAULTS = ("no space left", "disk quota", "read-only file system", "permission denied",
                "input/output error")


def captions_suspected(exc: BaseException) -> bool:
    """Whether a failed encoder start can be the captions' doing. A server, port or disk
    fault cannot; an encoder stall can, and only a caption-free attempt tells."""
    if any(fault in str(exc).lower() for fault in _DISK_FAULTS):
        return False
    code = str(getattr(exc, "code", "") or "")
    return (code.startswith("subtitle.") or code == "ffmpeg.encoder_stalled"
            or isinstance(exc.__cause__, subtitle_encoding.SubtitleEncodingError))


def _wait_words(seconds: float) -> str:
    if not seconds:
        return "This can take several minutes."
    minutes = round(seconds / 60)
    return "This takes less than a minute." if minutes < 1 else f"This takes about {minutes} minute{'s' if minutes > 1 else ''}."


class CastReceiverSubtitlesMixin:
    """``self._subtitle_choice`` is what the room asked for; ``self._subtitle_loaded``
    is what the latest encoder was actually given."""

    ONLY_WHEN_ASKED = False  # a receiver where captions cost the viewer a long wait starts without them
    _subtitle_choice: tuple[str, int | None, int | None] = ("", None, None)  # media, index, delay
    _subtitle_loaded: dict | None = None
    _generated: tuple[str, pathlib.Path] | None = None  # media, file written from the transcript
    on_subtitles_ready: Callable[[str, int], None] | None = None  # what took time is there: start the film with it
    _hidden: HiddenCaptions | None = None
    captions_failed = False  # this cast lost its generated captions to a failed LOAD
    _captions_blamed = ""  # media whose captions stay off because they would not burn in

    def offer_generated(self, media: str, path: pathlib.Path | None) -> bool:
        """Add a generated subtitle file to a film that can burn one in. Selects nothing.
        Without a path, only says whether this film can."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media:
            return False
        if path is None:
            return True
        if not stageable(path):
            return False
        self._generated, self.captions_failed = (media, path), False
        loaded["generated"] = path
        return True

    def forget_generated(self) -> None:
        """A new cast session: an earlier viewer's captions are never burned into it."""
        self._generated, self.captions_failed = None, False
        media, index, delay = self._subtitle_choice
        if index == GENERATED:
            self._subtitle_choice = (media, None, delay)

    def _generated_for(self, media: str) -> pathlib.Path | None:
        offered = self._generated
        if offered is None or offered[0] != media or not offered[1].is_file():
            return None
        return offered[1]

    def _subtitle_args(self, media: str, info, cfg: dict) -> dict:
        """``start_transcode`` keywords for this LOAD; remembers what was applied."""
        self._subtitle_loaded = None
        plain: dict = {"subs_file": None, "burn_subs": False}
        if (getattr(info, "is_audio_only", False) is not False
                or getattr(info, "browser_source", None) is not None
                or not isinstance(getattr(info, "path", None), pathlib.Path)):
            return plain
        try:
            key, index, delay = self._subtitle_choice
            if key != media:
                index, delay = None, None
            if delay is None:
                delay = subtitle_delay.get(cfg, media)
            mode = SubtitleSettings.from_config(cfg).mode
            sidecar = find_sidecar(info.path, cfg)
            hidden = self._hidden_in(info)
            files = other_files(info.path, sidecar)
            every = list(getattr(info, "subtitle_tracks", ()))
            tracks = [t for t in every if t.is_supported]
            if index is None and not self.ONLY_WHEN_ASKED:  # no request from the room: the saved subtitle setting
                before = TrackSettings.from_config(cfg).subtitle_by_file.get(media)  # picked in the room the last time
                if before in [t.index for t in tracks]:
                    index = before
                elif mode in ("auto", "pick") and sidecar is not None:
                    index = SIDECAR
                elif mode == "embedded":
                    track = streamer.preferred_embedded_subtitle(info)
                    index = None if track is None else track.index
            generated = self._generated_for(media)
            if generated is not None and not stageable(generated):
                generated = None
            if (index == SIDECAR and sidecar is None) or (index == GENERATED and generated is None):
                index = None
            elif index is not None and HIDDEN <= index < HIDDEN + 5:
                index = index if hidden is not None and hidden.file(index - HIDDEN) else None
            elif index not in (None, SIDECAR, GENERATED, OFF) and index not in files and index not in [t.index for t in tracks]:
                index = None
            selected = OFF if index is None else index
            self._subtitle_loaded = {"media": media, "selected": selected, "delay": delay,
                                     "sidecar": sidecar, "tracks": tracks,
                                     "generated": generated, "files": files, "hidden": hidden,
                                     "unsupported": len(every) - len(tracks)}
            if selected == OFF:
                return plain
            # Recognised captions are already in film time: the film's delay stays for its own tracks.
            args = {**plain, "burn_subs": True, "subtitle_delay_ms": 0 if selected == GENERATED else delay,
                    "subtitle_preset": subtitle_style.from_config(cfg)}
            if selected == SIDECAR:
                args["subs_file"] = sidecar
            elif selected == GENERATED:
                args["subs_file"] = generated
            elif hidden is not None and HIDDEN <= selected < HIDDEN + 5:
                args["subs_file"] = hidden.file(selected - HIDDEN)
            elif selected in files:
                args["subs_file"] = files[selected]
            else:
                args["embedded_subtitle_index"] = selected
            return args
        except Exception:  # noqa: BLE001 - captions must never stop the film from casting
            error_log.log("Headless subtitle selection failed", exc_info=True, code="cast.backend_failure")
            return plain

    def _hidden_in(self, info) -> HiddenCaptions | None:
        """The captions in the picture of this film, looked for once while it plays."""
        if self.ONLY_WHEN_ASKED:
            return None  # they would be a file, see dlna_subtitles.NO_FILES
        if self._hidden is None or self._hidden.film != info.path:
            self.close_subtitles()
            self._hidden = HiddenCaptions(info.path, str(getattr(info, "vcodec", "") or ""), float(getattr(info, "duration", 0) or 0),
                                          getattr(self, "position", lambda: None))
        return self._hidden

    def close_subtitles(self) -> None:
        hidden, self._hidden = self._hidden, None
        if hidden is not None:
            hidden.close()

    def _drop_failed_subtitles(self, media: str, cancel) -> bool:
        """The encoder refused a LOAD that had captions: turn them off. True when the
        caller should try once more without them, so the film is not ended by captions."""
        loaded = self._subtitle_loaded
        if (cancel is not None and cancel.is_set()) or not loaded or loaded["selected"] == OFF:
            return False
        self.captions_failed = loaded["selected"] == GENERATED
        self._subtitle_choice = (media, OFF, loaded["delay"])
        self._subtitle_loaded = None
        return True

    def _load_without_captions(self, media: str, cancel, reload) -> bool:
        """Try ``reload`` with captions off. Only its success blames them; otherwise the
        room's choice is put back."""
        choice = self._subtitle_choice
        if not self._drop_failed_subtitles(media, cancel):
            return False
        dropped, generated, self.captions_failed = self._subtitle_choice, self.captions_failed, False
        accepted = reload()
        if accepted:
            self.captions_failed, self._captions_blamed = generated, media
        elif self._subtitle_choice == dropped:
            self._subtitle_choice = choice
        return accepted

    def takes_subtitles(self, media: str) -> bool:
        """Whether *media* is the film on the receiver, ready for a change."""
        return self.preview_media(media) is not None

    def subtitle_view(self, media: str) -> dict | None:
        """Cached picker facts for the loaded film; None when it cannot take subtitles. No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or not self.takes_subtitles(media):
            return None
        blamed = self._captions_blamed == media and loaded["selected"] == OFF
        rows = [{"index": OFF, "label": FAILED_LABEL if blamed else "Subtitles off"}]
        if loaded["sidecar"] is not None:
            rows.append({"index": SIDECAR, "label": file_label(media, loaded["sidecar"])})
        rows += [{"index": index, "label": file_label(media, path),
                  **({} if path.suffix.lower() in streamer.SUBTITLE_EXTS else {"reason": PICTURE_FILE})}
                 for index, path in loaded.get("files", {}).items()]
        rows += [{"index": t.index, "label": t.label, "codec": t.codec, "forced": t.forced}
                 for t in loaded["tracks"][:32]]
        hidden = loaded.get("hidden")
        for service in hidden.services if hidden is not None else ():
            rows.append({"index": HIDDEN + service, "label": closed_captions.SERVICES.get(service, "Digital closed captions"),
                         **({} if service else {"reason": UNREADABLE})})
        if loaded.get("generated") is not None:
            rows.append({"index": GENERATED, "label": GENERATED_LABEL})
        if len(rows) == 1:
            return None
        view = {"rows": rows, "selected": loaded["selected"], "delay_ms": loaded["delay"]}
        if hidden is not None and hidden.wanted:
            view.update(selected=HIDDEN + hidden.wanted, note=TAKING_OUT.format(_wait_words(hidden.wait)))
        elif hidden is not None and hidden.failed:
            view["note"] = NOT_TAKEN_OUT
        return view

    def subtitle_summary(self, media: str) -> dict | None:
        """What the loaded film has, for the Live card. None means unknown, never "none". No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self.preview_media(media) is None:
            return None
        found = [row for row in (self.subtitle_view(media) or {"rows": []})["rows"] if row["index"] != OFF]
        rows = [row for row in found if not row.get("reason")]
        unsupported = loaded["unsupported"] + len(found) - len(rows)
        hidden = loaded.get("hidden")
        if not rows and hidden is not None and hidden.looking:
            return None
        if not rows:
            return {"state": "none", "count": 0, "unsupported": unsupported}
        # What the picture has now: captions still on their way out of the film are not on yet.
        showing = next((row["label"] for row in rows if row["index"] == loaded["selected"]), "")
        return {"state": "on" if showing else "available", "count": len(rows),
                "unsupported": unsupported, "showing": showing,
                "failed": self._captions_blamed == media and not showing}

    def choose_subtitle(self, media: str, *, index: int | None = None,
                        delay_ms: int | None = None, toggle: bool = False) -> bool | str:
        """Remember the room's choice for the restart that applies it. False changes nothing."""
        view, loaded = self.subtitle_view(media), self._subtitle_loaded
        if view is None or loaded is None:
            return False
        current = view["selected"]
        available = [row["index"] for row in view["rows"] if row["index"] != OFF and not row.get("reason")]
        if toggle:
            index = OFF if current != OFF or not available else available[0]
        if delay_ms is not None and current in (OFF, GENERATED):
            return False
        index = current if index is None else index
        if index != OFF and index not in available:
            return False
        hidden = loaded.get("hidden")
        if hidden is not None:
            asked, hidden.wanted = hidden.wanted, 0
            if HIDDEN <= index < HIDDEN + 5 and hidden.file(index - HIDDEN) is None:
                ready = self.on_subtitles_ready
                hidden.take_out(index - HIDDEN, lambda: ready and ready(media, index))
                return KEPT
            if asked and index == loaded["selected"]:
                return KEPT
        file = loaded["sidecar"] if index == SIDECAR else loaded.get("files", {}).get(index)
        if file is not None and not stageable(file):
            return False
        if index == GENERATED and self._generated_for(media) is None:
            return False
        self._subtitle_choice = (media, index, view["delay_ms"] if delay_ms is None else delay_ms)
        self._captions_blamed = ""
        return True
