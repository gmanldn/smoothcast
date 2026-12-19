"""Pure virtual timing tests: no sockets, sleeps or real receivers."""
import pytest

from dlna_test_jitter import SoapJitter


def test_default_zero_and_unknown_actions_are_unjittered():
    assert SoapJitter().next_delay("Play") == 0
    assert SoapJitter(42, 50).next_delay("Unknown") == 0


def test_seeded_delays_are_bounded_replayable_and_poll_independent():
    plain = SoapJitter(42, 20)
    noisy = SoapJitter(42, 20)
    expected = [plain.next_delay("Play") for _ in range(40)]
    actual = []
    for _ in range(40):
        noisy.next_delay("GetTransportInfo")
        noisy.next_delay("GetPositionInfo")
        actual.append(noisy.next_delay("Play"))
    assert actual == expected
    assert all(0 <= delay <= 0.020 for delay in actual)
    assert len(set(actual)) > 1
    different = SoapJitter(43, 20)
    assert [different.next_delay("Play") for _ in range(40)] != expected


@pytest.mark.parametrize("seed,maximum", [
    (-1, 20), (2**64, 20), (True, 20), (1, -1), (1, 51), (1, 1.5),
])
def test_invalid_timing_configuration_refused(seed, maximum):
    with pytest.raises(ValueError):
        SoapJitter(seed, maximum)
