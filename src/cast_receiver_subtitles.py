"""Subtitles for the headless cast port (#8526).

The headless LOAD helper sends no receiver-side text track, so every subtitle is
burned into the picture and a change restarts the stream at the current position.
Sidecar files follow the ``subs`` setting on the first LOAD; embedded tracks are
chosen on the room page (or by ``subs: embedded``), because burning one in costs
a software encode nobody asked for.
"""
from __future__ import annotations

import pathlib
import tempfile

import error_log
from settings import SubtitleSettings
import streamer
import subtitle_delay
import subtitle_encoding
import subtitle_open
import subtitle_search
import subtitle_style

SIDECAR = 4096  # picker index of the sidecar file; embedded tracks keep their own index
OFF = 8191      # picker index of "Subtitles off"
GENERATED = 8190  # picker index of speech-recognised captions, offered only on request (#8530)
OPENED = subtitle_open.PICKER_INDEX  # picker index of a file opened from the room page (#8528)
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


def _stageable(path: pathlib.Path) -> bool:
    """Whether the encoder can read this file, proven before any stream is torn down."""
    with tempfile.TemporaryDirectory(prefix="sc-subs-") as folder:
        try:
            staged = pathlib.Path(folder) / f"check{path.suffix.lower()}"
            stage = subtitle_encoding.stage_srt if path.suffix.lower() == ".srt" else subtitle_encoding.stage_raw
            stage(path, staged)
        except (OSError, subtitle_encoding.SubtitleEncodingError):
            return False
    return True


def _find_sidecar(path: pathlib.Path, cfg: dict) -> pathlib.Path | None:
    subtitles = SubtitleSettings.from_config(cfg)
    preferred = subtitles.preferred_languages
    if subtitles.mode == "pick":
        picked = pathlib.Path(subtitles.path).expanduser()
        found = picked if picked.is_file() else None
    else:
        found = (streamer.find_subtitles(path, preferred) or subtitle_search.find_subtitle(
            path, subtitles.search_folders, preferred=preferred))
    if found is None or found.suffix.lower() not in streamer.SUBTITLE_EXTS:
        return None
    return found if _stageable(found) else None


