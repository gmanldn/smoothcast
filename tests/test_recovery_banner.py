import ast
from pathlib import Path

from ast_lint import dotted
import portal
import recovery_view
import source_scan
from stream_watchdog import StreamWatchdog

SRC = Path(__file__).resolve().parents[1] / "src"


def test_web_front_page_has_live_recovery_banner():
    page = portal._page().decode()
    assert 'id="recoveryBanner"' in page and 'role="status"' in page
    assert "s.recovery" in page and "rb.textContent" in page  # textContent only, never innerHTML


def test_room_state_publishes_recovery_from_the_watchdog():
    tree = source_scan.function("build", containing="recovery").tree
    keyed = [v for n in ast.walk(tree) if isinstance(n, ast.Dict)
             for k, v in zip(n.keys, n.values)
             if isinstance(k, ast.Constant) and k.value == "recovery"]
    assert any(isinstance(v, ast.Call) and dotted(v.func) == "recovery_view.view" for v in keyed)
    assert "_stream_watchdog" in [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]


def test_payload_is_json_safe_and_hidden_when_healthy():
    import json
    v = recovery_view.view(StreamWatchdog().status())
    assert json.loads(json.dumps(v))["show"] is False


class _Label:
    def __init__(self):
        self.css, self.text, self.visible, self.sets = set(), "", False, 0

    def add_css_class(self, c): self.css.add(c)
    def remove_css_class(self, c): self.css.discard(c)
    def set_visible(self, v): self.visible = v
    def set_text(self, t): self.text, self.sets = t, self.sets + 1


def test_native_banner_follows_watchdog_without_redundant_redraws():
    import types

    import stream_watchdog
    w = types.SimpleNamespace(recovery_banner=_Label(), _stream_watchdog=StreamWatchdog())
    s = object()
    def obs(t, e):
        return w._stream_watchdog.observe(session=s, epoch=1, now=t, receiver_state="PLAYING",
                                          owned=True, busy=False, encoder_seconds=e, receiver_seconds=e)
    obs(0, 0)
    obs(1, 1)
    stream_watchdog.show_recovery(w)
    assert not w.recovery_banner.visible
    obs(9, 1)
    stream_watchdog.show_recovery(w)
    stream_watchdog.show_recovery(w)
    assert w.recovery_banner.visible and "warning" in w.recovery_banner.css and w.recovery_banner.sets == 1
    assert "Playback is slow" in w.recovery_banner.text
    obs(10, 10)  # progress resumes -> banner clears
    stream_watchdog.show_recovery(w)
    assert not w.recovery_banner.visible


def test_native_window_builds_the_banner():
    tree = ast.parse((SRC / "cast_ui.py").read_text(encoding="utf-8"))
    built = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
             and dotted(n.value.func) == "Gtk.Label"
             and any(dotted(t) == "self.recovery_banner" for t in n.targets)]
    assert built, "native window no longer builds self.recovery_banner"


def test_defaults_detect_stalls_fast_and_allow_two_restarts():
    w = StreamWatchdog()
    assert (w.encoder_timeout, w.receiver_timeout, w.max_restarts) == (12.0, 20.0, 2)
    s = object()

    def obs(t, e):
        return w.observe(session=s, epoch=1, now=t, receiver_state="PLAYING", owned=True,
                         busy=False, encoder_seconds=e, receiver_seconds=e)
    obs(0, 0)
    obs(1, 1)
    assert obs(14, 1) == "encoder_stalled"   # was 24 s
    assert obs(40, 1) == "encoder_stalled"   # second chance
    assert obs(70, 1) == "recovery_exhausted"


def test_recovery_change_pushes_an_event_immediately_not_after_the_resend_interval():
    import types
    h = types.SimpleNamespace(server=types.SimpleNamespace(
        status_peek=None, uploads=None, link_jobs=None, room=types.SimpleNamespace(seq=1)))
    keys = []
    for rec in (None, {"stage": "suspect", "detail": "slow"}, {"stage": "recovering", "detail": "x"}):
        h.server.status_peek = lambda r=rec: (0, {"recovery": r, "queue": []})
        keys.append(portal._Handler._event_key(h))
    assert keys[0] != keys[1]
    assert keys[0] != keys[2]
    assert keys[1] != keys[2]


def test_recovery_changes_reach_the_activity_console():
    import stream_watchdog as sw

    class W:
        recovery_banner = type("L", (), {"remove_css_class": lambda *a: None, "add_css_class": lambda *a: None,
                                         "set_text": lambda *a: None, "set_visible": lambda *a: None})()
        lines: list = []

        def _console(self, t):
            self.lines.append(t)

    class Dog:
        def __init__(self): self.s = {"stage": "recovering", "restarts": 1, "max_restarts": 2, "side": "encoder"}
        def status(self): return self.s

    w = W()
    w._stream_watchdog = Dog()
    sw.show_recovery(w)
    sw.show_recovery(w)
    assert len(w.lines) == 1 and "ecover" in w.lines[0]
    w._stream_watchdog.s = {"stage": "ok"}
    sw.show_recovery(w)
    assert w.lines[-1] == "Playback recovered"


def test_web_page_has_activity_log_and_payload_feeds_it():
    import portal
    html = open(portal.__file__).read() + open(portal.__file__.replace("portal.py", "portal_page_js.py")).read()
    assert 'id="activityLog"' in html and "s.activity" in html
    assert 'state["activity"] = feed.snapshot()' in html
