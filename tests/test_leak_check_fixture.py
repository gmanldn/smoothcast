from __future__ import annotations

import threading

from tests.conftest import leak_report, leak_snapshot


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
