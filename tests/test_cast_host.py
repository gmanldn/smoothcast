"""HeadlessHost satisfies the engine contract and binds PortalController (slice 5, #2007)."""
from __future__ import annotations

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import cast_host  # noqa: E402
from test_host_contract import HOST_CONTRACT, HOST_OPTIONAL, missing_host_attrs  # noqa: E402


@pytest.fixture()
def host(monkeypatch, tmp_path):
    import ui_async
    monkeypatch.setattr(ui_async, "_dispatcher", None)  # restored after the test
    monkeypatch.setattr("config_persistence.save_config", lambda cfg: None)
    cfg = {"device": "Fake", "recents": [], "keep_streaming": False, "subs": "off",
           "autonext": True, "loop": False, "loop_all": False}
    return cast_host.HeadlessHost(sink=cast_host.RecordingSink(), cfg=cfg)


def test_host_satisfies_contract(host):
    assert missing_host_attrs(host) == []
    assert len(HOST_CONTRACT) >= 100


def test_optional_probes_are_present_or_absent_by_choice(host):
    # these are probed with getattr fallbacks; the host must not crash on any of them
    for name in HOST_OPTIONAL:
        getattr(host, name, None)


def test_view_calls_land_in_the_sink(host):
    host._refresh_controls()
    host.toast("hello", error=True)
    host._console("line")
    host._notify("finished", "x")
    snap = host.ui.snapshot()
    assert snap["counts"]["refresh_controls"] == 1
    assert snap["last"]["toast"] == {"message": "hello", "error": True}
    assert host.console_lines == ["line"]
    assert snap["last"]["notify"]["event"] == "finished"


def test_queue_add_and_remove_through_existing_controller(host, tmp_path):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"x")
    host._enqueue([str(media)])
    assert host.queue == [str(media)]
    assert host.ui.snapshot()["counts"]["rebuild_queue"] >= 1
    assert host._remove_queue(0)
    assert host.queue == []


def test_closing_refuses_live_cast_without_consent(host):
    class Live:
        mode = "transcode"
        def active(self): return True
    host.session = Live()
    assert host.shutdown(reason="close") is True
    assert host._shutdown_refused == "live_cast"
    assert host._closing is False


def test_portal_controller_status_document_without_gtk(host):
    class Server:
        def session_key_active(self, key): return True
    state = host._portal_handle("status", {})
    assert isinstance(state, dict)


def test_portal_controller_stop_reports_through_sink(host):
    host._stop_portal()
    assert host.ui.snapshot()["last"]["peer_links"]["status"] == "Peer discovery stopped"
    assert host.portal_status_label.get_text() == "Portal stopped"


def test_settings_effects_route_to_sink(host):
    host.settings_effects.accent("blue")
    assert host.ui.snapshot()["last"]["setting"] == {"key": "accent", "value": "blue"}


def test_console_lines_reach_the_redacted_web_feed(host, monkeypatch):
    import console_log
    feed = console_log.ConsoleLog()
    monkeypatch.setattr(console_log, "_SHARED", feed)
    host._console("Cast failed: No such file: /home/me/My Film.mkv")
    host._console("Retry")
    host._console("Retry")
    lines = feed.snapshot()["lines"]
    assert [(r["text"], r["count"]) for r in lines] == [("Cast failed: No such file: [path]", 1), ("Retry", 2)]


def test_headless_host_supervises_and_releases_the_encoder_with_gi_blocked():
    """#2901 encoder supervision is engine-owned (SessionMixin) and works on HeadlessHost, no GTK (#3351)."""
    code = (
        "import importlib.abc, sys\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name.split('.')[0] in ('gi', 'cast_widgets'):\n"
        "            raise ImportError('blocked ' + name)\n"
        "sys.meta_path.insert(0, Block())\n"
        f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
        "import cast_host, app_supervisor\n"
        "from types import SimpleNamespace\n"
        "host = cast_host.HeadlessHost(sink=cast_host.RecordingSink(), cfg={'device': 'Fake', 'recents': [],"
        " 'keep_streaming': False, 'subs': 'off', 'autonext': True, 'loop': False, 'loop_all': False})\n"
        "assert host._supervised_encoder_session is None\n"
        "class Proc:\n"
        "    def poll(self): return None\n"
        "    def terminate(self): pass\n"
        "    def wait(self, timeout=None): return 0\n"
        "session = SimpleNamespace(mode='transcode', ffmpeg=Proc())\n"
        "host._sync_encoder_supervision(session)\n"
        "assert host._supervised_encoder_session is session\n"
        "assert 'encoder' in app_supervisor.of(host).supervisor.states()\n"
        "host._sync_encoder_supervision(None)\n"
        "assert host._supervised_encoder_session is None\n"
        "assert 'encoder' not in app_supervisor.of(host).supervisor.states()\n"
        "host._sync_encoder_supervision(session)\n"
        "app_supervisor.shutdown(host)\n"
        "assert 'gi' not in sys.modules\n")
    import subprocess
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
