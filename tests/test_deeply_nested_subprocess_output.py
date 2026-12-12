"""Deeply nested JSON from a helper process or MQTT peer is bad input, never a RecursionError."""
from __future__ import annotations

import subprocess

import pytest

DEEP = "[" * 200_000


def _done(stdout):
    return subprocess.CompletedProcess([], 0, stdout, "")


def test_castctl_scan_reports_invalid_output(monkeypatch):
    import castctl
    monkeypatch.setattr(castctl, "_run", lambda *a, **k: _done(DEEP))
    with pytest.raises(castctl.CastError):
        castctl._catt_scan()


def test_castctl_info_is_none_for_unreadable_output(monkeypatch):
    import castctl
    monkeypatch.setattr(castctl, "_run", lambda *a, **k: _done(DEEP))
    monkeypatch.setattr(castctl, "_info_failed", lambda *a, **k: None)
    assert castctl._catt_info("Kitchen") is None


def test_network_routes_nested_ip_output_has_no_interface_name():
    import network_routes
    name = network_routes.interface_name(
        "192.168.1.9", "192.168.1.2", os_name="Linux", run=lambda *a, **k: _done(DEEP))
    assert name is None


def test_ha_mqtt_nested_command_payload_is_an_unknown_command():
    import ha_mqtt
    room = {"name": "Kitchen"}
    topic = ha_mqtt.topics("node", "Kitchen")["cmd"]
    assert ha_mqtt.handle_command(topic, DEEP, "node", [room], True) == {
        "ok": False, "reason": "unknown_command"}
