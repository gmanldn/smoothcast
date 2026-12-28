"""Live master-output meters: bounded payload, peak-hold, clip, staleness (#5042)."""
import math
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

import live_levels


def _sample(left=None, right=None, peak=None):
    left = -60.0 if left is None else left
    right = -60.0 if right is None else right
    return SimpleNamespace(out_l=left, out_r=right,
                           out_peak=(max(left, right) if peak is None else peak))


def test_payload_is_bounded_and_rounded():
    meter = live_levels.Meter(clock=lambda: 0.0)
    assert meter.payload() is None                       # nothing analysed yet
    assert meter.update(_sample(-18.34, -17.96, peak=-3.14), now=0.0) is True
    assert meter.payload(now=0.1) == {"l": -18.3, "r": -18.0, "peak_l": -3.1, "peak_r": -3.1,
                                      "clip": False, "clip_l": False, "clip_r": False, "floor": -60.0}
    assert meter.update(None) is False                   # a missing window keeps the last good value
    assert meter.payload(now=0.2)["l"] == -18.3


def test_peak_holds_then_decays_to_the_level():
    meter = live_levels.Meter()
    meter.update(_sample(-30.0, -29.0, peak=-5.0), now=0.0)
    assert meter.payload(now=1.0)["peak_l"] == -5.0      # still holding
    decayed = meter.payload(now=2.0)                     # PEAK_HOLD_S elapsed
    assert decayed["peak_l"] == -30.0 and decayed["peak_r"] == -29.0


def test_clip_latches_then_clears():
    meter = live_levels.Meter()
    meter.update(_sample(-2.0, -2.0, peak=-0.5), now=0.0)
    assert meter.payload(now=0.0)["clip"] is True
    assert meter.payload(now=2.0)["clip"] is True        # still latched
    assert meter.payload(now=3.0)["clip"] is False       # cleared, still fresh


def test_clip_latches_per_channel_and_the_overall_flag_is_either():
    meter = live_levels.Meter()
    sample = _sample(-2.0, -20.0, peak=-0.5)
    sample.out_peak_l, sample.out_peak_r = -0.5, -20.0   # only the left channel reaches full scale
    meter.update(sample, now=0.0)
    hot = meter.payload(now=0.5)
    assert (hot["clip"], hot["clip_l"], hot["clip_r"]) == (True, True, False)
    quiet_left = _sample(-30.0, -3.0, peak=-0.2)
    quiet_left.out_peak_l, quiet_left.out_peak_r = -30.0, -0.2
    meter.update(quiet_left, now=1.0)                    # now right clips; left latch is still held
    both = meter.payload(now=1.5)
    assert (both["clip_l"], both["clip_r"]) == (True, True)
    late = meter.payload(now=3.0)                        # left hold (2.5 s) expired, right still latched
    assert (late["clip"], late["clip_l"], late["clip_r"]) == (True, False, True)
    meter.reset()
    meter.update(_sample(-30.0, -30.0, peak=-30.0), now=5.0)
    assert not any(meter.payload(now=5.1)[k] for k in ("clip", "clip_l", "clip_r"))


def test_stale_windows_are_not_a_live_level():
    meter = live_levels.Meter()
    meter.update(_sample(-12.0, -12.0), now=0.0)
    assert meter.payload(now=1.0) is not None
    assert meter.payload(now=3.5) is None                # > STALE_S


def test_values_clamp_and_reset_clears():
    meter = live_levels.Meter()
    meter.update(_sample(float("nan"), float("-inf"), peak=float("inf")), now=0.0)
    payload = meter.payload(now=0.0)
    assert payload["l"] == -60.0 and payload["r"] == -60.0 and payload["peak_l"] == 0.0
    meter.reset()
    assert meter.payload(now=0.0) is None


class _FakeMonitor:
    def __init__(self):
        self.started = []
        self.sample_calls = []
        self.sample = None
        self.stopped = False

    def start(self, path, chain, *, offset=0.0, audio_track_index=0, reference=None):
        self.started.append((str(path), tuple(chain), offset, audio_track_index))

    def sample_at(self, position):
        self.sample_calls.append(position)
        return self.sample

    def stop(self):
        self.stopped = True


