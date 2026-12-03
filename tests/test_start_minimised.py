"""#2100: automated relaunch starts minimised; ordinary launches stay visible."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import start_minimised  # noqa: E402
from cast_app_lifecycle import AppLifecycleMixin  # noqa: E402


def test_flag_spellings():
    assert start_minimised.requested(["--minimised"])
    assert start_minimised.requested(["a.mp3", "--minimized"])
    assert not start_minimised.requested(["a.mp3"])


def test_ordinary_launch_is_web_first():
    assert start_minimised.intent([], window_exists=False, env={}) == "web"
    assert start_minimised.intent([], window_exists=True, env={}) == "web"


def test_native_window_is_explicit_opt_in():
    assert start_minimised.intent(["--native-window"], window_exists=False, env={}) == "show"
    assert start_minimised.intent([], window_exists=False,
                                  env={"SMOOTHCAST_NATIVE_WINDOW": "1"}) == "show"
    assert start_minimised.intent(["--native-window", "--minimised"],
                                  window_exists=False, env={}) == "minimise"


def test_quiet_launch_minimises_first_and_never_disturbs_an_open_window():
    assert start_minimised.intent(["--minimised"], window_exists=False, env={}) == "minimise"
    assert start_minimised.intent(["--minimised"], window_exists=True, env={}) == "keep"


class _Window:
    def __init__(self):
        self.calls = []

    portal = None
    visible = False

    def get_visible(self):
        return self.visible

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


def test_web_launch_opens_browser_not_window_once_portal_is_bound(monkeypatch):
    import web_launch

    opened = []
    monkeypatch.setattr(web_launch, "open_web_ui", lambda url: opened.append(url))
    app, window = _App("web"), _Window()
    window._portal = type("P", (), {"url": "http://192.0.2.7:8765/"})()
    app._show_launch_window(window)
    assert window.calls == []
    assert opened == ["http://192.0.2.7:8765/"]
    assert app.published == 1  # nothing paints, so the build is acknowledged


def test_web_launch_presents_window_already_on_screen():
    app, window = _App("web"), _Window()
    window.visible = True
    app._show_launch_window(window)
    assert window.calls == [("present", False)]


def test_web_launch_falls_back_to_window_when_portal_never_binds(monkeypatch):
    import web_launch

    app, window = _App("web"), _Window()
    window._portal = None
    app._open_web_ui_when_ready(window, waited=web_launch.GIVE_UP_S)
    assert window.calls == [("present", False)]


def test_open_web_ui_prints_url_and_survives_a_broken_browser(capsys):
    import web_launch

    def broken(_url):
        raise RuntimeError("no browser")

    assert web_launch.open_web_ui("http://h/", opener=broken) is False
    assert "http://h/" in capsys.readouterr().err


def test_web_flag_is_a_noop_alias_of_the_default():
    assert start_minimised.intent(["--web"], window_exists=False, env={}) == "web"
