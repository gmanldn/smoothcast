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
import subtitle_search
import subtitle_style

SIDECAR = 4096  # picker index of the sidecar file; embedded tracks keep their own index
OFF = 8191      # picker index of "Subtitles off"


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
            tracks = [t for t in getattr(info, "subtitle_tracks", ()) if t.is_supported]
            if index is None:  # no request from the room: the saved subtitle setting
                if mode in ("auto", "pick") and sidecar is not None:
                    index = SIDECAR
                elif mode == "embedded":
                    track = streamer.preferred_embedded_subtitle(info)
                    index = None if track is None else track.index
            if index == SIDECAR and sidecar is None:
                index = None
            elif index not in (None, SIDECAR, OFF) and index not in [t.index for t in tracks]:
                index = None
            selected = OFF if index is None else index
            self._subtitle_loaded = {"media": media, "selected": selected, "delay": delay,
                                     "sidecar": sidecar, "tracks": tracks}
            if selected == OFF:
                return plain
            args = {**plain, "burn_subs": True, "subtitle_delay_ms": delay,
                    "subtitle_preset": subtitle_style.from_config(cfg)}
            if selected == SIDECAR:
                args["subs_file"] = sidecar
            else:
                args["embedded_subtitle_index"] = selected
            return args
        except Exception:  # noqa: BLE001 - captions must never stop the film from casting
            error_log.log("Headless subtitle selection failed", exc_info=True, code="cast.backend_failure")
            return plain

    def _drop_failed_subtitles(self, media: str, cancel) -> None:
        """The encoder refused a LOAD that had captions: the next try casts without them."""
        loaded = self._subtitle_loaded
        if (cancel is None or not cancel.is_set()) and loaded and loaded["selected"] != OFF:
            self._subtitle_choice = (media, OFF, loaded["delay"])

    def subtitle_view(self, media: str) -> dict | None:
        """Cached picker facts for the loaded film; None when it cannot take subtitles. No I/O."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self.preview_media(media) is None:
            return None
        rows = [{"index": OFF, "label": "Subtitles off"}]
        if loaded["sidecar"] is not None:
            rows.append({"index": SIDECAR, "label": f"File: {loaded['sidecar'].name}"})
        rows += [{"index": t.index, "label": t.label, "codec": t.codec, "forced": t.forced}
                 for t in loaded["tracks"][:32]]
        if len(rows) == 1:
            return None
        return {"rows": rows, "selected": loaded["selected"], "delay_ms": loaded["delay"]}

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
        if delay_ms is not None and current == OFF:
            return False
        index = current if index is None else index
        if index != OFF and index not in available:
            return False
        loaded = self._subtitle_loaded
        if index == SIDECAR and not _stageable(loaded["sidecar"]):
            return False
        self._subtitle_choice = (media, index, view["delay_ms"] if delay_ms is None else delay_ms)
        return True
