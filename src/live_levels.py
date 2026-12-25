"""Live master-output level meters for the web Live pane (#5042). GTK-free.

Clock-injected, bounded stereo levels, peak hold and clip latch from analysed
windows. Driven by the room tick, never a hot playback thread. Missing data
is a normal answer, never a delay.
"""
from __future__ import annotations

import hashlib
import math
import threading
import time
from collections.abc import Iterable
from typing import Any

import error_log

FLOOR_DB = -60.0
PEAK_HOLD_S = 1.5   # how long the peak tick lingers before it decays to the level
CLIP_HOLD_S = 2.5   # how long a clipped sample keeps the clip mark
CLIP_DB = -1.0      # a peak at or above this counts as a clip
STALE_S = 3.0       # no fresh window for this long -> honest "no data" (must exceed CLIP_HOLD_S)
FRAME_S = 0.1       # spacing of the look-ahead frames the page animates through
FRAMES = 140        # 14 s: outlasts the 10 s status resend plus one publish period


def _clamp(value: object, floor: float) -> float:
    """One bounded dBFS value; NaN/clip/inf clamp into ``[floor, 0]``."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return floor
    if number != number or number == float("-inf"):
        return floor
    return max(floor, min(0.0, number))


def compressor_stage(chain: object) -> dict | None:
    """The static post-compressor gain of a compressor-only chain, else None.

    Only a chain of exactly one ``acompressor`` plus plain ``volume=<dB>`` and
    ``alimiter`` stages has a single declared makeup/output gain. Multiband
    (``mcompand``) or EQ chains have none, so no reduction is claimed for them.
    """
    if not isinstance(chain, (list, tuple)):
        return None
    makeup, output, seen = 0.0, 0.0, 0
    for part in chain:
        name, _, args = str(part).partition("=")
        if name == "acompressor":
            seen += 1
            options = dict(item.partition("=")[::2] for item in args.split(":"))
            try:
                makeup = 20.0 * math.log10(float(options.get("makeup", "1")))
            except (ValueError, OverflowError):
                return None
        elif name == "volume" and args.endswith("dB"):
            try:
                output += float(args[:-2])
            except ValueError:
                return None
        elif name != "alimiter":
            return None
    return {"makeup_db": makeup, "output_gain_db": output} if seen == 1 else None


def reference_chain(chain: object) -> list[str] | None:
    """``chain`` with its compressors and limiters bypassed, static makeup kept.

    Comparing its level with the full chain's measures the real gain reduction of any
    chain (multiband and EQ included). None when the chain has no compressor.
    (``mcompand`` band makeup is not separable, so multiband reads slightly low.)
    """
    if not isinstance(chain, (list, tuple)):
        return None
    out, seen = [], False
    for part in chain:
        name, _, args = str(part).partition("=")
        if name == "acompressor":
            seen = True
            options = dict(item.partition("=")[::2] for item in args.split(":"))
            try:
                makeup, mix = float(options.get("makeup", "1")), float(options.get("mix", "1"))
            except ValueError:
                return None
            out.append(f"volume={mix * makeup + 1.0 - mix:.4f}")
        elif name == "mcompand":
            seen = True
        elif name != "alimiter":
            out.append(str(part))
    return out if seen else None


def _gain_reduction(net_db: float, stage: object) -> float | None:
    """Compressor-stage attenuation (dB, >= 0), separate from net gain and makeup.

    Net chain gain is ``makeup + output gain - attenuation`` for a compressor-only
    chain, so the attenuation is what is left after removing the declared static gain.
    None when the caller declared no (or an invalid) stage: never invented.
    """
    if not isinstance(stage, dict):
        return None
    try:
        static = float(stage["makeup_db"]) + float(stage["output_gain_db"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(static):
        return None
    return round(max(0.0, min(-FLOOR_DB, static - net_db)), 1)


class Meter:
    """Peak-hold + clip latch over ``audio_monitor.LevelSample`` output levels.

    Calendar-free: every method takes an explicit ``now`` (defaulting to the
    injected clock) so a test can advance time deterministically.
    """

    def __init__(self, *, floor: float = FLOOR_DB, clock=time.monotonic) -> None:
        self._floor = float(floor)
        self._clock = clock
        self._reset_state()

    def _reset_state(self) -> None:
        self._l = self._r = self._floor
        self._peak_l = self._peak_r = self._floor
        self._peak_at_l = self._peak_at_r = 0.0
        self._clip_at: float | None = None
        self._clip_at_l: float | None = None
        self._clip_at_r: float | None = None
        self._updated: float | None = None
        self._dynamics: dict | None = None

    def update(self, sample: object, now: float | None = None, *,
               fence: dict | None = None, stage: dict | None = None) -> bool:
        """Fold one analysed window in; False when there is nothing usable.

        ``stage`` declares the static gain applied after a compressor-only chain
        (``makeup_db``, ``output_gain_db``); only then is ``gain_reduction_db``
        published. ``fence`` (source/position/generation) rides in ``dynamics``.
        """
        if sample is None:
            return False
        moment = self._clock() if now is None else now
        left = _clamp(getattr(sample, "out_l", self._floor), self._floor)
        right = _clamp(getattr(sample, "out_r", self._floor), self._floor)
        peak = _clamp(getattr(sample, "out_peak", max(left, right)), self._floor)
        self._l, self._r = left, right
        # These are aligned analysed windows, not an isolated compressor tap.
        raw = tuple(getattr(sample, name, None) for name in
                    ("in_l", "in_r", "in_rms", "out_rms", "out_l", "out_r"))
        self._dynamics = None
        if all(isinstance(value, (int, float)) and type(value) in (int, float)
               and math.isfinite(value) for value in raw):
            in_l, in_r, in_rms, out_rms, out_l, out_r = (
                _clamp(value, self._floor) for value in raw)
            # Near the analysis floor the ratio is not identifiable.
            if in_rms > self._floor and out_rms > self._floor:
                self._dynamics = {"in_l": round(in_l, 1), "in_r": round(in_r, 1),
                                  "out_l": round(out_l, 1), "out_r": round(out_r, 1),
                                  "net_gain_db": round(out_rms - in_rms, 1)}
                self._dynamics["capabilities"] = {"net_gain_db": True, "gain_reduction_db": False}
                reduction = _gain_reduction(out_rms - in_rms, stage)
                ref = getattr(sample, "ref_rms", None)
                if isinstance(ref, (int, float)) and type(ref) in (int, float) and math.isfinite(ref):
                    reduction = round(max(0.0, min(-FLOOR_DB, ref - out_rms)), 1)
                if reduction is not None:
                    self._dynamics["gain_reduction_db"] = reduction
                    self._dynamics["capabilities"]["gain_reduction_db"] = True
                if fence:
                    self._dynamics.update(fence)
        # Per-channel sample peaks when the monitor reports them; otherwise the
        # overall peak bounds both channels (never an invented lower value).
        peak_l, peak_r = (
            _clamp(value, self._floor) if type(value) in (int, float) else max(peak, own)
            for value, own in ((getattr(sample, "out_peak_l", None), left),
                               (getattr(sample, "out_peak_r", None), right)))
        # A real hold per channel: a quieter window keeps the tick until PEAK_HOLD_S
        # passes; only a louder one (or an expired hold) moves it and restarts it.
        if moment - self._peak_at_l > PEAK_HOLD_S or peak_l >= self._peak_l:
            self._peak_l, self._peak_at_l = peak_l, moment
        if moment - self._peak_at_r > PEAK_HOLD_S or peak_r >= self._peak_r:
            self._peak_r, self._peak_at_r = peak_r, moment
        if peak_l >= CLIP_DB:
            self._clip_at_l = moment
        if peak_r >= CLIP_DB:
            self._clip_at_r = moment
        if max(peak_l, peak_r) >= CLIP_DB:
            self._clip_at = moment
        self._updated = moment
        return True

    def reset(self) -> None:
        self._reset_state()

    def rest(self, now: float | None = None) -> bool:
        """Settle a metered source at the floor (paused output is silence).

        False when no window was ever analysed: silence is never invented for a
        source that could not be metered.
        """
        if self._updated is None:
            return False
        self._reset_state()
        self._updated = self._clock() if now is None else now
        return True

    def payload(self, now: float | None = None) -> dict | None:
        """The bounded meter payload, or None when there is no fresh data."""
        if self._updated is None:
            return None
        moment = self._clock() if now is None else now
        if moment - self._updated > STALE_S:
            return None  # a stale window must never look like a live level
        hold_l = moment - self._peak_at_l <= PEAK_HOLD_S
        hold_r = moment - self._peak_at_r <= PEAK_HOLD_S
        return {
            "l": round(self._l, 1),
            "r": round(self._r, 1),
            "peak_l": round(self._peak_l if hold_l else self._l, 1),
            "peak_r": round(self._peak_r if hold_r else self._r, 1),
            "clip": self._clip_at is not None and moment - self._clip_at <= CLIP_HOLD_S,
            "clip_l": self._clip_at_l is not None and moment - self._clip_at_l <= CLIP_HOLD_S,
            "clip_r": self._clip_at_r is not None and moment - self._clip_at_r <= CLIP_HOLD_S,
            "floor": round(self._floor, 1),
            **({"dynamics": dict(self._dynamics)} if self._dynamics is not None else {}),
        }


class Sampler:
    """Own one injected monitor for the loaded media and feed the meter.

    The monitor decodes the file in a bounded background pass and ``sample``
    looks up the window covering the current playback position, so the meter
    stays in step with playback without a fragile real-time tap. Identity is the
    media path + chain + audio track + start offset; a change restarts it.
    """

    def __init__(self, meter: Meter, *, monitor_factory=None) -> None:
        self.meter = meter
        self._factory = monitor_factory
        self.monitor = None
        self._key: tuple[Any, ...] | None = None
        self.generation = 0
        self.stage: dict | None = None

    def ensure(self, path: object, chain: Iterable[Any] | None, *, offset: float = 0.0,
               audio_track_index: int = 0, stage: dict | None = None) -> bool:
        """Start (or keep) the monitor for this exact source; False if it cannot."""
        key = (str(path), tuple(chain or ()), int(audio_track_index), round(float(offset), 2))
        if key == self._key and self.monitor is not None:
            self.stage = stage
            return True
        self.stop()
        self.generation += 1
        self.meter.reset()  # a prior source/chain/track must never appear live
        if self._factory is None:
            from audio_monitor import AudioMonitor
            self._factory = AudioMonitor
        try:
            monitor = self._factory()
            reference = reference_chain(list(chain or []))
            monitor.start(path, list(chain or []), offset=offset,
                          audio_track_index=audio_track_index,
                          **({} if reference is None else {"reference": reference}))
        except (OSError, ValueError, RuntimeError):
            self.monitor, self._key = None, None
            return False
        self.monitor, self._key = monitor, key
        self.stage = stage
        return True

    def sample(self, position: object, now: float | None = None) -> bool:
        """Fold the window at ``position`` into the meter; False when there is none."""
        if (self.monitor is None or type(position) not in (int, float)
                or not 0 <= position < math.inf):
            return False
        try:
            source = hashlib.sha1(repr(self._key).encode()).hexdigest()[:12]
            fence = {"source": source, "position": round(float(position), 2),
                     "generation": self.generation}
            return self.meter.update(self.monitor.sample_at(float(position)), now,
                                     fence=fence, stage=self.stage)
        except (OSError, ValueError, OverflowError):
            return False

    def frames(self, position: float) -> list[list]:
        """Analysed windows from ``position`` on, one per ``FRAME_S``, for the page to play.

        Each is ``[l, r, peak_l, peak_r, clip, in_l, in_r, net_db, reduction_db|None]``.
        Stops at the first window not analysed yet: nothing is extrapolated.
        """
        series = getattr(self.monitor, "series", None)
        if series is None:
            return []
        meter = Meter(floor=self.meter._floor, clock=lambda: 0.0)
        out: list[list] = []
        try:
            samples = series(position, FRAME_S, FRAMES)
        except (OSError, ValueError, OverflowError):
            return []
        for index, sample in enumerate(samples):
            at = index * FRAME_S
            meter.update(sample, at, stage=self.stage)
            row = meter.payload(at)
            if row is None:  # nothing analysed yet: stop, never extrapolate
                break
            dyn = row.get("dynamics", {})
            out.append([row["l"], row["r"], row["peak_l"], row["peak_r"], int(row["clip"]),
                        dyn.get("in_l"), dyn.get("in_r"), dyn.get("net_gain_db"),
                        dyn.get("gain_reduction_db")])
        return out

    def stop(self) -> None:
        monitor, self.monitor, self._key = self.monitor, None, None
        if monitor is not None:
            try:
                monitor.stop()
            except (OSError, ValueError):
                pass


class Levels:
    """The host's one live meter: sampler lifecycle plus the published payload."""

    def __init__(self, *, monitor_factory=None, clock=time.monotonic) -> None:
        self.meter = Meter(clock=clock)
        self._sampler = Sampler(self.meter, monitor_factory=monitor_factory)

    @property
    def started(self) -> bool:
        return self._sampler.monitor is not None

    def start(self, path: object, chain: Iterable[Any] | None, *, offset: float = 0.0,
              audio_track_index: int = 0, stage: dict | None = None) -> bool:
        """Begin (or keep) metering this source; False when it cannot be metered."""
        return self._sampler.ensure(path, chain, offset=offset,
                                    audio_track_index=audio_track_index, stage=stage)

    def stop(self) -> None:
        self._sampler.stop()
        self.meter.reset()

    def payload(self, position: object, now: float | None = None) -> dict | None:
        """Publish only a measured window at the current position."""
        if not self._sampler.sample(position, now):
            self.meter.reset()  # a gap must not retain another position's peak or clip
        payload = self.meter.payload(now)
        # A payload survives only a numeric position; the check restates that for the type gate.
        if payload is not None and isinstance(position, (int, float)):
            payload["frames"] = self._sampler.frames(float(position))
            payload["frame_s"] = FRAME_S
        return payload

    def resting(self, now: float | None = None) -> dict | None:
        """The paused payload: the floor for a metered source, else None.

        The monitor and its analysed windows are kept, so resuming meters again
        from the same bounded pass.
        """
        return self.meter.payload(now) if self.meter.rest(now) else None


