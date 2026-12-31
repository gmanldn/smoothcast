"""The FFmpeg processes that make a film playable, and the pieces they leave on disk.

One lock guards the tables here. Starting programs and touching the disk happen outside it, so a
slow disk under one play never holds up another.

One process at a time serves a play. It runs a little ahead of the app and then waits on its full
pipe; a jump elsewhere stops it and starts another at the asked segment. Pieces stay until the app
stops or the disk allowance is used up, so jumping back costs nothing.
"""
from __future__ import annotations

import collections
import contextlib
import functools
import os
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import cache_policy
import error_log
import ffmpeg_compat
import media_tools
import paths
import process_identity
import process_priority
import store
import task_runtime
import tv_apps_encode as encode
import tv_apps_keyframes
from tv_apps_fmp4 import BadStream, Cutter
from tv_apps_http import HttpError
from tv_apps_media import Media, Track

AHEAD_SECONDS = 90.0                            # made in advance, then the process waits
NEAR_ENCODE, NEAR_COPY = 6.0, 12.0              # a jump this close is reached sooner by carrying on
IDLE_SECONDS = 60.0                             # nobody asked for this long: the process ends
WAIT_SECONDS = 45.0                             # a request gives up, and with it the process
MAX_ENCODES, MAX_COPIES = 2, 6                  # processes at the same time
SPARE_SECONDS = 15.0                            # an unused process this old makes room for a new play
PAUSE_SECONDS = 2.0                             # without a newer request before an older one is served
MAX_JOBS = 24
DISK_BYTES = 6 * 1024 ** 3
FREE_BYTES = 1024 ** 3                          # always left on the disk
TS_OFFSET = 10.0                                # transport streams start here, as subtitles are told
TS_SECONDS = 60
CLOSE_SECONDS = 3.0


class DiskFull(OSError):
    """Not even the piece an app waits for fits."""


@dataclass
class Run:
    first: int
    encodes: bool
    proc: subprocess.Popen | None = None
    cutter: Cutter | None = None
    stopped: bool = False
    ended: bool = False


@dataclass
class Job:
    """One way of playing one film in one play."""
    key: tuple                                                 # (play session id, item, plan)
    media: Media
    plan: encode.Plan
    starts: list[float]
    cuts: list[float]
    folder: Path
    used: float
    wanted: int = 0
    ticket: int = 0                                            # of its newest request
    head: bytes = b""
    ready: dict[int, int] = field(default_factory=dict)        # segment -> bytes on disk
    run: Run | None = None
    broken: int = 0                                            # runs in a row that made nothing
    tight: bool = False                                        # the disk is nearly full: nothing is made in advance
    gone: bool = False

    @property
    def play_id(self) -> str:
        return self.key[0]

    @property
    def last(self) -> int:
        return len(self.starts) - 2

    def file(self, segment: int) -> Path:
        return self.folder / f"{segment}.{self.plan.container}"


