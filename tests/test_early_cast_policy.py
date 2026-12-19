import pytest

from early_cast_policy import CAP_BYTES, FLOOR_BYTES, MIB, decide

SIZE = 2000 * MIB
BR = 8_000_000  # bits/s -> 1 MB/s playback


@pytest.mark.parametrize("received,rate,reason,start", [
    (FLOOR_BYTES - 1, 50e6, "below_floor", False),
    (FLOOR_BYTES, None, "no_rate", False),
    (FLOOR_BYTES, 0, "no_rate", False),
    (FLOOR_BYTES, float("nan"), "no_rate", False),
    (FLOOR_BYTES, 20e6, "ok", True),            # fast LAN: start at the floor
    (FLOOR_BYTES, 0.5e6, "too_slow", False),    # slower than playback: wait
    (CAP_BYTES, 0.5e6, "too_slow", False),      # cap cannot justify inevitable starvation
    (CAP_BYTES, None, "no_rate", False),
    (CAP_BYTES, float("inf"), "no_rate", False),
    (CAP_BYTES, 1.1e6, "ok", True),             # relaxed margin, still sustainable
    (SIZE, 1e6, "complete", False),
])
def test_table(received, rate, reason, start):
    d = decide(received, SIZE, rate, BR)
    assert (d.start, d.reason) == (start, reason)


def test_small_file_floor_is_clamped_to_size():
    assert decide(MIB, 2 * MIB, 5e6, BR).start


def test_unknown_bitrate_uses_conservative_default():
    assert decide(FLOOR_BYTES, SIZE, 20e6).start
    assert not decide(FLOOR_BYTES, SIZE, 0.4e6).start


def test_garbage_is_invalid_not_a_crash():
    assert decide("x", SIZE, 1e6).reason == "invalid"  # type: ignore[arg-type]
    assert decide(1, 0, 1e6).reason == "invalid"
    assert decide(-1, 10, 1e6).reason == "invalid"


def test_rate_equal_to_playback_needs_margin():
    # transfer exactly as fast as playback, with 1.5x safety, still too slow at the floor
    assert not decide(FLOOR_BYTES, SIZE, 1e6, BR).start

@pytest.mark.parametrize("rate", [float("inf"), float("-inf"), float("nan"), True, 10**400])
def test_unusable_rate_never_admits_partial_media(rate):
    assert decide(CAP_BYTES, SIZE, rate, BR).reason == "no_rate"


@pytest.mark.parametrize("bitrate", [float("inf"), float("nan"), -1, True, 10**400])
def test_unusable_bitrate_uses_conservative_default(bitrate):
    assert not decide(CAP_BYTES, SIZE, 0.5e6, bitrate).start
    assert decide(CAP_BYTES, SIZE, 2e6, bitrate).start


def test_slow_upload_starts_only_when_remaining_transfer_fits_playback():
    # At half playback speed, at least half the bytes must be present.
    assert not decide(SIZE // 2 - 1, SIZE, 0.5e6, BR).start
    assert decide(SIZE // 2, SIZE, 0.5e6, BR).start
    assert decide(SIZE, SIZE, None, BR).reason == "complete"


def test_soft_cap_relaxes_margin_without_bypassing_sustainability():
    assert not decide(CAP_BYTES - 1, SIZE, 1.1e6, BR).start
    assert decide(CAP_BYTES, SIZE, 1.1e6, BR).start
