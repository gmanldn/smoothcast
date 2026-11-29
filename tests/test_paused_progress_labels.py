"""Progress labels repaint only when their displayed text changes (#781)."""
from __future__ import annotations

import textwrap
from types import SimpleNamespace

import playback_state
import progress_model
from gui_source import main_window_methods


def _fmt_time(value):
    seconds = max(0, int(value or 0))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


class Label:
    def __init__(self):
        self.text = ""
        self.writes = []

    def get_text(self):
        return self.text

    def set_text(self, value):
        self.writes.append(value)
        self.text = value


class TickHarness:
    def __init__(self):
        self.session = None
        self.external = False
        self._preview_path = None
        self._preview_position = 0.0
        self.media = None
        self.device_info = {}
        self.busy = False
        self.tracker = SimpleNamespace(duration=100.0, position=42.0, playing=False)
        self.tracker.value = lambda: self.tracker.position
        self.seekbar = SimpleNamespace(scrubbing=False, set_state=lambda *_a, **_k: None)
        self.elapsed_label = Label()
        self.remaining_label = Label()
        self.ab_repeat = SimpleNamespace(boundary_target=lambda *_a, **_k: None)
        self._updates = 0

    def _update_transport_icon(self):
        pass

    def _update_details(self, _snapshot):
        pass

    def _publish_portal_status(self):
        pass


_TICK_NAMESPACE = {
    "fmt_time": _fmt_time,
    "progress_model": progress_model,
    "playback_state": playback_state,
    "stream_watchdog": SimpleNamespace(recover_window=lambda *_a: None),
}
exec("class TickController:\n" + textwrap.indent(
    main_window_methods()["_tick"], "    "), _TICK_NAMESPACE)
_TICK = _TICK_NAMESPACE["TickController"]._tick


def _tick(harness):
    _TICK(harness)


def test_paused_ticks_write_once_then_resume_seek_and_duration_corrections_repaint():
    host = TickHarness()

    for _ in range(60):
        _tick(host)

    assert host.elapsed_label.text == "0:42"
    assert host.remaining_label.text == "-0:58"
    assert host.elapsed_label.writes == ["0:42"]
    assert host.remaining_label.writes == ["-0:58"]

    # Resume and the next displayed second appears on its first tick.
    host.tracker.playing = True
    host.tracker.position = 43.0
    _tick(host)
    assert host.elapsed_label.text == "0:43"
    assert host.remaining_label.text == "-0:57"
    assert host.elapsed_label.writes[-1] == "0:43"
    assert host.remaining_label.writes[-1] == "-0:57"

    # A seek correction changes position immediately; a duration correction
    # independently updates the remaining-time label.
    host.tracker.position = 60.0
    _tick(host)
    assert host.elapsed_label.text == "1:00"
    assert host.remaining_label.text == "-0:40"
    elapsed_writes = len(host.elapsed_label.writes)
    host.tracker.duration = 120.0
    _tick(host)
    assert host.elapsed_label.text == "1:00"
    assert len(host.elapsed_label.writes) == elapsed_writes
    assert host.remaining_label.text == "-1:00"
