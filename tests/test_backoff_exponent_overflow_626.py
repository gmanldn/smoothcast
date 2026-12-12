"""Exponential back-off must stay at its cap after thousands of failures, not raise OverflowError (#626)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import ha_mqtt
import portal_service


def test_restart_backoff_holds_its_cap_after_many_consecutive_failures():
    policy = portal_service.RestartBackoff(clock=lambda: 0.0)
    delays = [policy.failed() for _ in range(1500)]
    assert delays[-1] == 300.0
    assert max(delays) == 300.0


def test_ha_mqtt_backoff_holds_its_cap_after_many_reconnects():
    backoff = ha_mqtt.Backoff()
    delays = [backoff.next() for _ in range(1500)]
    assert delays[-1] == 60.0
    assert delays[:3] == [1.0, 2.0, 4.0]
