"""Huge or infinite JSON numbers in request, MQTT or sample input must degrade, not raise OverflowError."""
from __future__ import annotations

import json

import pytest

import ha_mqtt
import settings_catalog
import signal_meter_log
import slider_accessibility
import speech_enhance

HOSTILE = ["1" + "0" * 400, "-1" + "0" * 400, "1e999"]
ROOMS = [{"name": "R", "id": "x", "receivers": ["a"]}]


def _mqtt(raw):
    topic = ha_mqtt.topics("n", "R")["cmd"]
    result = ha_mqtt.handle_command(topic, '{"command":"volume_set","value":%s}' % raw, "n", ROOMS, True)
    assert result["ok"] is False


def _setting(raw):
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting("picture_brightness", json.loads(raw))


CASES = {
    "ha_mqtt.handle_command": _mqtt,
    "settings_catalog.validate_host_setting": _setting,
    "signal_meter_log._db": lambda raw: signal_meter_log._db(json.loads(raw)),
    "speech_enhance._num": lambda raw: speech_enhance._num(json.loads(raw), 0, 1, 0),
    "slider_accessibility._finite": lambda raw: slider_accessibility._finite(json.loads(raw)),
}


@pytest.mark.parametrize("raw", HOSTILE)
@pytest.mark.parametrize("name", sorted(CASES))
def test_huge_or_infinite_numbers_degrade(name, raw):
    try:
        CASES[name](raw)
    except OverflowError:
        pytest.fail(f"{name} raised OverflowError for {raw[:6]}")
