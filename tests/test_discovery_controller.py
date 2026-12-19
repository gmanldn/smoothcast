"""Receiver targeting on the windowless host (#691, #2007); no GTK.

The desktop DeviceDiscoveryController (scan badges, status polling, the owned-clock
estimator) was retired with the window. Where its tests have a GTK-free owner they are
ported there, never weakened:

* scan failure keeps the last rows: ``test_headless_discovery.py::test_failed_scan_keeps_last_rows_and_never_raises``
* stale, late and replaced status never end an item; a poll failure needs consecutive misses;
  pushed status is never polled alongside: ``test_receiver_watch.py`` (stale, switching items,
  drop needs consecutive reads, push only confirms)
* volume refused without RenderingControl: ``test_dlna_receiver_port.py::test_volume_is_refused_without_rendering_control``
* receiver host resolution and the volume gate: below (``HeadlessHost``)

Dropped with no daemon equivalent (reported for owner sign-off): discarding an in-flight status
after a stop from this app (``command_trace.receiver_mutation_after`` has no caller now) and the
host-side owned-HLS clock estimator (the browser projects position, tests/test_playhead_projection.py).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import cast_host


@pytest.fixture()
def host(monkeypatch):
    import ui_async
    import task_runtime
    monkeypatch.setattr(ui_async, "_dispatcher", None)  # restored after the test
    # HeadlessHost() installs a never-pumped owner dispatcher on the process-wide task runtime and
    # ui_async work domains; restore both so later tests' results are not queued forever.
    monkeypatch.setattr(task_runtime.shared(), "_deliver", task_runtime.shared()._deliver)
    monkeypatch.setattr(ui_async.Async, "_domains", ui_async.Async._domains)
    monkeypatch.setattr("config_persistence.save_config", lambda cfg: None)

    def make(device="TV", renderers=None, devices=None, cfg=None):
        full = {"device": device, "recents": [], "keep_streaming": False, "subs": "off",
                "autonext": True, "loop": False, "loop_all": False, **(cfg or {})}
        built = cast_host.HeadlessHost(sink=cast_host.RecordingSink(), cfg=full)
        built._dlna_by_key = renderers or {}
        built.devices = devices or []
        return built

    return make


def test_device_host_resolution_order(host):
    built = host(renderers={"R": SimpleNamespace(host="10.0.0.5")},
                 cfg={"cast_targets": ["192.168.1.9"]}, devices=[SimpleNamespace(name="Den", host="10.0.0.7")])
    assert built._device_host("R") == "10.0.0.5"
    assert built._device_host("192.168.1.9") == "192.168.1.9"
    assert built._device_host("Den") == "10.0.0.7"


def test_the_selected_receiver_is_the_configured_device(host):
    built = host(device="DLNA · A", renderers={"DLNA · A": SimpleNamespace(host="h")})
    assert built._device() == "DLNA · A"
    assert built._dlna_renderer().host == "h"
    assert built._dlna_renderer("Other") is None


def test_volume_needs_rendering_control_on_dlna_only(host):
    assert host(device="TV")._volume_control_available() is True
    quiet = host(device="DLNA · A", renderers={"DLNA · A": SimpleNamespace(host="h")})
    assert quiet._volume_control_available() is False
    loud = host(device="DLNA · A", renderers={
        "DLNA · A": SimpleNamespace(host="h", supports_rendering_control=True)})
    assert loud._volume_control_available() is True
