from __future__ import annotations

import builtins
import importlib
import sys
import threading

# Never ``tests.conftest``: that runs conftest a second time and moves the remote fence's notes.
from conftest import leak_report, leak_snapshot, loaded_module


def test_report_is_empty_when_nothing_changed():
    before = leak_snapshot()
    assert leak_report(before, leak_snapshot()) == []


def test_report_names_a_leaked_thread():
    before = leak_snapshot()
    stop = threading.Event()
    worker = threading.Thread(target=stop.wait, name="leaky-worker")
    worker.start()
    try:
        assert "thread still running: leaky-worker" in leak_report(before, leak_snapshot())
    finally:
        stop.set()
        worker.join()


def test_report_names_a_changed_environment_variable(monkeypatch):
    before = leak_snapshot()
    monkeypatch.setenv("SC_LEAK_PROBE", "1")
    assert "environment variable changed: SC_LEAK_PROBE" in leak_report(before, leak_snapshot())


def test_loaded_module_waits_for_another_threads_half_finished_import(tmp_path, monkeypatch):
    name = "sc_slow_import_probe"
    (tmp_path / f"{name}.py").write_text(
        "import builtins, time\n"
        "builtins._sc_import_started.set()\n"
        "time.sleep(0.3)\n"
        "LATE = 1\n")
    started = threading.Event()
    monkeypatch.setattr(builtins, "_sc_import_started", started, raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    worker = threading.Thread(target=importlib.import_module, args=(name,))
    worker.start()
    try:
        assert started.wait(10)
        assert loaded_module(name).LATE == 1
    finally:
        worker.join(10)
        sys.modules.pop(name, None)


def test_loaded_module_never_imports_for_the_first_time():
    assert loaded_module("sc_never_imported_probe") is None
