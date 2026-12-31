"""Subtitles for a DLNA TV: drawn into the picture, because the TV is only sent a finished film.

The whole film is converted before the TV can have it, which takes minutes, so nothing here is switched on
by itself. The film on the TV goes on meanwhile and is started again, at the same place, when the other is
ready; Stop, another film or "Subtitles off" calls the work off.
"""
from __future__ import annotations

import contextlib
import pathlib
import subprocess
import tempfile
import threading
import time
from typing import Any

import cache_policy
from cast_receiver_subtitles import CastReceiverSubtitlesMixin, KEPT, OFF, SIDECAR
from cast_subtitle_beside import FIRST_FILE
import dlna
import error_log
import media_tools
import process_priority
import task_runtime

_PIECE = 6.0            # seconds of film converted to learn how fast this computer is
_PIECE_SECONDS = 90.0
_FIRST_MOMENTS = 20.0
_A_DAY = 86400.0
FAILED = "The subtitles could not be drawn into this film. It goes on without them."
NO_FILES = "not possible on this TV yet, only subtitles inside the film"


class DlnaSubtitlesMixin(CastReceiverSubtitlesMixin):
    ONLY_WHEN_ASKED = True

    _job: "_Job | None" = None                  # the film being prepared
    _ready: tuple[str, int] | None = None       # the last film prepared, and its subtitle track
    _problem: tuple[str, str] = ("", "")        # film, what went wrong
    _speeds: dict[tuple, float] = {}            # kind of picture: seconds of work for one second of film
    # Set by the port this is mixed into.
    _lock: Any
    _cfg: dict
    _probe: Any
    _playback: Any
    renderer: Any
    _seen: float | None = None
    _began: tuple[float, float] = (0.0, float("-inf"))      # place in the film, when

    def _set_up_subtitles(self) -> None:
        self._scope = task_runtime.shared().scope()
        self._info: Any = None

    # -- for the owner --------------------------------------------------------
    def position(self) -> float | None:
        """Where the film was at the last look at the TV; asks it nothing. In its first moments, where it began."""
        if self._seen is None and time.monotonic() - self._began[1] < _FIRST_MOMENTS:
            return self._began[0]
        return self._seen

    def takes_subtitles(self, media: str) -> bool:
        playing = self._playback
        return playing is not None and playing.media == media and not playing.ended

    def offer_generated(self, media: str, path: pathlib.Path | None) -> bool:
        return False                            # a file, see NO_FILES

    def subtitle_view(self, media: str) -> dict | None:
        view = super().subtitle_view(media)
        if view is None:
            return None
        rows = [{**row, "reason": NO_FILES} if row["index"] == SIDECAR or row["index"] >= FIRST_FILE else row for row in view["rows"]]
        job = self._job
        return {**view, "rows": rows, "selected": view["selected"] if job is None else job.index,
                "changes_live": False, "note": self._note(media, job)}

    def choose_subtitle(self, media: str, *, index: int | None = None, delay_ms: int | None = None,
                        toggle: bool = False) -> bool | str:
        """True to start the film again now, KEPT when it goes on as it is, for now or for good."""
        view = self.subtitle_view(media)
        loaded = self._subtitle_loaded
        if (view is None or loaded is None or index is None or delay_ms is not None     # each step of a delay would
                or index not in [row["index"] for row in view["rows"] if not row.get("reason")]):   # take as long again
            return False
        self._problem = ("", "")
        ready = self._ready == (media, index)
        if not ready:
            self.forget_preparation()
        if index == loaded["selected"]:
            return KEPT
        if index == OFF or ready:
            self._subtitle_choice = (media, index, loaded["delay"])
            return True
        self._prepare(_Job(media, index, loaded["delay"]))
        return KEPT

    def _note(self, media: str, job: "_Job | None") -> str:
        if self._problem[0] == media:
            return self._problem[1]
        work = self._speeds.get(_kind(self._info), 0) * self._info.duration
        known = 0 < work < _A_DAY           # some files give a length of weeks
        wait = f"about {_minutes(work)} on this computer" if known else "it can take longer than the film"
        if job is not None:
            return (f"Drawing the subtitles into the film: {wait}. It goes on without them until then. "
                    "Choose Subtitles off to stop the work.")
        return f"This TV needs subtitles drawn into the picture. The whole film is prepared first: {wait}. It goes on meanwhile."

    # -- for the LOAD ---------------------------------------------------------
    def engine_subtitles(self, media: str, info: Any) -> dict:
        """What ``dlna.Session.start`` is given on top: nothing, unless the film was prepared with subtitles."""
        self._info = info
        choice = self._subtitle_choice
        if self._ready != (media, choice[1]):
            self._subtitle_choice = ("", None, None)
        args = self._subtitle_args(media, info, self._cfg)
        if not args["burn_subs"]:
            return {}
        return {"embedded_subtitle_index": args["embedded_subtitle_index"], "subtitle_delay_ms": args["subtitle_delay_ms"]}

    # -- the work -------------------------------------------------------------
    def forget_preparation(self) -> None:
        """Another film, another choice, the end or a Stop: what is being prepared is not wanted any more."""
        job, self._job = self._job, None
        if job is not None:
            job.cancel.set()

    def _prepare(self, job: "_Job") -> None:
        self._job = job
        task_runtime.shared().spawn_daemon("dlna-subtitles", self._scope, lambda _scope: self._work(job))

    def _work(self, job: "_Job") -> None:
        try:
            info, began = self._probe(pathlib.Path(job.media)), time.monotonic()
            self._convert(info, job)
            took = time.monotonic() - began
            if took > _PIECE and info.duration > 0:     # not one from the cache: the whole film tells more than a piece
                self._speeds[_kind(info)] = took / info.duration
        except Exception as exc:  # noqa: BLE001 - subtitles must never end the film that is playing
            if job.cancel.is_set():
                return
            code = getattr(exc, "code", None) or "dlna.load_failed"
            error_log.log("DLNA subtitles could not be prepared", exc_info=True, code=code)
            self._problem = (job.media, f"{exc}. The film goes on without subtitles." if code == "media.disk_full" else FAILED)
            self._job = None
            return
        if job.cancel.is_set() or not self.takes_subtitles(job.media):
            return
        self._ready = (job.media, job.index)
        if self.on_subtitles_ready is not None:
            self.on_subtitles_ready(job.media, job.index)

    def _convert(self, info: Any, job: "_Job") -> None:
        """Into the cache of prepared films, where the LOAD that follows finds it."""
        whole = dlna.negotiate_media_type(self.renderer) == dlna.MEDIA_TYPE
        with tempfile.TemporaryDirectory(prefix="smoothcast-dlna-") as scratch, \
                cache_policy.hold_scratch_lease(pathlib.Path(scratch)) or contextlib.nullcontext() as lease:
            dlna.prepared_or_build(
                info, suffix=".mp4" if whole else ".ts", scratch_dir=pathlib.Path(scratch), muxer="mp4" if whole else "mpegts",
                subtitle_file=None, embedded_subtitle_index=job.index, subtitle_delay_ms=job.delay,
                audio_track=0, audio_delay_ms=0, audio_profile=self._cfg["audio"], aspect_mode="original",
                cancel=job.cancel, scratch_lease_fd=lease.fileno() if lease is not None else None)

    # -- how long it will take ------------------------------------------------
    def measure_speed(self, media: str) -> None:
        """Convert a few seconds of a film that has subtitles, so that the page can say how long all of it takes."""
        info, loaded = self._info, self._subtitle_loaded
        if loaded and loaded["tracks"] and info.duration > 0 and _kind(info) not in self._speeds:
            task_runtime.shared().spawn_daemon("dlna-speed", self._scope, lambda _scope: self._measure(media, info))

    def _measure(self, media: str, info: Any) -> None:
        piece = min(_PIECE, info.duration)
        args = [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
                "-ss", f"{(info.duration - piece) / 2:.3f}", "-i", "file:" + media, "-t", f"{piece:.3f}",
                "-map", f"0:{info.video_stream_index}", "-vf", "scale=-2:'min(1080,ih)'",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p", "-f", "null", "-"]
        began = time.monotonic()
        try:
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    **process_priority.launch_kwargs())
        except OSError:
            return
        process_priority.lower(proc)
        try:
            while proc.poll() is None:
                if self._scope.wait(0.05) or time.monotonic() - began > _PIECE_SECONDS:
                    return
            if proc.returncode == 0:
                self._speeds[_kind(info)] = (time.monotonic() - began) / piece
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()

    def close_subtitles(self) -> None:
        super().close_subtitles()
        self.forget_preparation()
        self._scope.cancel()


class _Job:
    def __init__(self, media: str, index: int, delay: int) -> None:
        self.media, self.index, self.delay, self.cancel = media, index, delay, threading.Event()


def _kind(info: Any) -> tuple:
    return tuple(getattr(info, name, None) for name in ("vcodec", "pix_fmt", "width", "height", "fps"))


def _minutes(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 2:
        return "a minute"
    if minutes < 90:
        return f"{minutes} minutes"
    return f"{minutes / 60:.1f} hours"
