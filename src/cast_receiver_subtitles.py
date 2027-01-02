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
from typing import Any

from cast_closed_captions import HiddenCaptions
from cast_subtitle_beside import find_sidecar, other_files, stageable
from cast_subtitle_view import FAILED_LABEL as FAILED_LABEL, GENERATED_LABEL as GENERATED_LABEL, NOT_TAKEN_OUT as NOT_TAKEN_OUT
from cast_subtitle_view import GENERATED, HIDDEN, KEPT, OFF, OPENED as OPENED, PEER, SIDECAR, CastSubtitleViewMixin
import error_log
from settings import SubtitleSettings, TrackSettings
import streamer
import subtitle_delay
import subtitle_encoding
import subtitle_opened_files
import subtitle_style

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


class CastReceiverSubtitlesMixin(CastSubtitleViewMixin):
    """``self._subtitle_choice`` is what the room asked for; ``self._subtitle_loaded``
    is what the latest encoder was actually given."""

    ONLY_WHEN_ASKED = False  # a receiver where captions cost the viewer a long wait starts without them
    _subtitle_choice: tuple[str, int | None, int | None] = ("", None, None)  # media, index, delay
    _subtitle_loaded: dict | None = None
    _generated: tuple[str, pathlib.Path] | None = None  # media, file written from the transcript
    on_subtitles_ready: Callable[[str, int], None] | None = None  # what took time is there: start the film with it
    _hidden: HiddenCaptions | None = None
    find_peer_subtitles: Callable[[str], Any] | None = None  # mesh_subtitles.PeerSubtitles of a film from another computer
    _peer: Any = None
    _opened: tuple[str, pathlib.Path, str] | None = None  # media, private copy, its name
    captions_failed = False  # this cast lost its generated captions to a failed LOAD
    _captions_blamed = ""  # media whose captions stay off because they would not burn in

    def offer_generated(self, media: str, path: pathlib.Path | None) -> bool:
        """Add a generated subtitle file to a film that can burn one in. Selects nothing.
        Without a path, only says whether this film can."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self._awaits_copy(loaded):
            return False
        if path is None:
            return True
        if not stageable(path):
            return False
        self._generated, self.captions_failed = (media, path), False
        loaded["generated"] = path
        return True

    def offer_opened(self, media: str, path: pathlib.Path, name: str) -> bool:
        """Add a file opened from the room page to the loaded film. Selects nothing. The
        port owns the file from here; an earlier one is replaced."""
        loaded = self._subtitle_loaded
        if loaded is None or loaded["media"] != media or self._awaits_copy(loaded) or not stageable(path):
            return False
        self._forget_opened()
        self._opened = loaded["opened"] = (media, path, name)
        return True

    def _forget_opened(self) -> None:
        opened, self._opened = self._opened, None
        if opened is not None:
            subtitle_opened_files.remove(opened[1])  # the encoder reads its own staged copy

    def _opened_for(self, media: str) -> tuple[str, pathlib.Path, str] | None:
        opened = self._opened
        return opened if opened is not None and opened[0] == media and stageable(opened[1]) else None

    def forget_generated(self) -> None:
        """A new cast session: an earlier viewer's captions are never burned into it."""
        self._generated, self.captions_failed = None, False
        self._forget_opened()
        media, index, delay = self._subtitle_choice
        if index in (GENERATED, OPENED) or (index is not None and PEER <= index < HIDDEN):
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
        # Another SmoothCast computer holds it. The home's media server keeps its own: server_films.NO_SUBTITLES.
        elsewhere = hasattr(getattr(info, "browser_source", None), "holder_name")
        if (getattr(info, "is_audio_only", False) is not False
                or (getattr(info, "browser_source", None) is not None and not elsewhere)
                or not isinstance(getattr(info, "path", None), pathlib.Path)):
            return plain
        try:
            if elsewhere:
                return self._args_from_elsewhere(media, info, cfg, plain)
            key, index, delay = self._subtitle_choice
            if key != media:
                index, delay = None, None
            if delay is None:
                delay = subtitle_delay.get(cfg, media)
            mode = SubtitleSettings.from_config(cfg).mode
            sidecar = find_sidecar(info.path, cfg)
            hidden = self._hidden_in(info)
            files = other_files(info.path, sidecar)
            peer = self._peer_files(media)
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
            opened = self._opened_for(media)
            if ((index == SIDECAR and sidecar is None) or (index == GENERATED and generated is None)
                    or (index == OPENED and opened is None)):
                index = None
            elif index is not None and HIDDEN <= index < HIDDEN + 5:
                index = index if hidden is not None and hidden.file(index - HIDDEN) else None
            elif index is not None and PEER <= index < HIDDEN:
                index = index if self._peer_file(peer, index) is not None else None
            elif index not in (None, SIDECAR, GENERATED, OPENED, OFF) and index not in files and index not in [t.index for t in tracks]:
                index = None
            selected = OFF if index is None else index
            self._subtitle_loaded = {"media": media, "selected": selected, "delay": delay,
                                     "sidecar": sidecar, "tracks": tracks,
                                     "generated": generated, "opened": opened, "files": files, "hidden": hidden, "peer": peer,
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
            elif PEER <= selected < HIDDEN:
                args["subs_file"] = self._peer_file(peer, selected)
            elif selected in files:
                args["subs_file"] = files[selected]
            elif selected == OPENED:
                args["subs_file"] = opened[1]
            else:
                args["embedded_subtitle_index"] = selected
            return args
        except Exception:  # noqa: BLE001 - captions must never stop the film from casting
            error_log.log("Headless subtitle selection failed", exc_info=True, code="cast.backend_failure")
            return plain

    def _args_from_elsewhere(self, media: str, info, cfg: dict, plain: dict) -> dict:
        """For a film read from another computer (#10756). Its picture subtitles come with the stream being
        read. Drawing text needs all of the film first, so that waits for this computer's own copy, and so do
        the files that lie beside the film there."""
        peer = self._peer_files(media)
        every = list(getattr(info, "subtitle_tracks", ()))
        tracks = [t for t in every if t.is_supported]
        if not tracks and peer is None:
            return plain
        key, index, delay = self._subtitle_choice
        if key != media:
            index, delay = None, None
        if index is None:
            index = TrackSettings.from_config(cfg).subtitle_by_file.get(media)
            if index not in [t.index for t in tracks]:
                wanted = streamer.preferred_embedded_subtitle(info) if SubtitleSettings.from_config(cfg).mode == "embedded" else None
                index = None if wanted is None else wanted.index
        if delay is None:
            delay = subtitle_delay.get(cfg, media)
        selected = index if index in [t.index for t in tracks if t.is_bitmap] else OFF
        self._subtitle_loaded = {"media": media, "selected": selected, "delay": delay, "sidecar": None,
                                 "tracks": tracks, "unsupported": len(every) - len(tracks), "awaits_copy": info, "peer": peer}
        if selected == OFF:
            return plain
        return {**plain, "burn_subs": True, "embedded_subtitle_index": selected, "subtitle_delay_ms": delay,
                "subtitle_preset": subtitle_style.from_config(cfg)}

    def _hidden_in(self, info) -> HiddenCaptions | None:
        """The captions in the picture of this film, looked for once while it plays."""
        if self.ONLY_WHEN_ASKED:
            return None  # they would be a file, see dlna_subtitles.NO_FILES
        if self._hidden is None or self._hidden.film != info.path:
            self._close_hidden()
            self._hidden = HiddenCaptions(info.path, str(getattr(info, "vcodec", "") or ""), float(getattr(info, "duration", 0) or 0),
                                          getattr(self, "position", lambda: None))
        return self._hidden

    def _close_hidden(self) -> None:
        hidden, self._hidden = self._hidden, None
        if hidden is not None:
            hidden.close()

    def close_subtitles(self) -> None:
        self._close_hidden()
        self.close_peer_subtitles()

    def _peer_files(self, media: str) -> Any:
        """The subtitle files beside this film on another computer: asked for once, and never waited for."""
        if self._peer is not None and self._peer.media != media:
            self.close_peer_subtitles()
        if self._peer is None and self.find_peer_subtitles is not None and not self.ONLY_WHEN_ASKED:
            try:
                self._peer = self.find_peer_subtitles(media)
            except Exception as exc:  # noqa: BLE001 - a film without them is still a film
                error_log.log(f"Subtitles on another computer could not be asked for: {type(exc).__name__}",
                              code="subtitle.unreadable")
        return self._peer

    @staticmethod
    def _peer_file(peer: Any, index: int) -> pathlib.Path | None:
        files = peer.files if peer is not None else []
        return files[index - PEER].path if PEER <= index < PEER + len(files) else None

    def close_peer_subtitles(self) -> None:
        """The film has ended or another one starts."""
        peer, self._peer = self._peer, None
        if peer is not None:
            peer.close()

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

    def choose_subtitle(self, media: str, *, index: int | None = None,
                        delay_ms: int | None = None, toggle: bool = False) -> bool | str:
        """Remember the room's choice for the restart that applies it. False changes nothing."""
        view, loaded = self.subtitle_view(media), self._subtitle_loaded
        if view is None or loaded is None:
            return False
        current = view["selected"]
        available = [row["index"] for row in view["rows"] if row["index"] != OFF and not row.get("reason")]
        if toggle:
            if current == OFF and not available:
                return False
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
        if PEER <= index < HIDDEN:
            file = self._peer_file(loaded.get("peer"), index)
            if file is None:
                return False
        if file is not None and not stageable(file):
            return False
        if index == GENERATED and self._generated_for(media) is None:
            return False
        if index == OPENED and self._opened_for(media) is None:
            return False
        self._subtitle_choice = (media, index, view["delay_ms"] if delay_ms is None else delay_ms)
        self._captions_blamed = ""
        return True