def test_sampler_starts_once_per_identity_and_folds_samples():
    made: list[_FakeMonitor] = []

    def factory():
        monitor = _FakeMonitor()
        made.append(monitor)
        return monitor

    meter = live_levels.Meter()
    sampler = live_levels.Sampler(meter, monitor_factory=factory)
    assert sampler.ensure("/m/a.mkv", ["acompressor"], offset=0.0, audio_track_index=0) is True
    assert len(made) == 1
    assert sampler.ensure("/m/a.mkv", ["acompressor"], offset=0.0, audio_track_index=0) is True
    assert len(made) == 1                                # same identity: no restart
    made[0].sample = _sample(-20.0, -20.0)
    assert sampler.sample(4.5, now=0.0) is True
    assert made[0].sample_calls == [4.5]
    assert meter.payload(now=0.0)["l"] == -20.0
    assert sampler.ensure("/m/b.mkv", ["acompressor"]) is True
    assert made[0].stopped is True and len(made) == 2    # identity changed: restart


def test_status_payload_is_null_without_a_meter():
    assert live_levels.status_payload(SimpleNamespace(), 1.0) is None
    assert live_levels.status_payload(SimpleNamespace(_live_levels=None), 1.0) is None


def test_status_payload_samples_the_window_under_the_position():
    made: list[_FakeMonitor] = []

    def factory():
        monitor = _FakeMonitor()
        made.append(monitor)
        return monitor

    levels = live_levels.Levels(monitor_factory=factory)
    host = SimpleNamespace(_live_levels=levels)
    assert live_levels.status_payload(host, 1.0) is None        # nothing analysed yet
    assert levels.start("/m/a.mkv", []) is True
    made[0].sample = _sample(-14.0, -13.0, peak=-2.0)
    payload = live_levels.status_payload(host, 7.25)
    assert payload["l"] == -14.0 and payload["peak_l"] == -2.0
    assert made[0].sample_calls == [7.25]
    levels.stop()
    assert levels.started is False
    assert live_levels.status_payload(host, 8.0) is None


def test_host_monitor_hooks_drive_the_levels_component():
    import cast_host

    owner = next(cls for cls in vars(cast_host).values()
                 if isinstance(cls, type) and "_start_monitor" in vars(cls))
    made: list[_FakeMonitor] = []

    def factory():
        monitor = _FakeMonitor()
        made.append(monitor)
        return monitor

    host = SimpleNamespace(session=SimpleNamespace(state=SimpleNamespace(audio_track_index=1)),
                           _live_levels=live_levels.Levels(monitor_factory=factory))
    host._meter_track_index = owner._meter_track_index.__get__(host)
    owner._start_monitor(host, "/m/film.mkv", 42.0, ["acompressor"])
    assert made[0].started == [("/m/film.mkv", ("acompressor",), 42.0, 1)]
    owner._stop_monitor(host)
    assert made[0].stopped is True and host._live_levels is None
    owner._stop_monitor(host)                                   # safe when nothing runs


def test_sampler_without_monitor_or_position_is_a_no_op():
    sampler = live_levels.Sampler(live_levels.Meter(), monitor_factory=_FakeMonitor)
    assert sampler.sample(3.0) is False                  # never started
    assert sampler.sample(True) is False
    sampler.stop()                                       # safe with no monitor


def test_peak_hold_survives_quieter_windows_until_it_expires():
    meter = live_levels.Meter()
    meter.update(_sample(-30.0, -29.0, peak=-5.0), now=0.0)
    meter.update(_sample(-32.0, -31.0, peak=-20.0), now=0.5)     # quieter window: tick stays
    held = meter.payload(now=0.5)
    assert held["l"] == -32.0 and held["peak_l"] == -5.0 and held["peak_r"] == -5.0
    meter.update(_sample(-32.0, -31.0, peak=-2.0), now=1.0)      # louder window: tick rises, hold restarts
    assert meter.payload(now=2.4)["peak_l"] == -2.0
    meter.update(_sample(-32.0, -31.0, peak=-20.0), now=2.6)     # hold expired: tick follows the new window
    assert meter.payload(now=2.6)["peak_l"] == -20.0


