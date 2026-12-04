import sys
import types

import pytest


def test_normal_launch_starts_the_activity_recorder(monkeypatch):
    # Cast/transcode events must be recorded on every launch, not only update activations (#2402).
    cast_control = pytest.importorskip("cast_control")
    calls = []
    store = types.SimpleNamespace(
        initialize=lambda: calls.append("initialize"),
        start_activity_recorder=lambda **kw: calls.append(("recorder", kw.get("after_drain"))))
    lifecycle = types.SimpleNamespace(_sample_developer_commands=object())
    monkeypatch.setitem(sys.modules, "install_store", store)
    monkeypatch.setitem(sys.modules, "cast_app_lifecycle", lifecycle)
    cast_control._initialize_install_store(None)
    assert calls == ["initialize", ("recorder", lifecycle._sample_developer_commands)]


def test_forwarding_launch_records_no_application_start(monkeypatch):
    # A launch that only forwards to the primary (sc.py --action quit, a second click)
    # never runs do_startup and never stops, so it must not record a start (#3349).
    cast_control = pytest.importorskip("cast_control")
    submitted = []
    runtime = types.SimpleNamespace(
        scope=lambda **kw: None, submit=lambda lane, scope, fn: submitted.append(fn))

    class Forwarder:
        fatal = False

        def __init__(self, **kw):
            pass

        def run(self, argv):
            return 0  # GApplication handed the command to the primary; no startup here

    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(sys, "argv", ["cast_control.py", "--action", "quit"])
    monkeypatch.setattr(cast_control.owner_arbitration, "claim_gtk", lambda: True)
    monkeypatch.setattr(cast_control.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(cast_control, "CastControlApp", Forwarder)
    assert cast_control.main() == 0
    assert cast_control._initialize_install_store not in submitted


def test_primary_startup_records_application_start(monkeypatch):
    cast_control = pytest.importorskip("cast_control")

    class Recorded(Exception):
        pass

    def start():
        raise Recorded  # stop do_startup here: the rest needs a real display

    monkeypatch.setattr(cast_control.Adw.Application, "do_startup", lambda self: None)
    monkeypatch.setattr(cast_control, "_start_install_store", start)
    with pytest.raises(Recorded):
        cast_control.CastControlApp.do_startup(types.SimpleNamespace(selftest=True))


def test_start_install_store_submits_the_initializer_off_thread(monkeypatch):
    cast_control = pytest.importorskip("cast_control")
    submitted = []
    runtime = types.SimpleNamespace(
        scope=lambda **kw: None, submit=lambda lane, scope, fn: submitted.append((lane, fn)))
    monkeypatch.setattr(cast_control.task_runtime, "shared", lambda: runtime)
    cast_control._start_install_store()
    assert submitted == [("disk", cast_control._initialize_install_store)]
