"""A huge integer volume request is invalid, not an OverflowError from float() (#2563)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import volume_ceiling


def test_huge_integer_request_is_invalid_not_an_overflow():
    guard = volume_ceiling.Guard()
    assert guard.decide("r", "a", "guest", 10 ** 400, None, 0.0) == (None, "Invalid volume.")
    assert guard.decide("r", "a", "host", -(10 ** 400), None, 0.0) == (None, "Invalid volume.")
