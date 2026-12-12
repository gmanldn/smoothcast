"""GTK-free receiver-control overload and callback ownership regressions."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

import cast_av


class _Recorder:
    def __init__(self):
        self.calls = []

    def run(self, work, **kwargs):
        self.calls.append(kwargs)


def _window(renderer):
    mute = SimpleNamespace(get_active=lambda: True, set_active=lambda _v: None,
                           set_icon_name=lambda _n: None)
    return SimpleNamespace(
        _volume_job=None, _volume_target="TV", device_state="ONLINE", _closing=False, _syncing=False,
        device_info={}, mute_button=mute, volume_scale=SimpleNamespace(get_value=lambda: 40),
        _device=lambda: "TV", _dlna_renderer=lambda _d: renderer, _volume_control_available=lambda: True,
        _reject_volume=mock.Mock(), toast=mock.Mock(), _apply_volume_icon=mock.Mock())


@pytest.mark.parametrize("renderer", [object(), None], ids=["dlna", "cast"])
@pytest.mark.parametrize("action", ["volume", "mute"])
def test_volume_and_mute_work_run_in_the_transport_domain(monkeypatch, renderer, action):
    """Receiver control must not share a queue with preview work, or a slow preview stalls the volume."""
    recorder = _Recorder()
    monkeypatch.setattr(cast_av, "Async", recorder)
    controller = cast_av.AvController(_window(renderer))
    if action == "volume":
        controller._commit_volume()
    else:
        controller._on_mute(controller.w.mute_button)
    assert [call.get("domain") for call in recorder.calls] == ["transport"]