class SessionMeter:
    """The meter for the one loaded stream of a windowless receiver owner (#9441).

    Status is built on several threads while a LOAD or STOP retires the stream, so
    every access is locked; a meter is only ever read for the session it measured.
    """

    def __init__(self, levels_factory=Levels) -> None:
        self._factory = levels_factory
        self._levels: Levels | None = None
        self._session: object = None
        self._lock = threading.Lock()

    def start(self, path: object, session: object) -> None:
        """Meter ``path`` through the chain this session's encoder runs; never raises."""
        state, chain = getattr(session, "state", None), getattr(session, "audio_chain", None)
        if state is None or not isinstance(chain, list) or path is None:
            return
        try:
            offset, track = getattr(state, "offset", 0.0), getattr(state, "audio_track_index", 0)
            levels = self._factory()
            started = levels.start(path, list(chain),
                                   offset=offset if isinstance(offset, (int, float)) else 0.0,
                                   audio_track_index=track if type(track) is int and track >= 0 else 0,
                                   stage=compressor_stage(chain))
        except Exception:  # noqa: BLE001 - a meter is decoration: it must never refuse a LOAD
            error_log.log("Receiver level meter did not start", exc_info=True,
                          code="runtime.background_job_failed")
            return
        if started:
            with self._lock:
                previous, self._levels, self._session = self._levels, levels, session
            if previous is not None:
                previous.stop()

    def stop(self, session: object) -> None:
        with self._lock:
            if session is None or session is not self._session:
                return
            levels, self._levels, self._session = self._levels, None, None
        if levels is not None:
            levels.stop()

    def view(self, session: object, position: object, *, paused: bool) -> dict | None:
        with self._lock:
            if self._levels is None or session is not self._session:
                return None
            return self._levels.resting() if paused else self._levels.payload(position)


def status_payload(host: object, position: object) -> dict | None:
    """The ``levels`` status field for ``host`` (None when nothing is metered).

    Called from the status document builder, so it stays trivial and never
    raises: a host with no meter published ``null``, which the web pane shows as
    "metering unavailable" rather than a fake level.
    """
    levels = getattr(host, "_live_levels", None)
    if not isinstance(levels, Levels):
        return None
    tracker = getattr(host, "tracker", None)
    if getattr(tracker, "known", False) and not getattr(tracker, "playing", True):
        return levels.resting()  # paused: the room is silent, so the bars rest
    return levels.payload(position)