def _paused_host(levels, playing):
    return SimpleNamespace(_live_levels=levels,
                           tracker=SimpleNamespace(known=True, playing=playing))


def test_pause_rests_at_the_floor_and_resume_meters_again():
    import cast_host

    owner = next(cls for cls in vars(cast_host).values()
                 if isinstance(cls, type) and "_start_monitor" in vars(cls))
    made: list[_FakeMonitor] = []

    def factory():
        monitor = _FakeMonitor()
        made.append(monitor)
        return monitor

    clock = [0.0]
    levels = live_levels.Levels(monitor_factory=factory, clock=lambda: clock[0])
    host = _paused_host(levels, True)
    levels.start("/m/a.mkv", [])
    made[0].sample = _sample(-2.0, -2.0, peak=-0.5)
    assert live_levels.status_payload(host, 5.0)["clip"] is True
    owner._stop_monitor(host, reset=False)                       # the pause hook
    host.tracker.playing = False
    clock[0] = 10.0                                              # a long pause never goes stale
    assert live_levels.status_payload(host, 5.0) == {
        "l": -60.0, "r": -60.0, "peak_l": -60.0, "peak_r": -60.0, "clip": False, "clip_l": False, "clip_r": False, "floor": -60.0}
    assert made[0].stopped is False and len(made[0].sample_calls) == 1   # kept, not sampled while paused
    host.tracker.playing = True                                  # resume: the same monitor meters again
    clock[0] = 20.0
    made[0].sample = _sample(-14.0, -13.0, peak=-9.0)
    assert live_levels.status_payload(host, 5.2)["l"] == -14.0
    assert len(made) == 1


def test_pause_never_invents_silence_for_an_unmetered_source():
    levels = live_levels.Levels(monitor_factory=_FakeMonitor)
    levels.start("/m/a.mkv", [])                                 # no window was ever analysed
    assert live_levels.status_payload(_paused_host(levels, False), 5.0) is None


def test_dynamics_are_aligned_measured_fields_not_invented_compressor_reduction():
    meter = live_levels.Meter()
    sample = _sample(-24, -18, peak=-6)
    sample.in_l, sample.in_r, sample.in_rms, sample.out_rms = -36, -30, -32, -20
    meter.update(sample, now=0)
    assert meter.payload(now=0)["dynamics"] == {
        "in_l": -36.0, "in_r": -30.0, "out_l": -24.0, "out_r": -18.0,
        "net_gain_db": 12.0,
        "capabilities": {"net_gain_db": True, "gain_reduction_db": False}}
    sample.out_rms = -40
    meter.update(sample, now=1)
    assert meter.payload(now=1)["dynamics"]["net_gain_db"] == -8.0
    assert meter.payload(now=5) is None
    meter.update(_sample(-20, -20), now=6)
    assert "dynamics" not in meter.payload(now=6)
    sample.in_l = float("nan")
    meter.update(sample, now=7)
    assert "dynamics" not in meter.payload(now=7)


def test_dynamics_and_output_never_survive_source_or_chain_change():
    levels = live_levels.Levels(monitor_factory=_FakeMonitor)
    assert levels.start("a.mkv", ["acompressor"])
    sample = _sample(-24, -18)
    sample.in_l, sample.in_r, sample.in_rms, sample.out_rms = -30, -30, -30, -20
    levels._sampler.monitor.sample = sample
    assert levels.payload(1, now=0)["dynamics"]["net_gain_db"] == 10
    assert levels.start("a.mkv", ["acompressor"])
    assert levels.payload(1, now=0)["dynamics"]["net_gain_db"] == 10
    assert levels.start("a.mkv", ["volume=3dB"])
    assert levels.payload(1, now=0.1) is None
    assert levels.resting(now=0.1) is None
    levels._sampler.monitor.sample = sample
    assert levels.payload(1, now=1)["dynamics"]["net_gain_db"] == 10
    assert "dynamics" not in levels.resting(now=2)
    assert levels.start("b.mkv", [])
    assert levels.payload(1, now=2.1) is None
    levels._sampler.monitor.sample = sample
    assert levels.payload(1, now=3) is not None
    assert levels.start("c.mkv", [])
    # Paused right after the change, before any new window: no invented silence.
    assert levels.resting(now=3.1) is None