class Conversions:
    def __init__(self, stage: Callable[[Media, Track, Path], str], *, clock: Callable[[], float] = time.monotonic,
                 root: Path | None = None) -> None:
        """``stage(film, track, folder)`` writes a text subtitle to be drawn and names it for FFmpeg."""
        self._stage, self._clock, self._root = stage, clock, root
        self._change = threading.Condition()
        self._jobs: collections.OrderedDict[tuple, Job] = collections.OrderedDict()
        self._pipes: dict[object, tuple[str, bool, subprocess.Popen]] = {}     # straight-through conversions
        self._making = threading.Lock()         # held only while our folder is made
        self._folder: Path | None = None
        self._lease: IO[bytes] | None = None
        self._closed, self._running = False, 0
        self._ticket = 0                        # of the newest request
        self._waiting: dict[int, str] = {}      # ticket -> play
        self._oldest: collections.OrderedDict[tuple[tuple, int], int] = collections.OrderedDict()

    # -- disk --------------------------------------------------------------
    def _home(self) -> Path:
        """This process's own folder, made on first use; what a crashed one left is removed then."""
        with self._making:
            if self._folder is not None:
                return self._folder
            root = paths.ensure_private(self._root or paths.cache_dir() / "tv-apps")
            for old in root.glob("run-*"):
                claim = cache_policy.claim_abandoned_scratch(old)      # None while its owner, or its FFmpeg, lives
                if claim is not None:
                    claim.close()
                    shutil.rmtree(old, ignore_errors=True)
            folder = root / f"run-{secrets.token_hex(8)}"
            folder.mkdir(mode=0o700)
            self._lease, self._folder = cache_policy.hold_scratch_lease(folder), folder
        return self._folder

    def _allowance(self) -> int:
        """Bytes all pieces together may take now. Asks the disk, so never called under the lock."""
        cap = cache_policy.configured_cap_mb() * cache_policy.MB
        free = shutil.disk_usage(self._home()).free
        with self._change:
            used = sum(self._oldest.values())
        return max(0, min(cap or DISK_BYTES, DISK_BYTES, used + free - FREE_BYTES))

    def _store(self, job: Job, run: Run, segment: int, payload: bytes) -> bool:
        """Put a new piece on disk, first dropping those longest unused; False when nobody wants it any more."""
        limit = self._allowance()
        gone: list[Path] = []
        with self._change:
            if job.gone or run.stopped:
                return False
            # A piece an app waits for matters more than what another will need in a minute.
            spared = encode.MAX_SEGMENTS if segment > job.wanted else 1
            total = sum(self._oldest.values()) + len(payload)
            for key, number in list(self._oldest):
                old = self._jobs[key]
                if total <= limit:
                    break
                if old.run is not None and not old.run.ended and old.wanted - 1 <= number <= old.wanted + spared:
                    continue                    # about to be played
                total -= self._oldest.pop((key, number))
                old.ready.pop(number, None)
                gone.append(old.file(number))
            job.tight = total > limit
            if not job.tight:
                self._oldest[job.key, segment] = len(payload)   # counted before it is written
            waited_for = segment <= job.wanted
        for path in gone:
            with contextlib.suppress(OSError):  # Windows: still being sent; goes with the folder
                path.unlink(missing_ok=True)
        if job.tight and waited_for:
            raise DiskFull
        if job.tight:
            return True                         # made again when it is asked for
        try:
            store.replace_bytes(job.file(segment), payload, durable=False)
        except OSError:
            with self._change:
                self._oldest.pop((job.key, segment), None)
            raise
        with self._change:
            if not job.gone:
                job.ready[segment] = len(payload)
        return True

    # -- plays ---------------------------------------------------------------
    def job(self, play_id: str, item: str, media: Media, plan: encode.Plan) -> Job:
        key = (play_id, item, plan)
        starts, cuts = encode.timeline(media, plan, tv_apps_keyframes.keyframes)
        home, dropped = self._home(), []
        with self._change:
            if self._closed:
                raise HttpError(503)
            job = self._jobs.get(key)
            if job is None:
                folder = home / secrets.token_hex(8)
                job = self._jobs[key] = Job(key, media, plan, starts, cuts, folder, self._clock())
                while len(self._jobs) > MAX_JOBS:
                    dropped.append(self._drop(next(iter(self._jobs))))
            self._jobs.move_to_end(key)
        _remove(dropped)
        return job

    def segment(self, job: Job, number: int) -> Path:
        """The file of a segment, made now if need be."""
        if not 0 <= number <= job.last:
            raise HttpError(404)
        with self._change:
            job.used, job.wanted = self._clock(), number
            self._change.notify_all()           # the process may go on now
            self._await(job, number, lambda: number in job.ready)
            if (job.key, number) in self._oldest:
                self._oldest.move_to_end((job.key, number))
        return job.file(number)

    def head(self, job: Job) -> bytes:
        """The init segment. It comes with the first pictures, wherever the film is started."""
        with self._change:
            job.used = self._clock()
            self._await(job, job.wanted, lambda: bool(job.head))
        return job.head

    def _await(self, job: Job, number: int, done: Callable[[], bool]) -> None:
        """Until *done*, starting FFmpeg at *number* when it is this request's turn. Caller holds the lock."""
        deadline = self._clock() + WAIT_SECONDS
        self._ticket += 1
        ticket, mine = self._ticket, None
        job.ticket = ticket
        self._waiting[ticket] = job.play_id
        try:
            while not done():
                if self._closed or job.gone:    # not a 404: some players take that for the end of the film
                    raise HttpError(503, "This play was stopped")
                run, turn = job.run, True
                if run is not None and run is mine and run.ended and not run.stopped:
                    if job.tight:
                        raise HttpError(503, "The disk of this computer is full")
                    raise HttpError(500 if job.broken else 404, "This part of the film could not be read")
                if run is None or run.ended or not self._reaches(job, run, number):
                    turn = self._my_turn(job, ticket)
                    if turn:
                        self._stop(run)
                        mine, job.wanted = self._start(job, number), number
                left = deadline - self._clock()
                if left <= 0:
                    self._stop(job.run)         # stuck, perhaps on a disk that went away
                    raise HttpError(503, "This computer is too busy to convert the film")
                self._change.wait(min(left, 5.0 if turn else 0.25))
        finally:
            del self._waiting[ticket]

    def _my_turn(self, job: Job, ticket: int) -> bool:
        """The newest request of a play goes first: that is where its viewer is. An older one, most likely
        given up by an app that jumped on, is still answered, once the newer ones leave a pause."""
        if any(other > ticket for other, play in self._waiting.items() if play == job.play_id):
            return False
        jobs = [other for other in self._jobs.values() if other.play_id == job.play_id]
        return all(other.ticket <= ticket for other in jobs) \
            or self._clock() - max(other.used for other in jobs) >= PAUSE_SECONDS

    def _reaches(self, job: Job, run: Run, number: int) -> bool:
        at = run.cutter.next if run.cutter else run.first
        return not run.stopped and at <= number and \
            job.starts[number] - job.starts[min(at, job.last)] <= (NEAR_ENCODE if run.encodes else NEAR_COPY)

    # -- processes -------------------------------------------------------------
    def _room(self, play_id: str, encodes: bool) -> None:
        """Make a place among the bounded number of processes, or refuse. Caller holds the lock."""
        for job in self._jobs.values():         # a play needs one: the app changed sound, quality or place
            if job.play_id == play_id:
                self._stop(job.run)
        for owner, _encodes, proc in self._pipes.values():
            if owner == play_id:
                proc.kill()
        most = MAX_ENCODES if encodes else MAX_COPIES
        busy = [job for job in self._jobs.values() if job.run and not job.run.ended and job.run.encodes == encodes
                and not job.run.stopped]
        piped = sum(1 for owner, kind, _proc in self._pipes.values() if kind == encodes and owner != play_id)
        if len(busy) + piped < most:
            return
        idle = min(busy, key=lambda job: job.used, default=None)
        if idle is None or self._clock() - idle.used < SPARE_SECONDS:
            raise HttpError(503, "This computer is already converting as many films as it can")
        self._stop(idle.run)

    def _start(self, job: Job, number: int) -> Run:
        encodes = bool(job.plan.video_codec)
        self._room(job.play_id, encodes)
        run = job.run = Run(number, encodes)
        self._running += 1
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("tv-apps-convert", runtime.scope(), lambda _scope: self._work(job, run),
                                thread_name="sc-tv-convert") is None:
            job.run = None
            self._running -= 1
            raise HttpError(503)
        return run

    def _stop(self, run: Run | None) -> None:
        if run is not None and not run.stopped:
            run.stopped = True
            if run.proc is not None:
                run.proc.kill()                 # its thread, blocked on the pipe, wakes and cleans up
            self._change.notify_all()

    def _launch(self, args: list[str], folder: Path, stdin: int = subprocess.DEVNULL) -> subprocess.Popen:
        lease = self._lease
        with cache_policy.encoder_lease_kwargs(lease) as extra:
            proc = subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=folder,
                                    env=process_identity.tagged_environment("encoder"), **extra,
                                    **process_priority.launch_kwargs())
        process_priority.lower(proc)
        return proc

    def _work(self, job: Job, run: Run) -> None:
        """One run, on its own thread, from its first segment until it is stopped or the film ends."""
        made = False

        def ready(number: int, exact: bytes, plain: bytes) -> None:
            nonlocal made
            if number not in job.ready and not run.stopped:
                payload = exact if job.plan.container == "mp4" else self._transport(job, cutter.plain_head + plain)
                made = self._store(job, run, number, payload) or made
            with self._change:
                job.head = job.head or cutter.head
                self._change.notify_all()

        media, plan = job.media, job.plan
        copied = 0.0 if plan.video_codec else encode.lead(media)
        cutter = Cutter(job.starts, job.cuts, run.first, ready, video_shift=copied,
                        audio_shift=0.0 if plan.audio_codec else encode.lead(media), delay=encode.delay(media),
                        ts_offset=TS_OFFSET, patience=encode.PATIENCE[run.encodes])
        try:
            job.folder.mkdir(mode=0o700, exist_ok=True)
            args = encode.command(media, plan, job.cuts, run.first, _threads(), self._drawn(media, plan, job.folder), every_frame=_every_frame(),
                                  keyframes=tv_apps_keyframes.keyframes(media) if plan.video_codec else None)
            with self._change:
                run.cutter = cutter
                if run.stopped:
                    return
            proc = self._launch(args, job.folder)
            with self._change:
                run.proc = proc
                if run.stopped:                 # while it was being started
                    return
            pipe = proc.stdout
            assert pipe is not None
            cutter.read(pipe.read, functools.partial(self._may_go_on, job, run))
        except (OSError, BadStream, HttpError, subprocess.SubprocessError, ValueError):
            if not run.stopped and not job.tight:       # no file names in the log
                error_log.log_throttled("tv_apps.convert", error_log.site_tag("other") + "TV app conversion failed",
                                        code="runtime.background_job_failed")
        finally:
            if run.proc is not None:
                _end(run.proc)
            with self._change:
                run.ended = True
                self._running -= 1
                job.broken = 0 if made else job.broken + 1
                gone = job.gone
                self._change.notify_all()
            if gone:                            # what was written after the play ended
                _remove([job.folder])

    def _drawn(self, media: Media, plan: encode.Plan, folder: Path) -> str:
        burn = media.track(plan.burn, "Subtitle")
        return self._stage(media, burn, folder) if burn and burn.text else ""

    def _may_go_on(self, job: Job, run: Run, number: int) -> bool:
        """Called before each read: holding the pipe back is what keeps FFmpeg from racing ahead."""
        with self._change:
            while not run.stopped and number <= job.last:
                if self._clock() - job.used > IDLE_SECONDS:
                    return False
                ahead = 0.0 if job.tight else AHEAD_SECONDS
                if job.starts[number] - job.starts[min(job.wanted, job.last)] <= ahead:
                    return True
                self._change.wait(5.0)
        return False

    def _transport(self, job: Job, film: bytes) -> bytes:
        args = [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "mp4", "-copyts", "-i", "pipe:0",
                "-map", "0", "-c", "copy", "-muxdelay", "0", "-muxpreload", "0", "-avoid_negative_ts", "disabled",
                "-mpegts_flags", "+resend_headers+initial_discontinuity", "-f", "mpegts", "pipe:1"]
        proc = self._launch(args, job.folder, subprocess.PIPE)
        try:
            made = proc.communicate(film, timeout=TS_SECONDS)[0]
        finally:
            _end(proc)
        if proc.returncode or not made:
            raise OSError("transport stream not written")
        return made

    # -- straight through ------------------------------------------------------
    def pipe(self, play_id: str, media: Media, plan: encode.Plan, container: str, start: float, *,
             keep_times: bool) -> Iterator[bytes]:
        """The film from *start* as one unbroken file, sent as it is made; it ends when the app hangs up.

        All that can be refused is refused here, before the answer has begun. FFmpeg starts with the
        first read, because an answer nobody reads is never closed either.
        """
        with self._change:
            if self._closed:
                raise HttpError(503)
            self._room(play_id, bool(plan.video_codec))
        folder = self._home() / secrets.token_hex(8)
        folder.mkdir(mode=0o700)
        try:
            args = encode.straight(media, plan, container, start, _threads(), every_frame=_every_frame(),
                                   subtitle_file=self._drawn(media, plan, folder), keep_times=keep_times)
        except BaseException:  # noqa: BLE001 - remove the folder, then re-raise unchanged
            _remove([folder])
            raise
        return self._sent(play_id, args, folder, encodes=bool(plan.video_codec))

    def _sent(self, play_id: str, args: list[str], folder: Path, *, encodes: bool) -> Iterator[bytes]:
        mark = object()
        proc = self._launch(args, folder)
        with self._change:
            closed = self._closed
            self._pipes[mark] = (play_id, encodes, proc)
        try:
            assert proc.stdout is not None and not closed
            while block := proc.stdout.read1(256 * 1024):           # type: ignore[attr-defined]
                yield block
        finally:
            _end(proc)
            with self._change:
                self._pipes.pop(mark, None)
            _remove([folder])

    # -- the end -----------------------------------------------------------------
    def stop(self, play_id: str) -> None:
        with self._change:
            dropped = [self._drop(key) for key in [key for key, job in self._jobs.items() if job.play_id == play_id]]
            for owner, _encodes, proc in self._pipes.values():
                if owner == play_id:
                    proc.kill()
        _remove(dropped)

    def _drop(self, key: tuple) -> Path:
        """Forget a job; the caller removes the folder this returns once it has let go of the lock."""
        job = self._jobs.pop(key)
        job.gone = True
        self._stop(job.run)
        for number in job.ready:
            self._oldest.pop((key, number), None)
        self._change.notify_all()
        return job.folder

    def close(self) -> None:
        with self._change:
            self._closed = True
            for key in list(self._jobs):
                self._drop(key)
            for _play, _encodes, proc in self._pipes.values():
                proc.kill()
            # The runs still hold files here; each ends as soon as its killed process closes the pipe.
            self._change.wait_for(lambda: not self._running, CLOSE_SECONDS)
        with self._making:
            if self._lease is not None:
                self._lease.close()
            if self._folder is not None:
                _remove([self._folder])


def _remove(folders: list[Path]) -> None:
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)


def _threads() -> int:
    return max(2, min(6, (os.cpu_count() or 2)))


def _every_frame() -> list[str]:
    return ["-fps_mode" if ffmpeg_compat.require_supported_ffmpeg() >= (5, 1) else "-vsync", "passthrough"]


def _end(proc: subprocess.Popen) -> None:
    """Killed and reaped, whatever state it is in."""
    if proc.poll() is None:
        proc.kill()
    for pipe in (proc.stdin, proc.stdout):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(5)

