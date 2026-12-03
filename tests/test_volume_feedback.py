"""Acknowledged volume feedback without importing GTK or contacting receivers."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_av  # noqa: E402


_ACTIVE: list = []


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    while _ACTIVE:
        _ACTIVE.pop().stop()


def window(*, renderer=None):
    jobs = []
    patches = {
        "Async": SimpleNamespace(
            run=lambda work, done=None, failed=None, **kwargs:
                jobs.append((work, done, failed, kwargs)),
        ),
        "castctl": SimpleNamespace(volume=mock.Mock(return_value=(True, ""))),
        "dlna": SimpleNamespace(volume=mock.Mock(return_value=None)),
    }
    for name, fake in patches.items():
        patcher = mock.patch.object(cast_av, name, fake)
        patcher.start()
        _ACTIVE.append(patcher)

    class Window:
        def __init__(self):
            self._volume_job = object()
            self._volume_target = "TV A"
            self.device = "TV A"
            self.device_state = "PLAYING"
            self._closing = False
            self.volume_scale = SimpleNamespace(get_value=lambda: 74)
            self._renderer = renderer
            self.toast = mock.Mock()
            self._reject_volume = mock.Mock()

        def _device(self):
            return self.device

        def _dlna_renderer(self, _device):
            return self._renderer

        def _volume_control_available(self):
            return True

    win = Window()
    return cast_av.AvController(win), win, jobs


def test_cast_volume_shows_feedback_only_after_acknowledgement():
    host, win, jobs = window()
    assert host._commit_volume() is False
    assert win.toast.call_count == 0
    work, done, _failed, options = jobs[0]
    assert options["domain"] == "transport"
    assert options["valid"]()
    assert work() == (True, "")
    done((True, ""))
    win.toast.assert_called_once_with("Volume 74%")
    win._reject_volume.assert_not_called()


def test_rejected_volume_never_shows_success_feedback():
    host, win, jobs = window()
    host._commit_volume()
    _work, done, _failed, _options = jobs[0]
    done((False, "receiver refused"))
    win._reject_volume.assert_called_once_with("receiver refused")
    win.toast.assert_not_called()


def test_stale_receiver_or_superseded_value_drops_volume_feedback():
    host, win, jobs = window()
    host._commit_volume()
    _work, done, _failed, options = jobs[0]
    win.device = "TV B"
    assert options["valid"]() is False
    done((True, ""))
    win.toast.assert_not_called()

    win.device = "TV A"
    win.volume_scale.get_value = lambda: 55
    done((True, ""))
    win.toast.assert_not_called()


def test_dlna_volume_feedback_uses_transport_acknowledgement():
    host, win, jobs = window(renderer=object())
    host._commit_volume()
    work, done, _failed, options = jobs[0]
    assert options["domain"] == "transport"
    assert options["valid"]()
    assert work() is None
    done(None)
    win.toast.assert_called_once_with("Volume 74%")
