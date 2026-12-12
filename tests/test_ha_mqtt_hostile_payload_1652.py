"""A hostile MQTT command payload is rejected, never raises into the broker loop (#1652)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import ha_mqtt as ha

ROOMS = [{"name": "Kitchen", "state": "idle", "volume": 0}]
TOPIC = ha.topics("node", "Kitchen")["cmd"]


@pytest.mark.parametrize("payload", ["[" * 100000, '{"a":' * 100000, "[" * 100000 + "]" * 100000])
def test_deeply_nested_payload_is_an_unknown_command_not_a_recursion_error(payload):
    result = ha.handle_command(TOPIC, payload, "node", ROOMS, True)
    assert result == {"ok": False, "reason": "unknown_command"}
