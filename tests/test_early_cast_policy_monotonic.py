"""Monotonicity guards for the early-cast admission policy (#768).

Example tables cannot show that the policy is *sane* everywhere: a faster upload, a lower
bitrate or more received bytes must never turn an admit into a refusal, and nothing may ever
start a finished or head-less transfer. Seeded sampling keeps failures reproducible.
"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_cast_policy import CAP_BYTES, FLOOR_BYTES, MIB, decide  # noqa: E402

SIZES = (1, 10, 10 * MIB, 500 * MIB, 10 ** 10)


def _samples(n=60000):
    rng = random.Random(768)
    for _ in range(n):
        size = rng.choice(SIZES)
        received = rng.randint(0, size)
        rate = rng.choice([None, 0, .5, 1e3, 1e6, 1e8, rng.random() * 1e8])
        bitrate = rng.choice([None, 1e6, 8e6, 2e8, rng.random() * 1e8])
        yield received, size, rate, bitrate


def test_never_starts_a_finished_or_headless_transfer():
    for received, size, rate, bitrate in _samples():
        if decide(received, size, rate, bitrate).start:
            assert received < size, (received, size)
            assert received >= min(FLOOR_BYTES, size // 2), (received, size)


def test_a_faster_upload_or_lower_bitrate_or_more_received_never_withdraws_an_admit():
    for received, size, rate, bitrate in _samples():
        if not decide(received, size, rate, bitrate).start:
            continue
        assert decide(received, size, rate * 2, bitrate).start, ("rate", received, size, rate, bitrate)
        if bitrate:
            assert decide(received, size, rate, bitrate / 2).start, ("bitrate", received, size, rate, bitrate)
        if received + 1 < size:
            assert decide(received + 1, size, rate, bitrate).start, ("received", received, size, rate, bitrate)


def test_crossing_the_soft_cap_or_the_floor_never_withdraws_an_admit():
    rng = random.Random(7)
    for boundary in (FLOOR_BYTES, CAP_BYTES):
        for size in (2 * boundary, 4 * boundary, 100 * boundary):
            for bitrate in (None, 1e6, 8e6, 40e6):
                need = ((size - boundary) / size) * ((bitrate or 8e6) / 8.0)
                # rates hugging the required rate (x1.0 .. x2.0) are where a margin step would show
                for rate in (1e6, 1e8, *(need * k / 20 for k in range(20, 41))):
                    for received in range(boundary - 3, boundary + 3):
                        if decide(received, size, rate, bitrate).start:
                            assert decide(received + 1, size, rate, bitrate).start, (received, size, rate, bitrate)
