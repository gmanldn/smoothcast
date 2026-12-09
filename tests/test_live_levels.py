"""Live master-output meters: bounded payload, peak-hold, clip, staleness (#5042)."""
from types import SimpleNamespace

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
                                      "clip": False, "floor": -60.0}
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

    def start(self, path, chain, *, offset=0.0, audio_track_index=0):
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


def test_sampler_without_monitor_or_position_is_a_no_op():
    sampler = live_levels.Sampler(live_levels.Meter(), monitor_factory=_FakeMonitor)
    assert sampler.sample(3.0) is False                  # never started
    assert sampler.sample(True) is False
    sampler.stop()                                       # safe with no monitor
