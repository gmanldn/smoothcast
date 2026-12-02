"""#2100: automated relaunch starts minimised; ordinary launches stay visible."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import start_minimised  # noqa: E402
from cast_app_lifecycle import AppLifecycleMixin  # noqa: E402


def test_flag_spellings():
    assert start_minimised.requested(["--minimised"])
    assert start_minimised.requested(["a.mp3", "--minimized"])
    assert not start_minimised.requested(["a.mp3"])


def test_ordinary_launch_always_shows():
    assert start_minimised.intent([], window_exists=False) == "show"
    assert start_minimised.intent([], window_exists=True) == "show"


def test_quiet_launch_minimises_first_and_never_disturbs_an_open_window():
    assert start_minimised.intent(["--minimised"], window_exists=False) == "minimise"
    assert start_minimised.intent(["--minimised"], window_exists=True) == "keep"


class _Window:
    def __init__(self):
        self.calls = []

    def present(self, minimised=False):
        self.calls.append(("present", minimised))


class _App(AppLifecycleMixin):
    selftest = False

    def __init__(self, mode):
        self._launch_window_mode = mode
        self.published = 0

    def _publish_live_build(self):
        self.published += 1


def test_minimise_presents_quietly_and_publishes_without_first_paint():
    app, window = _App("minimise"), _Window()
    app._show_launch_window(window)
    assert window.calls == [("present", True)]
    assert app.published == 1


def test_show_presents_normally_and_waits_for_first_paint():
    app, window = _App("show"), _Window()
    app._show_launch_window(window)
    assert window.calls == [("present", False)]
    assert app.published == 0


def test_keep_leaves_window_alone_and_intent_is_one_shot():
    app, window = _App("keep"), _Window()
    app._show_launch_window(window)
    assert window.calls == []
    app._show_launch_window(window)  # the next launch is a normal one
    assert window.calls == [("present", False)]