def test_held_peak_does_not_refresh_clip_latch_on_quiet_windows():
    meter = live_levels.Meter()
    meter.update(_sample(-3, -3, peak=-0.5), now=0)
    meter.update(_sample(-24, -24, peak=-20), now=1)
    assert meter.payload(now=1)["clip"]
    meter.update(_sample(-24, -24, peak=-20), now=2.6)
    assert not meter.payload(now=2.6)["clip"]


def test_gain_reduction_is_compressor_attenuation_only_and_needs_a_declared_stage():
    meter = live_levels.Meter()
    sample = _sample(-24, -24)
    sample.in_l, sample.in_r, sample.in_rms, sample.out_rms = -20, -20, -20, -17
    # 6 dB makeup + 2 dB output gain, net +3 dB => the compressor removed 5 dB.
    meter.update(sample, now=0, stage={"makeup_db": 6, "output_gain_db": 2})
    dyn = meter.payload(now=0)["dynamics"]
    assert dyn["gain_reduction_db"] == 5.0 and dyn["net_gain_db"] == 3.0
    assert dyn["capabilities"] == {"net_gain_db": True, "gain_reduction_db": True}
    meter.update(sample, now=1)                       # no stage declared: never invented
    dyn = meter.payload(now=1)["dynamics"]
    assert "gain_reduction_db" not in dyn and dyn["capabilities"]["gain_reduction_db"] is False
    meter.update(sample, now=2, stage={"makeup_db": "x", "output_gain_db": 0})
    assert "gain_reduction_db" not in meter.payload(now=2)["dynamics"]
    meter.update(sample, now=3, stage={"makeup_db": 0, "output_gain_db": 0})
    assert meter.payload(now=3)["dynamics"]["gain_reduction_db"] == 0.0  # never negative


def test_dynamics_carry_source_position_and_generation_fences():
    levels = live_levels.Levels(monitor_factory=_FakeMonitor)
    assert levels.start("a.mkv", ["acompressor"], stage={"makeup_db": 0, "output_gain_db": 0})
    sample = _sample(-24, -18)
    sample.in_l, sample.in_r, sample.in_rms, sample.out_rms = -30, -30, -30, -34
    levels._sampler.monitor.sample = sample
    first = levels.payload(1.234, now=0)["dynamics"]
    assert first["gain_reduction_db"] == 4.0 and first["position"] == 1.23
    assert levels.start("a.mkv", ["acompressor"])      # same source keeps the generation
    assert levels.payload(2, now=0.1)["dynamics"]["generation"] == first["generation"]
    assert levels.start("b.mkv", ["acompressor"])
    levels._sampler.monitor.sample = sample
    second = levels.payload(2, now=1)["dynamics"]
    assert second["generation"] == first["generation"] + 1 and second["source"] != first["source"]
    assert "gain_reduction_db" not in second           # new source declared no stage


def test_stage_is_declared_only_for_compressor_only_chains():
    stage = live_levels.compressor_stage(
        ["acompressor=threshold=-24.0dB:ratio=3.00:makeup=2.000:mix=1.00", "volume=3.0dB",
         "alimiter=limit=0.89:level=disabled"])
    assert round(stage["makeup_db"], 1) == 6.0 and stage["output_gain_db"] == 3.0
    assert live_levels.compressor_stage(["aformat=sample_fmts=dbl", "acompressor=makeup=2.000", "volume=3.0dB"]) == stage
    assert live_levels.compressor_stage([]) is None
    assert live_levels.compressor_stage("acompressor") is None
    assert live_levels.compressor_stage(["acompressor=ratio=2", "equalizer=f=1000:g=3"]) is None
    assert live_levels.compressor_stage(["mcompand='x'", "alimiter=limit=0.95"]) is None
    assert live_levels.compressor_stage(["acompressor=ratio=2", "acompressor=ratio=2"]) is None
    assert live_levels.compressor_stage(["acompressor=makeup=bad"]) is None


