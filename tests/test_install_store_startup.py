"""The primary daemon records application_start and runs the activity recorder (#2402, #3349).

The GTK app did this in ``CastControlApp.do_startup`` until the cutover (#2007); the
windowless daemon now does it once it owns the local API socket.
"""
import sys
import threading
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import sc_core_daemon  # noqa: E402
import sc_core_steps  # noqa: E402


def test_normal_launch_starts_the_activity_recorder(monkeypatch):
    # Cast/transcode events must be recorded on every launch, not only update activations (#2402).
    calls = []
    store = types.SimpleNamespace(
        initialize=lambda: calls.append("initialize"),
        start_activity_recorder=lambda **kw: calls.append(("recorder", kw.get("after_drain"))))
    monkeypatch.setitem(sys.modules, "install_store", store)
    sc_core_steps.initialize_install_store(None)
    assert calls == ["initialize", ("recorder", sc_core_steps.sample_developer_commands)]


def test_storage_failure_never_stops_the_launch(monkeypatch, capsys):
    def broken():
        raise OSError("read-only state folder")

    monkeypatch.setitem(sys.modules, "install_store", types.SimpleNamespace(initialize=broken))
    sc_core_steps.initialize_install_store(None)
    assert "Install state database unavailable" in capsys.readouterr().err


def test_start_install_store_submits_the_initializer_off_thread(monkeypatch):
    import task_runtime
    submitted = []
    runtime = types.SimpleNamespace(
        scope=lambda **kw: None, submit=lambda lane, scope, fn: submitted.append((lane, fn)))
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    sc_core_steps.start_install_store()
    assert submitted == [("disk", sc_core_steps.initialize_install_store)]


def test_a_refused_second_core_records_no_application_start(monkeypatch, tmp_path):
    # A core that loses the socket claim exits ALREADY_RUNNING and must not record a start (#3349).
    monkeypatch.setattr(sc_core_steps, "claim", lambda server, path: False)
    monkeypatch.setattr(sc_core_steps, "start_install_store",
                        lambda: (_ for _ in ()).throw(AssertionError("recorded a start")))
    stop = threading.Event()
    stop.set()
    assert sc_core_daemon.run(tmp_path / "core.sock", stop=stop) == sc_core_daemon.ALREADY_RUNNING
