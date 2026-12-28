"""Pure transfer runway arithmetic; no devices or network."""
import pytest

from stream_runway import finite_deficit_bytes


def forecast(size=4_000_000_000, rate=8_000_000, source=4_000_000,
             target=100_000_000, warm=True):
    return finite_deficit_bytes(size, rate, source_bps=source,
                                target_bps=target, warm=warm)


@pytest.mark.parametrize("source,target,expected", [
    (4_000_000, 100_000_000, 2_000_000_000),
    (100_000_000, 4_000_000, 2_000_000_000),
    (8_000_000, 100_000_000, 0),
    (100_000_000, 100_000_000, 0),
    (2_000_000, 4_000_000, 3_000_000_000),
])
def test_measured_bottleneck(source, target, expected):
    assert forecast(source=source, target=target) == expected


@pytest.mark.parametrize("kwargs", [
    {"size": 0}, {"rate": 0}, {"source": 0}, {"target": 0},
    {"warm": False}, {"warm": 1}, {"size": -1}, {"rate": True},
    {"source": 2**63}, {"target": float("nan")},
])
def test_unproven_evidence_is_unknown(kwargs):
    assert forecast(**kwargs) is None


def test_round_up_without_float_loss():
    assert forecast(size=10, rate=3, source=2, target=3) == 4
    assert forecast(size=2**63-1, rate=2, source=1, target=2) == 2**62


def test_shortfall_covers_entire_constant_rate_session():
    for size in (1, 10, 1000, 2**63-1):
        for rate in (2, 3, 100):
            for available in range(1, rate + 1):
                initial = forecast(size=size, rate=rate, source=available, target=rate)
                assert 0 <= initial <= size
                assert initial * rate + size * available >= size * rate
                if initial:
                    assert (initial - 1) * rate + size * available < size * rate