def test_host_declares_the_stage_for_the_monitor_it_starts():
    import cast_host

    owner = next(cls for cls in vars(cast_host).values()
                 if isinstance(cls, type) and "_start_monitor" in vars(cls))
    host = SimpleNamespace(session=SimpleNamespace(state=SimpleNamespace(audio_track_index=0)),
                           _live_levels=live_levels.Levels(monitor_factory=_FakeMonitor))
    host._meter_track_index = owner._meter_track_index.__get__(host)
    owner._start_monitor(host, "/m/a.mkv", 0.0, ["acompressor=makeup=2.0"])
    assert round(host._live_levels._sampler.stage["makeup_db"], 1) == 6.0
    owner._start_monitor(host, "/m/b.mkv", 0.0, ["mcompand='x'"])
    assert host._live_levels._sampler.stage is None


def test_peak_ticks_are_measured_per_channel_with_independent_holds():
    from audio_monitor import LevelSample
    meter = live_levels.Meter()
    win = LevelSample(in_rms=-20, out_rms=-20, in_peak=-3, out_peak=-3, in_l=-20, in_r=-20,
                      out_l=-24, out_r=-26, out_peak_l=-3.0, out_peak_r=-18.0)
    meter.update(win, now=0.0)
    payload = meter.payload(now=0.1)
    assert (payload["peak_l"], payload["peak_r"]) == (-3.0, -18.0)   # not one shared max
    quiet = LevelSample(in_rms=-20, out_rms=-20, in_peak=-9, out_peak=-9, in_l=-20, in_r=-20,
                        out_l=-24, out_r=-26, out_peak_l=-30.0, out_peak_r=-9.0)
    meter.update(quiet, now=0.5)
    assert (meter.payload(now=0.6)["peak_l"], meter.payload(now=0.6)["peak_r"]) == (-3.0, -9.0)
    assert meter.payload(now=2.0)["peak_l"] == -24.0       # L hold (t=0) expired
    assert meter.payload(now=2.0)["peak_r"] == -9.0        # R hold restarted at t=0.5
    assert meter.payload(now=0.6)["clip"] is False


def test_unanalysed_seek_withdraws_old_meter_and_latches_until_fresh_window():
    levels = live_levels.Levels(monitor_factory=_FakeMonitor)
    assert levels.start("fixture.mkv", [])
    monitor = levels._sampler.monitor
    monitor.sample = _sample(-3, -4, peak=-0.1)
    assert levels.payload(1, now=0)["clip"] is True
    monitor.sample = None
    assert levels.payload(90, now=0.1) is None
    assert levels.resting(now=0.2) is None
    monitor.sample = _sample(-40, -50, peak=-20)
    fresh = levels.payload(90, now=0.3)
    assert (fresh["l"], fresh["r"], fresh["peak_l"], fresh["clip"]) == (-40, -50, -20, False)
    assert monitor.sample_calls == [1, 90, 90]


def test_invalid_playhead_never_samples_or_republishes_old_window():
    levels = live_levels.Levels(monitor_factory=_FakeMonitor)
    assert levels.start("fixture.mkv", [])
    monitor = levels._sampler.monitor
    monitor.sample = _sample(-8, -9)
    for invalid in (None, True, "2", -1, float("nan"), float("inf"), float("-inf"), 10**400):
        assert levels.payload(2, now=0)["l"] == -8
        calls = monitor.sample_calls.copy()
        assert levels.payload(invalid, now=0.1) is None
        assert monitor.sample_calls == calls
    assert levels.payload(3, now=0.2)["l"] == -8


def test_frames_stop_at_an_unanalysed_first_window():
    sampler = live_levels.Sampler(live_levels.Meter())
    sampler.monitor = SimpleNamespace(series=lambda *_args: [None, _sample(-12.0, -12.0, -6.0)])

    assert sampler.frames(0.0) == []


