"""An exhausted discovery budget after a failed passive scan raises the coded CastError (#3872)."""
import pytest

import castctl
from cast_contract import CastError


def test_scan_budget_expired_after_failed_passive_scan_is_coded(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(castctl.time, "monotonic", lambda: clock[0])

    def failing_scan(timeout):
        clock[0] += timeout + 1  # the failed scan consumed the whole budget
        raise OSError("multicast unavailable")

    monkeypatch.setattr(castctl, "_passive_cast_scan", failing_scan)
    monkeypatch.setattr(castctl, "_catt_scan", lambda timeout: pytest.fail("no budget left"))

    with pytest.raises(CastError, match="budget expired") as caught:
        castctl.CattBackend().scan(timeout=5)

    assert caught.value.code == "discovery.failed"