class CastReceiverSubtitlesMixin:
    """``self._subtitle_choice`` is what the room asked for; ``self._subtitle_loaded``
    is what the latest encoder was actually given."""

    _subtitle_choice: tuple[str, int | None, int | None] = ("", None, None)  # media, index, delay
    _subtitle_loaded: dict | None = None
    _generated: tuple[str, pathlib.Path] | None = None  # media, file written from the transcript
    _opened: tuple[str, pathlib.Path, str] | None = None  # media, private copy, its name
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
        if not _stageable(path):
            return False
        self._generated, self.captions_failed = (media, path), False
        loaded["generated"] = path
        return True

    def offer_opened(self, media: str, path: pathlib.Path, name: str) -> bool:
        """Add a file opened from the room page to the loaded film. Selects nothing. The
        port owns the file from here; an earlier one is replaced."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or not _stageable(path):
            return False
        self._forget_opened()
        self._opened = loaded["opened"] = (media, path, name)
        return True

    def _forget_opened(self) -> None:
        opened, self._opened = self._opened, None
        if opened is not None:
            subtitle_open.remove(opened[1])  # the encoder reads its own staged copy

    def _opened_for(self, media: str) -> tuple[str, pathlib.Path, str] | None:
        opened = self._opened
        return opened if opened is not None and opened[0] == media and _stageable(opened[1]) else None

    def forget_generated(self) -> None:
        """A new cast session: an earlier viewer's captions are never burned into it."""
        self._generated, self.captions_failed = None, False
        self._forget_opened()
        media, index, delay = self._subtitle_choice
        if index in (GENERATED, OPENED):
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
            sidecar = _find_sidecar(info.path, cfg)
            every = list(getattr(info, "subtitle_tracks", ()))
            tracks = [t for t in every if t.is_supported]
            if index is None:  # no request from the room: the saved subtitle setting
                if mode in ("auto", "pick") and sidecar is not None:
                    index = SIDECAR
                elif mode == "embedded":
                    track = streamer.preferred_embedded_subtitle(info)
                    index = None if track is None else track.index
            generated = self._generated_for(media)
            if generated is not None and not _stageable(generated):
                generated = None
            opened = self._opened_for(media)
            if ((index == SIDECAR and sidecar is None) or (index == GENERATED and generated is None)
                    or (index == OPENED and opened is None)):
                index = None
            elif index not in (None, SIDECAR, GENERATED, OPENED, OFF) and index not in [t.index for t in tracks]:
                index = None
            selected = OFF if index is None else index
            self._subtitle_loaded = {"media": media, "selected": selected, "delay": delay,
                                     "sidecar": sidecar, "tracks": tracks,
                                     "generated": generated, "opened": opened,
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
            elif selected == OPENED:
                args["subs_file"] = opened[1]
            else:
                args["embedded_subtitle_index"] = selected
            return args
        except Exception:  # noqa: BLE001 - captions must never stop the film from casting
            error_log.log("Headless subtitle selection failed", exc_info=True, code="cast.backend_failure")
            return plain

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

    def subtitle_view(self, media: str) -> dict | None:
        """Cached picker facts for the loaded film; None when it cannot take subtitles. No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self.preview_media(media) is None:
            return None
        blamed = self._captions_blamed == media and loaded["selected"] == OFF
        rows = [{"index": OFF, "label": FAILED_LABEL if blamed else "Subtitles off"}]
        if loaded["sidecar"] is not None:
            rows.append({"index": SIDECAR, "label": f"File: {loaded['sidecar'].name}"})
        if loaded.get("opened") is not None:
            rows.append({"index": OPENED, "label": f"Opened: {loaded['opened'][2]}"})
        rows += [{"index": t.index, "label": t.label, "codec": t.codec, "forced": t.forced}
                 for t in loaded["tracks"][:32]]
        if loaded.get("generated") is not None:
            rows.append({"index": GENERATED, "label": GENERATED_LABEL})
        if len(rows) == 1:
            return None
        return {"rows": rows, "selected": loaded["selected"], "delay_ms": loaded["delay"]}

    def subtitle_summary(self, media: str) -> dict | None:
        """What the loaded film has, for the Live card. None means unknown, never "none". No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self.preview_media(media) is None:
            return None
        view = self.subtitle_view(media)
        if view is None:
            return {"state": "none", "count": 0, "unsupported": loaded["unsupported"]}
        rows = [row for row in view["rows"] if row["index"] != OFF]
        showing = next((row["label"] for row in rows if row["index"] == view["selected"]), "")
        return {"state": "on" if showing else "available", "count": len(rows),
                "unsupported": loaded["unsupported"], "showing": showing,
                "failed": self._captions_blamed == media and not showing}

    def choose_subtitle(self, media: str, *, index: int | None = None,
                        delay_ms: int | None = None, toggle: bool = False) -> bool:
        """Remember the room's choice for the restart that applies it. False changes nothing."""
        view = self.subtitle_view(media)
        if view is None:
            return False
        current = view["selected"]
        available = [row["index"] for row in view["rows"] if row["index"] != OFF]
        if toggle:
            index = OFF if current != OFF else available[0]
        if delay_ms is not None and current in (OFF, GENERATED):
            return False
        index = current if index is None else index
        if index != OFF and index not in available:
            return False
        loaded = self._subtitle_loaded
        if index == SIDECAR and not _stageable(loaded["sidecar"]):
            return False
        if index == GENERATED and self._generated_for(media) is None:
            return False
        if index == OPENED and self._opened_for(media) is None:
            return False
        self._subtitle_choice = (media, index, view["delay_ms"] if delay_ms is None else delay_ms)
        self._captions_blamed = ""
        return True