def test_the_meter_rises_at_once_holds_and_falls_as_its_constants_say():
    """#9395: step, impulse and decay, against the constants rather than copied numbers."""
    meter, floor, step = live_levels.Meter(), live_levels.FLOOR_DB, live_levels.FRAME_S
    meter.update(_sample(), now=0.0)
    loud = _sample(-12.0, -18.0)
    loud.out_peak_l, loud.out_peak_r = -12.0, -18.0
    meter.update(loud, now=step)                                        # step: no slow rise
    row = meter.payload(now=step)
    assert (row["l"], row["r"], row["peak_l"], row["peak_r"]) == (-12.0, -18.0, -12.0, -18.0)
    frames = round(live_levels.PEAK_HOLD_S / step)
    ticks = []
    for n in range(2, frames + 4):                                      # one loud window, then silence
        meter.update(_sample(), now=n * step)
        row = meter.payload(now=n * step)
        assert (row["l"], row["r"]) == (floor, floor)                   # the bar itself does not linger
        ticks.append(row["peak_l"])
    assert ticks == sorted(ticks, reverse=True) and set(ticks) == {-12.0, floor}
    assert ticks.count(-12.0) * step == pytest.approx(live_levels.PEAK_HOLD_S, abs=2 * step)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("right, expected", [("c0", (-18.0, -21.0)), ("0", None)])
def test_real_ffmpeg_reads_a_known_tone_within_half_a_decibel(tmp_path, right, expected):
    """#9395: a 1 kHz sine at -18 dBFS peak is -21 dBFS RMS; a left-only one leaves right at rest."""
    import audio_monitor

    tone = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc=0.125893*sin(2*PI*1000*t):s=48000:d=2",
                    "-af", f"pan=stereo|c0=c0|c1={right if right != '0' else '0*c0'}",
                    str(tone)], check=True, timeout=60)
    monitor = audio_monitor.AudioMonitor()
    try:
        monitor.start(tone, [])
        deadline = time.monotonic() + 30
        while monitor.analyzed_until < 1.0 and time.monotonic() < deadline:
            time.sleep(0.05)
        sample = monitor.sample_at(0.5)
    finally:
        monitor.stop()
    assert sample is not None, monitor.stderr_tail()
    meter = live_levels.Meter()
    meter.update(sample, now=0.0)
    row = meter.payload(now=0.0)
    assert (row["peak_l"], row["l"]) == pytest.approx((-18.0, -21.0), abs=0.5)
    floor = live_levels.FLOOR_DB
    assert (row["peak_r"], row["r"]) == (pytest.approx(expected, abs=0.5) if expected else (floor, floor))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("right", ["c0", "-1*c0"], ids=["in-phase", "opposite-phase"])
def test_real_pink_noise_reads_its_true_level_whatever_the_phase(tmp_path, right):
    """#9404: opposite-phase channels cancel when mixed to mono; each meter must still show its own."""
    import audio_monitor

    noise = tmp_path / "pink.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "anoisesrc=color=pink:seed=9404:sample_rate=48000:duration=4:amplitude=0.5",
                    "-af", f"pan=stereo|c0=c0|c1={right}", str(noise)], check=True, timeout=60)
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(noise), "-af",
                          "astats=measure_overall=none:measure_perchannel=RMS_level", "-f", "null", "-"],
                         capture_output=True, text=True, check=True, timeout=60).stderr
    whole = [float(line.rsplit(" ", 1)[1]) for line in log.splitlines() if "RMS level dB" in line]
    monitor = audio_monitor.AudioMonitor()
    try:
        monitor.start(noise, [])
        deadline = time.monotonic() + 30
        while monitor.analyzed_until < 3.5 and time.monotonic() < deadline:
            time.sleep(0.05)
        samples = [monitor.sample_at(at / 10) for at in range(5, 35)]
    finally:
        monitor.stop()
    assert all(samples), monitor.stderr_tail()
    # Noise wanders from window to window, so its average power is compared, not one reading.
    for channel, expected in zip(("out_l", "out_r"), whole, strict=True):
        power = sum(10 ** (getattr(sample, channel) / 10) for sample in samples) / len(samples)
        assert 10 * math.log10(power) == pytest.approx(expected, abs=0.5), channel
    assert [sample.out_l for sample in samples] == pytest.approx([sample.out_r for sample in samples], abs=0.1)
